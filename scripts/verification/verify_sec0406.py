"""Read-only local HTTPS/runtime security verification. No secrets or records are printed."""
import json
import ssl
import subprocess
import time
from pathlib import Path
from urllib.request import Request, build_opener, HTTPSHandler, ProxyHandler
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[2]


def docker(*args):
    return subprocess.run(['docker', *args], cwd=ROOT, check=True, text=True, capture_output=True).stdout.strip()


def container(service):
    cid = docker('compose', 'ps', '-q', service)
    if not cid or '\n' in cid:
        raise RuntimeError(f'Expected one running {service} container')
    return cid


def main():
    for service in ('api', 'worker', 'dashboard', 'proxy', 'dispatcher'):
        cid = container(service)
        assert docker('exec', cid, 'id', '-u') == '10001', f'{service}: unexpected runtime UID'
        cfg = json.loads(docker('inspect', '--format', '{{json .HostConfig}}', cid))
        assert cfg['ReadonlyRootfs'] and 'ALL' in cfg.get('CapDrop', []), f'{service}: missing runtime containment'
        assert any('no-new-privileges' in x for x in cfg.get('SecurityOpt', [])), service
        if service != 'proxy':
            assert not cfg.get('PortBindings'), f'{service}: direct host publication remains'
        else:
            assert cfg.get('PortBindings') == {'8443/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '8443'}]}, 'Unexpected HTTPS port binding'
        print(f'PASS {service}: UID 10001, read-only root, all capabilities dropped')
    assert not json.loads(docker('inspect', '--format', '{{json .HostConfig.PortBindings}}', container('redis'))), 'Redis host port still published'
    pg = json.loads(docker('inspect', '--format', '{{json .HostConfig.PortBindings}}', container('postgres'))) or {}
    assert all(binding['HostIp'] in {'127.0.0.1', '::1'} for bindings in pg.values() for binding in bindings), 'PostgreSQL exposed beyond loopback'
    print('PASS Redis and PostgreSQL network containment')
    cert = ROOT / '.eop-verification' / 'tls' / 'localhost-ca.crt'
    cert.parent.mkdir(parents=True, exist_ok=True)
    proxy = container('proxy')
    for attempt in range(30):
        try:
            docker('cp', f'{proxy}:/data/caddy/pki/authorities/local/root.crt', str(cert))
            break
        except subprocess.CalledProcessError:
            if attempt == 29:
                raise
            time.sleep(1)
    context = ssl.create_default_context(cafile=str(cert))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

    def fetch(path, data=None):
        request = Request('https://localhost:8443' + path, data=data, headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            return response.code, response.headers, response.read()

    for attempt in range(30):
        try:
            status, headers, body = fetch('/api/health')
            if status == 200:
                break
        except (URLError, TimeoutError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError('HTTPS API health did not become ready')
    assert json.loads(body)['status'] == 'ok'
    assert 'redis_connected' not in json.loads(body), 'API still reports Redis dependency'
    api_networks = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Networks}}', container('api')))
    dispatcher_networks = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Networks}}', container('dispatcher')))
    redis_networks = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Networks}}', container('redis')))
    shared=set(api_networks)&set(redis_networks)
    assert len(shared)==1 and next(iter(shared)).endswith('_ratelimit'), 'API must share only limiter network'
    assert not (shared & set(dispatcher_networks)), 'Dispatcher must not join limiter network'
    assert set(dispatcher_networks) & set(redis_networks), 'Dispatcher cannot reach Redis network'
    for service, forbidden in (('api', ('REDIS_DISPATCHER_PASSWORD', 'REDIS_WORKER_PASSWORD')),
                               ('dispatcher', ('JWT_SECRET_KEY', 'BALLOT_DATABASE_URL', 'REDIS_WORKER_PASSWORD'))):
        names = set(docker('exec', container(service), 'python', '-c', 'import os; print("\\n".join(os.environ))').splitlines())
        assert not (names & set(forbidden)), f'{service}: forbidden credential variable present'
    assert docker('exec', container('dispatcher'), 'python', '-c', 'import urllib.request; print(urllib.request.urlopen("http://localhost:9100/health", timeout=3).read().decode().strip())') == 'ok'
    assert docker('exec',container('api'),'python','-c',"import os,redis\nfrom redis.exceptions import NoPermissionError\nr=redis.Redis(host=os.environ['REDIS_RATE_LIMIT_HOST'],port=int(os.environ['REDIS_RATE_LIMIT_PORT']),username='ratelimit',password=os.environ['REDIS_RATE_LIMIT_PASSWORD'],socket_timeout=2)\nassert r.ping()\ntry:\n    r.get('arq:forbidden')\nexcept NoPermissionError:\n    print('ok')\nelse:\n    raise AssertionError('queue access')\n")=='ok'
    print('PASS dispatcher and dedicated rate-limit ACL/network')

    for name, expected in {'Strict-Transport-Security': 'max-age=31536000', 'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'}.items():
        assert headers.get(name) == expected, f'Missing or incorrect header {name}'
    assert headers.get('Content-Security-Policy'), 'Missing API CSP'
    dashboard_code, dashboard_headers, _ = fetch('/')
    assert dashboard_code == 401, 'Anonymous dashboard request allowed'
    assert dashboard_headers.get('Content-Security-Policy'), 'Missing dashboard CSP'
    assert fetch('/_dash-layout')[0] == 401, 'Anonymous Dash layout allowed'
    assert fetch('/api/auth/login', b'x' * 65537)[0] == 413, 'HTTPS body limit failed'
    code, _, content = fetch('/api/openapi.json')
    assert code == 200
    assert any(item.get('url') == '/api' for item in json.loads(content).get('servers', [])), 'OpenAPI proxy prefix missing'
    print('PASS trusted TLS certificate, API health, headers, 64 KiB limit, OpenAPI prefix, dashboard denial')
    print('Public local CA certificate:', cert)
    print('SEC-04 RUNTIME VERIFICATION PASSED')


if __name__ == '__main__':
    main()
