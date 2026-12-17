"""Provision the dedicated dispatcher for an existing local synthetic deployment.
Does not rotate existing passwords, modify tables, or print secrets.
"""
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

from dotenv import dotenv_values
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
ROLE = 'election_dispatcher_role'
LOGIN = 'election_dispatcher'


def main():
    path = ROOT / '.env'
    if not path.is_file():
        raise RuntimeError('Expected the existing local .env')
    cfg = dotenv_values(path)
    user = cfg.get('POSTGRES_BOOTSTRAP_USER')
    password = cfg.get('POSTGRES_BOOTSTRAP_PASSWORD')
    port = int(cfg.get('POSTGRES_HOST_PORT') or 15432)
    if not user or not password or not 1 <= port <= 65535:
        raise RuntimeError('Missing local bootstrap configuration')
    # Compose accepts env overrides. Refuse ambiguous credential overrides.
    for name in ('POSTGRES_BOOTSTRAP_USER', 'POSTGRES_BOOTSTRAP_PASSWORD', 'POSTGRES_HOST_PORT',
                 'ELECTION_DISPATCHER_DB_USER', 'ELECTION_DISPATCHER_DB_PASSWORD'):
        if name in os.environ and os.environ[name] != (cfg.get(name) or ''):
            raise RuntimeError('Environment override conflicts with .env: ' + name)
    if cfg.get('ELECTION_DISPATCHER_DB_USER') not in (None, '', LOGIN):
        raise RuntimeError('Unexpected dispatcher login; review manually')
    secret = cfg.get('ELECTION_DISPATCHER_DB_PASSWORD') or ''
    if secret and not re.fullmatch('[a-f0-9]{64}', secret):
        raise RuntimeError('Dispatcher password must be a 64-character random hex value')
    with psycopg.connect(host='127.0.0.1', port=port, dbname='election_db', user=user,
                         password=password, connect_timeout=5) as conn:
        actual = conn.execute('SELECT current_user, current_database()').fetchone()
        if actual != (user, 'election_db'):
            raise RuntimeError('Unexpected database identity')
        if conn.execute('SELECT version_num FROM public.alembic_version').fetchone() not in (('d4e07f6a8b32',), ('e5f08a7b9c43',), ('f6a07b8c9d54',), ('a7b04d9c8e65',), ('b8c05e9d1f72',), ('c9d06f1e2a83',), ('d0e09a2f3b94',), ('e1f10b3c4d85',)):
            raise RuntimeError('Apply and verify M04 first')
        exists = conn.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (LOGIN,)).fetchone()
        if exists and not secret:
            raise RuntimeError('Existing dispatcher login without local password; refusing rotation')
        if not secret:
            secret = secrets.token_hex(32)
        # Preserve existing lines and never print credentials. Store first so a failed DB transaction can retry.
        raw = path.read_text(encoding='utf-8-sig')
        for name, value in [('ELECTION_DISPATCHER_DB_USER', LOGIN), ('ELECTION_DISPATCHER_DB_PASSWORD', secret)]:
            matches = list(re.finditer(r'(?m)^[ \t]*' + name + r'[ \t]*=.*$', raw))
            if len(matches) > 1:
                raise RuntimeError('Duplicate .env key: ' + name)
            if matches:
                raw = raw[:matches[0].start()] + name + '=' + value + raw[matches[0].end():]
            else:
                raw = raw.rstrip() + '\n' + name + '=' + value + '\n'
        if subprocess.run(['git', 'check-ignore', '-q', '.env'], cwd=ROOT).returncode != 0:
            raise RuntimeError('.env is not ignored by Git')
        tmp = ROOT / '.eop-verification' / 'phase3b-env.tmp'
        tmp.parent.mkdir(exist_ok=True)
        if subprocess.run(['git', 'check-ignore', '-q', str(tmp.relative_to(ROOT))], cwd=ROOT).returncode != 0:
            raise RuntimeError('Temporary credential directory is not ignored by Git')
        if tmp.exists():
            raise RuntimeError('Previous temporary .env requires review')
        try:
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(raw.rstrip() + '\n')
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        group = conn.execute('SELECT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=%s', (ROLE,)).fetchone()
        if group is None:
            conn.execute(sql.SQL('CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS').format(sql.Identifier(ROLE)))
        elif group[0]:
            raise RuntimeError('Existing dispatcher group has unexpected attributes')
        if not exists:
            conn.execute(sql.SQL('CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}').format(sql.Identifier(LOGIN), sql.Literal(secret)))
        flags = conn.execute('SELECT rolcanlogin AND rolinherit AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname=%s', (LOGIN,)).fetchone()
        if flags != (True,):
            raise RuntimeError('Dispatcher login has unexpected privileges')
        memberships = conn.execute('SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid JOIN pg_roles u ON u.oid=m.member WHERE u.rolname=%s', (LOGIN,)).fetchall()
        if set(memberships) - {(ROLE,)}:
            raise RuntimeError('Dispatcher login has unexpected role memberships')
        conn.execute(sql.SQL('GRANT {} TO {}').format(sql.Identifier(ROLE), sql.Identifier(LOGIN)))
        conn.execute(sql.SQL('GRANT CONNECT ON DATABASE election_db TO {}').format(sql.Identifier(LOGIN)))
    # Verify existing credentials without ever resetting them.
    with psycopg.connect(host='127.0.0.1', port=port, dbname='election_db', user=LOGIN,
                         password=secret, connect_timeout=5) as conn:
        if conn.execute('SELECT current_user').fetchone() != (LOGIN,):
            raise RuntimeError('Dispatcher identity mismatch')
    print('PASS: dispatcher identity provisioned; runtime table grants still need application.')


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit('Dispatcher provisioning failed: ' + type(exc).__name__) from None
