"""Provision a restricted local checkpoint login. No password rotation or data writes."""
import getpass
from pathlib import Path
from dotenv import dotenv_values
import psycopg
from psycopg import sql

ROOT=Path(__file__).resolve().parents[2]
GROUP='election_checkpoint_role';LOGIN='election_checkpoint'

def main():
    cfg=dotenv_values(ROOT/'.env')
    port=int(cfg.get('POSTGRES_HOST_PORT') or 15432)
    with psycopg.connect(host='127.0.0.1',port=port,dbname='election_db',user=cfg['POSTGRES_BOOTSTRAP_USER'],password=cfg['POSTGRES_BOOTSTRAP_PASSWORD'],connect_timeout=5) as conn:
        assert conn.execute('SELECT current_database()').fetchone()==('election_db',)
        rev=conn.execute('SELECT version_num FROM public.alembic_version').fetchone()[0]
        if rev not in ('c9d06f1e2a83','d0e09a2f3b94','e1f10b3c4d85'):raise RuntimeError('Unexpected schema')
        group=conn.execute('SELECT NOT (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname=%s',(GROUP,)).fetchone()
        if group is None:conn.execute(sql.SQL('CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS').format(sql.Identifier(GROUP)))
        elif group!=(True,):raise RuntimeError('Unexpected group privileges')
        exists=conn.execute('SELECT rolcanlogin AND rolinherit AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) FROM pg_roles WHERE rolname=%s',(LOGIN,)).fetchone()
        if exists is None:
            password=getpass.getpass('New dedicated checkpoint password (24+ characters): ')
            if len(password)<24 or password!=getpass.getpass('Repeat password: '):raise RuntimeError('Invalid password')
            conn.execute(sql.SQL('CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}').format(sql.Identifier(LOGIN),sql.Literal(password)))
        elif exists!=(True,):raise RuntimeError('Unexpected login privileges')
        memberships=conn.execute('SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid JOIN pg_roles u ON u.oid=m.member WHERE u.rolname=%s',(LOGIN,)).fetchall()
        if set(memberships)-{(GROUP,)}:raise RuntimeError('Unexpected login memberships')
        conn.execute(sql.SQL('GRANT {} TO {}').format(sql.Identifier(GROUP),sql.Identifier(LOGIN)))
        conn.execute(sql.SQL('GRANT CONNECT ON DATABASE election_db TO {}').format(sql.Identifier(LOGIN)))
    print('PASS: dedicated checkpoint login provisioned. Apply runtime grants with migration.')
if __name__=='__main__':
    try:main()
    except Exception as exc:raise SystemExit('Provision failed: '+type(exc).__name__) from None
