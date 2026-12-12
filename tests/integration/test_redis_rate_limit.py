"""Exercise real Redis ACL, distributed SlowAPI limit and outage fail-open."""
import asyncio
import secrets
from pathlib import Path
import pytest
from fastapi import FastAPI,Request
from httpx import ASGITransport,AsyncClient
from redis import Redis
from redis.exceptions import NoPermissionError
from testcontainers.core.container import DockerContainer
from app.core.redis_security import render_acl, USERS, rate_limit_acl
from app.core.rate_limit import make_limiter
from app.core.error_handlers import register_error_handlers


@pytest.mark.asyncio
async def test_real_redis_slowapi_shared_acl_and_fail_open(tmp_path):
    passwords={user:secrets.token_hex(32) for user in USERS}
    password=secrets.token_hex(32)
    acl=tmp_path/'users.acl'
    acl.write_text(render_acl(passwords)+rate_limit_acl(password),encoding='utf-8')
    with DockerContainer('redis:7-alpine').with_volume_mapping(str(acl),'/tmp/eop-users.acl',mode='ro').with_command('redis-server --aclfile /tmp/eop-users.acl').with_exposed_ports(6379) as redis:
        host=redis.get_container_host_ip(); port=int(redis.get_exposed_port(6379))
        direct=Redis(host=host,port=port,username='ratelimit',password=password,socket_timeout=1)
        for _ in range(40):
            try:
                if direct.ping(): break
            except Exception: await asyncio.sleep(.25)
        else: raise AssertionError('Rate limiter Redis not ready')
        with pytest.raises(NoPermissionError): direct.get('arq:forbidden')
        with pytest.raises(NoPermissionError): direct.config_get('requirepass')
        worker=Redis(host=host,port=port,username='eop_worker',password=passwords['eop_worker'],socket_timeout=1)
        with pytest.raises(NoPermissionError): worker.get('LIMITER:forbidden')
        uri=f'redis://ratelimit:{password}@{host}:{port}/0'
        def build():
            app=FastAPI(); register_error_handlers(app); limiter=make_limiter(uri)
            app.state.limiter=limiter
            @app.get('/probe')
            @limiter.limit('2/minute')
            async def probe(request: Request): return {'ok':True}
            return app
        a,b=build(),build()
        async with AsyncClient(transport=ASGITransport(app=a),base_url='http://test') as x, AsyncClient(transport=ASGITransport(app=b),base_url='http://test') as y:
            assert (await x.get('/probe')).status_code==200
            assert (await y.get('/probe')).status_code==200
            denied=await x.get('/probe')
            assert denied.status_code==429 and denied.headers['retry-after']=='60'
            redis.get_wrapped_container().stop()
            assert (await y.get('/probe')).status_code==200
        direct.close(); worker.close()
