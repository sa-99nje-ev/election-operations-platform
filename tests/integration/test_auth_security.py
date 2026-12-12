"""Real restricted-role PostgreSQL tests for the combined identity security batch."""
import asyncio
import hashlib
import secrets
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.repositories.audit_log_repository import AuditLogRepository
from tests.integration.test_user_administration import users_env, create  # noqa: F401
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401


async def sign_in(client, name, password):
    r=await client.post('/auth/login', data={'username':name,'password':password})
    assert r.status_code==200, r.text
    return r.json()


def auth(pair):
    return {'Authorization':'Bearer '+pair['access_token']}


async def staff(env):
    client, admin, _, _, _, district, _, _=env
    user, password=await create(client,admin,district)
    temporary=await sign_in(client,user['username'],password)
    new=secrets.token_urlsafe(24)
    assert (await client.post('/users/me/password',headers=auth(temporary),json={'current_password':password,'new_password':new})).status_code==204
    return user,new


@pytest.mark.asyncio
async def test_refresh_storage_rotation_and_reuse(users_env):
    client, _, owner, *_=users_env
    user,password=await staff(users_env)
    first=await sign_in(client,user['username'],password)
    raw=first['refresh_token']
    assert len(raw)==43 and '.' not in raw
    with owner.connect() as conn:
        row=conn.execute(text('SELECT family_id,expires_at,token_hash FROM refresh_tokens WHERE token_hash=:digest'),{'digest':hashlib.sha256(raw.encode()).hexdigest()}).one()
        assert raw!=row.token_hash
    r=await client.post('/auth/refresh',json={'refresh_token':raw})
    assert r.status_code==200,r.text
    second=r.json()
    assert second['refresh_token']!=raw
    with owner.connect() as conn:
        rows=conn.execute(text('SELECT family_id,expires_at,invalidated,replaced_by_id FROM refresh_tokens WHERE family_id=:id'),{'id':row.family_id}).all()
        assert len(rows)==2 and all(x.expires_at==row.expires_at for x in rows)
        assert sum(x.invalidated for x in rows)==1
    assert (await client.post('/auth/refresh',json={'refresh_token':raw})).status_code==401
    assert (await client.post('/auth/refresh',json={'refresh_token':second['refresh_token']})).status_code==401
    with Session(owner) as s:
        assert s.scalar(text('SELECT count(*) FROM refresh_tokens WHERE family_id=:id AND NOT invalidated'),{'id':row.family_id})==0
        assert s.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='AUTH_REFRESH_REUSE'"))==1
        assert AuditLogRepository(s).verify_chain()['valid']


@pytest.mark.asyncio
async def test_concurrent_rotation_revokes_family(users_env):
    client,*_=users_env
    user,password=await staff(users_env)
    pair=await sign_in(client,user['username'],password)
    payload={'refresh_token':pair['refresh_token']}
    replies=await asyncio.gather(*(client.post('/auth/refresh',json=payload) for _ in range(2)))
    assert sorted(x.status_code for x in replies)==[200,401]
    successor=next(x.json() for x in replies if x.status_code==200)
    assert (await client.post('/auth/refresh',json={'refresh_token':successor['refresh_token']})).status_code==401


@pytest.mark.asyncio
async def test_logout_and_logout_all_include_admin(users_env):
    client, admin, owner, _, ident, *_=users_env
    # Fixture Admin logged in through real API; logout-all must work without permitting Admin modification.
    assert (await client.post('/auth/logout-all',headers=admin)).status_code==204
    assert (await client.get('/users',headers=admin)).status_code==401
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT token_version FROM users WHERE id=:id'),{'id':ident})==1
        assert conn.scalar(text('SELECT count(*) FROM refresh_tokens WHERE user_id=:id AND NOT invalidated'),{'id':ident})==0
    # Provision staff on a separate authenticated fixture token generated from the new version.
    from app.core.security import create_access_token
    fresh={'Authorization':'Bearer '+create_access_token({'sub':str(ident),'tv':1})}
    user,temporary=await create(client,fresh,users_env[5])
    pair=await sign_in(client,user['username'],temporary)
    body={'refresh_token':pair['refresh_token']}
    assert (await client.post('/auth/logout',json=body)).status_code==204
    assert (await client.post('/auth/refresh',json=body)).status_code==401
    assert (await client.post('/auth/logout',json=body)).status_code==204


@pytest.mark.asyncio
async def test_refresh_expiry_and_account_reset(users_env):
    client,admin,owner,*_=users_env
    user,password=await staff(users_env)
    pair=await sign_in(client,user['username'],password)
    raw=pair['refresh_token']
    with owner.begin() as conn:
        conn.execute(text("UPDATE refresh_tokens SET expires_at=clock_timestamp()-interval '1 second' WHERE token_hash=:hash"),{'hash':hashlib.sha256(raw.encode()).hexdigest()})
    assert (await client.post('/auth/refresh',json={'refresh_token':raw})).status_code==401
    pair=await sign_in(client,user['username'],password)
    assert (await client.post('/users/'+user['id']+'/password-reset',headers=admin,json={'password':secrets.token_urlsafe(24)})).status_code==200
    assert (await client.post('/auth/refresh',json={'refresh_token':pair['refresh_token']})).status_code==401
    assert (await client.get('/constituencies/'+str(users_env[5]),headers=auth(pair))).status_code==401


@pytest.mark.asyncio
async def test_login_lockout_and_uniform_errors(users_env):
    client,admin,owner,*_=users_env
    user,password=await staff(users_env)
    # Fixture uses several successful logins. Lockout is tested below the IP cap by a fresh bucket.
    with owner.begin() as conn:
        conn.execute(text('DELETE FROM auth_rate_windows'))
    replies=await asyncio.gather(*(client.post('/auth/login',data={'username':user['username'],'password':'incorrect'}) for _ in range(5)))
    assert all(x.status_code==401 for x in replies)
    locked=await client.post('/auth/login',data={'username':user['username'],'password':password})
    missing=await client.post('/auth/login',data={'username':'unknown-synthetic','password':password})
    assert locked.status_code==missing.status_code==401
    assert locked.json()['error_code']==missing.json()['error_code']
    with owner.begin() as conn:
        row=conn.execute(text('SELECT failed_login_count,locked_until>clock_timestamp() FROM users WHERE id=:id'),{'id':UUID(user['id'])}).one()
        assert tuple(row)==(5,True)
        conn.execute(text("UPDATE users SET locked_until=clock_timestamp()-interval '1 second' WHERE id=:id"),{'id':UUID(user['id'])})
    assert (await client.post('/auth/login',data={'username':user['username'],'password':password})).status_code==200
    with owner.connect() as conn:
        assert tuple(conn.execute(text('SELECT failed_login_count,locked_until FROM users WHERE id=:id'),{'id':UUID(user['id'])}).one())==(0,None)


@pytest.mark.asyncio
async def test_shared_rate_limit_and_retry_after(users_env):
    client,_,owner,api,*_=users_env
    from app.config.settings import settings
    import hmac
    # ASGITransport default client is 127.0.0.1. Seed both adjacent windows so
    # a clock boundary cannot turn the expected denied request into a false failure.
    key=hmac.new(settings.JWT_SECRET_KEY.encode(),b'login:127.0.0.1',hashlib.sha256).hexdigest()
    with owner.begin() as conn:
        start=int(conn.scalar(text('SELECT floor(extract(epoch FROM clock_timestamp())/60)::bigint*60')))
        for t in (start,start+60):
            conn.execute(text('INSERT INTO auth_rate_windows(bucket,window_start,hits) VALUES (:key,:t,10) ON CONFLICT(bucket,window_start) DO UPDATE SET hits=10'),{'key':key,'t':t})
    r=await client.post('/auth/login',data={'username':'synthetic-missing','password':'incorrect'})
    assert r.status_code==429 and r.headers['Retry-After']=='60'
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.core.rate_limit import enforce
    factory=async_sessionmaker(api,expire_on_commit=False)
    async def hit():
        async with factory() as db:
            await enforce(db,'test',key,100)
    await asyncio.gather(*(hit() for _ in range(12)))
    target=hmac.new(settings.JWT_SECRET_KEY.encode(),('test:'+key).encode(),hashlib.sha256).hexdigest()
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT sum(hits) FROM auth_rate_windows WHERE bucket=:key'),{'key':target})==12


@pytest.mark.asyncio
async def test_auth_audit_failure_does_not_revoke_family(users_env,monkeypatch):
    client,_,owner,*_=users_env
    user,password=await staff(users_env)
    pair=await sign_in(client,user['username'],password)
    old=pair['refresh_token']
    successor=(await client.post('/auth/refresh',json={'refresh_token':old})).json()
    original=AuditLogRepository.create_audit_log
    def fail(*a,**kw):
        original(*a,**kw)
        raise RuntimeError('synthetic audit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AuditLogRepository,'create_audit_log',fail)
        assert (await client.post('/auth/refresh',json={'refresh_token':old})).status_code==500
    with owner.connect() as conn:
        assert conn.scalar(text('SELECT invalidated FROM refresh_tokens WHERE token_hash=:key'),{'key':hashlib.sha256(successor['refresh_token'].encode()).hexdigest()}) is False
    assert (await client.post('/auth/refresh',json={'refresh_token':successor['refresh_token']})).status_code==200


def test_auth_migration_downgrade_guard(monkeypatch):
    from alembic import command
    from tests.integration.test_postgres_migrations import phase2b_schema
    with phase2b_schema(monkeypatch) as (engine,schema,config):
        command.upgrade(config,'head')
        command.downgrade(config,'f6a07b8c9d54')
        command.upgrade(config,'head')
        with engine.begin() as c:
            c.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            c.execute(text("INSERT INTO auth_rate_windows(bucket,window_start,hits) VALUES ('synthetic',0,1)"))
        with pytest.raises(RuntimeError,match='Authentication downgrade blocked'):
            command.downgrade(config,'f6a07b8c9d54')
