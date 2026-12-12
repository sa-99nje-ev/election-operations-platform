"""Real restricted PostgreSQL user administration and credential lifecycle tests."""
import asyncio
import secrets
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.database import get_db
from app.main import app
from app.repositories.audit_log_repository import AuditLogRepository
from scripts.bootstrap_admin import bootstrap
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401


@pytest_asyncio.fixture
async def users_env(bootstrap_database, monkeypatch):
    migration, api_url = bootstrap_database
    password = secrets.token_urlsafe(24)
    admin_id = await asyncio.to_thread(bootstrap, migration, "admin-test", password)
    owner = create_engine(make_url(migration).set(drivername="postgresql+psycopg"), hide_parameters=True)
    api = create_async_engine(api_url, hide_parameters=True)
    district, other, voter = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with owner.begin() as conn:
        for ident, name in ((district, "Synthetic A"), (other, "Synthetic B")):
            conn.execute(text("INSERT INTO constituencies (id,name,region) VALUES (:id,:name,'Test')"), {"id":ident,"name":name})
        conn.execute(text("INSERT INTO users (id,username,role,is_active) VALUES (:id,'synthetic-voter','Voter',true)"), {"id":voter})
    factory = async_sessionmaker(api, expire_on_commit=False)
    async def db():
        async with factory() as session:
            yield session
    monkeypatch.setitem(app.dependency_overrides, get_db, db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            response = await client.post("/auth/login", data={"username":"admin-test","password":password})
            assert response.status_code == 200
            headers = {"Authorization":"Bearer " + response.json()["access_token"]}
            yield client, headers, owner, api, admin_id, district, other, voter
    finally:
        await api.dispose()
        owner.dispose()


async def create(client, headers, district, username="officer-test", role="Polling_Officer", password=None):
    password = password or secrets.token_urlsafe(24)
    result = await client.post("/users", headers=headers, json={"username":username,"password":password,"role":role,"constituency_id":str(district) if district else None})
    assert result.status_code == 201, result.text
    return result.json(), password


async def login(client, name, password):
    result = await client.post("/auth/login", data={"username":name,"password":password})
    assert result.status_code == 200, result.text
    return {"Authorization":"Bearer " + result.json()["access_token"]}


@pytest.mark.asyncio
async def test_admin_create_redacted_list_and_audit(users_env):
    client, headers, owner, _, admin_id, district, _, _ = users_env
    created, password = await create(client, headers, district)
    assert created["role"] == "Polling_Officer" and created["must_change_password"] is True
    assert set(created) == {"id","username","role","is_active","constituency_id","must_change_password","created_at"}
    with Session(owner) as session:
        row = session.execute(text("SELECT hashed_password,password_hash,token_version FROM users WHERE id=:id"), {"id":uuid.UUID(created["id"])}).one()
        assert row.hashed_password == row.password_hash and row.hashed_password.startswith("$argon2id$") and row.token_version == 0
        audit = session.execute(text("SELECT actor_id,target_id,outcome FROM audit_logs WHERE event_type='USER_CREATED'")).one()
        assert tuple(audit) == (admin_id, uuid.UUID(created["id"]), "success")
        assert AuditLogRepository(session).verify_chain()["valid"]
    seen = []
    params = {"limit":1}
    while True:
        result = await client.get("/users", headers=headers, params=params)
        assert result.status_code == 200 and password not in result.text and "password_hash" not in result.text
        body = result.json()
        seen.extend(item["id"] for item in body["items"])
        if not body["next_after_id"]:
            break
        params["after_id"] = body["next_after_id"]
        assert len(seen) < 5
    assert len(seen) == len(set(seen)) == 3


@pytest.mark.asyncio
async def test_admin_only_and_forbidden_role_mutations(users_env):
    client, headers, owner, _, admin_id, district, _, voter = users_env
    assert (await client.get("/users")).status_code == 401
    for role in ("Election_Officer", "Polling_Officer", "Candidate", "Voter"):
        ident = uuid.uuid4()
        with owner.begin() as conn:
            conn.execute(text("INSERT INTO users (id,username,role,is_active) VALUES (:id,:name,:role,true)"), {"id":ident,"name":str(ident),"role":role})
        denied = {"Authorization":"Bearer " + create_access_token({"sub":str(ident)})}
        assert (await client.get("/users", headers=denied)).status_code == 403
        assert (await client.post("/users", headers=denied, json={"username":"no-create","role":"Election_Officer","password":secrets.token_urlsafe(24)})).status_code == 403
        assert (await client.patch(f"/users/{admin_id}", headers=denied,json={"is_active":False})).status_code == 403
        assert (await client.post(f"/users/{admin_id}/password-reset",headers=denied,json={"password":secrets.token_urlsafe(24)})).status_code == 403
    for role in ("Admin", "Voter"):
        assert (await client.post("/users",headers=headers,json={"username":"forbidden","role":role,"password":secrets.token_urlsafe(24)})).status_code == 422
    for ident in (admin_id,voter):
        assert (await client.patch(f"/users/{ident}",headers=headers,json={"is_active":False})).status_code == 403
        assert (await client.post(f"/users/{ident}/password-reset",headers=headers,json={"password":secrets.token_urlsafe(24)})).status_code == 403


@pytest.mark.asyncio
async def test_scope_validation_and_unknown_fields(users_env):
    client, headers, _, _, _, district, other, _ = users_env
    for role, scope in (("Polling_Officer",None),("Candidate",str(uuid.uuid4())),("Election_Officer",str(district))):
        result = await client.post("/users", headers=headers,json={"username":"invalid-scope","role":role,"constituency_id":scope,"password":secrets.token_urlsafe(24)})
        assert result.status_code == 422
    officer, _ = await create(client,headers,district)
    path = "/users/" + officer["id"]
    for body in ({},{"is_active":None},{"is_active":"false"},{"role":"Admin"},{"constituency_id":None}):
        assert (await client.patch(path,headers=headers,json=body)).status_code == 422
    result = await client.patch(path,headers=headers,json={"constituency_id":str(other)})
    assert result.status_code == 200 and result.json()["constituency_id"] == str(other)
    assert (await client.patch("/users/"+str(uuid.uuid4()),headers=headers,json={"is_active":False})).status_code == 404


@pytest.mark.asyncio
async def test_case_insensitive_concurrent_create_and_literal_login(users_env):
    client, headers, owner, _, _, district, _, _ = users_env
    password = secrets.token_urlsafe(24)
    def payload(name):
        return {"username":name,"role":"Polling_Officer","constituency_id":str(district),"password":password}
    results = await asyncio.gather(*(client.post("/users",headers=headers,json=payload(name)) for name in ("Case_Name","CASE_NAME")))
    assert sorted(r.status_code for r in results) == [201,409]
    assert (await client.post("/auth/login",data={"username":"case%name","password":password})).status_code == 401
    assert (await client.post("/auth/login",data={"username":"case_name","password":password})).status_code == 200
    with owner.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM users WHERE lower(username)='case_name'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='USER_CREATED'")) == 1


@pytest.mark.asyncio
async def test_temporary_password_and_reset_revoke_access(users_env):
    client, headers, owner, _, _, district, _, _ = users_env
    officer, temporary = await create(client,headers,district)
    old = await login(client,officer["username"],temporary)
    assert (await client.get(f"/constituencies/{district}",headers=old)).status_code == 403
    permanent = secrets.token_urlsafe(24)
    assert (await client.post("/users/me/password",headers=old,json={"current_password":temporary,"new_password":permanent})).status_code == 204
    assert (await client.get(f"/constituencies/{district}",headers=old)).status_code == 401
    live = await login(client,officer["username"],permanent)
    # Existing role can now access its own scoped read route.
    assert (await client.get(f"/constituencies/{district}",headers=live)).status_code == 200
    second = secrets.token_urlsafe(24)
    result = await client.post("/users/"+officer["id"]+"/password-reset",headers=headers,json={"password":second})
    assert result.status_code == 200 and result.json()["must_change_password"]
    assert (await client.get(f"/constituencies/{district}",headers=live)).status_code == 401
    assert (await client.post("/auth/login",data={"username":officer["username"],"password":permanent})).status_code == 401
    reset = await login(client,officer["username"],second)
    assert (await client.get(f"/constituencies/{district}",headers=reset)).status_code == 403
    with Session(owner) as session:
        assert session.scalar(text("SELECT token_version FROM users WHERE id=:id"),{"id":uuid.UUID(officer["id"])}) == 2
        assert AuditLogRepository(session).verify_chain()["valid"]


@pytest.mark.asyncio
async def test_deactivation_reactivation_does_not_revive_old_token(users_env):
    client, headers, _, _, _, district, _, _ = users_env
    officer, temporary = await create(client,headers,district)
    initial = await login(client,officer["username"],temporary)
    password = secrets.token_urlsafe(24)
    assert (await client.post("/users/me/password",headers=initial,json={"current_password":temporary,"new_password":password})).status_code == 204
    before = await login(client,officer["username"],password)
    path = "/users/"+officer["id"]
    assert (await client.patch(path,headers=headers,json={"is_active":False})).status_code == 200
    assert (await client.post("/auth/login",data={"username":officer["username"],"password":password})).status_code == 401
    assert (await client.patch(path,headers=headers,json={"is_active":True})).status_code == 200
    assert (await client.get(f"/constituencies/{district}",headers=before)).status_code == 401
    after = await login(client,officer["username"],password)
    assert (await client.get(f"/constituencies/{district}",headers=after)).status_code == 200


@pytest.mark.asyncio
async def test_audit_failure_rolls_back_creation(users_env, monkeypatch):
    client, headers, owner, _, _, district, _, _ = users_env
    original = AuditLogRepository.create_audit_log
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic injected audit failure")
    monkeypatch.setattr(AuditLogRepository,"create_audit_log",fail)
    response = await client.post("/users",headers=headers,json={"username":"rollback-test","role":"Polling_Officer","constituency_id":str(district),"password":secrets.token_urlsafe(24)})
    assert response.status_code == 500
    with Session(owner) as session:
        assert session.scalar(text("SELECT count(*) FROM users WHERE username='rollback-test'")) == 0
        assert session.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='USER_CREATED'")) == 0
        assert AuditLogRepository(session).verify_chain()["valid"]


@pytest.mark.asyncio
async def test_database_role_cannot_create_admin_or_voter_or_modify_admin(users_env):
    _, _, _, api, admin_id, _, _, _ = users_env
    for role in ("Admin","Voter"):
        async with api.connect() as conn:
            with pytest.raises(DBAPIError,match="not provisionable"):
                await conn.execute(text("INSERT INTO users (id,username,role,is_active) VALUES (:id,:name,:role,true)"),{"id":uuid.uuid4(),"name":str(uuid.uuid4()),"role":role})
            await conn.rollback()
    async with api.connect() as conn:
        with pytest.raises(DBAPIError,match="not permitted by API"):
            await conn.execute(text("UPDATE users SET is_active=false WHERE id=:id"),{"id":admin_id})
        await conn.rollback()
        assert not await conn.scalar(text("SELECT has_table_privilege(current_user, 'users', 'DELETE')"))
        assert not await conn.scalar(text("SELECT has_column_privilege(current_user, 'users', 'role', 'UPDATE')"))


@pytest.mark.asyncio
async def test_api_cannot_provision_before_first_admin(bootstrap_database):
    _, api_url = bootstrap_database
    api = create_async_engine(api_url, hide_parameters=True)
    try:
        async with api.connect() as conn:
            with pytest.raises(DBAPIError,match="Administrator bootstrap required"):
                await conn.execute(text("INSERT INTO users (id,username,role,is_active) VALUES (:id,'before-admin','Election_Officer',true)"),{"id":uuid.uuid4()})
            await conn.rollback()
    finally:
        await api.dispose()


def test_m08_preflight_roundtrip_and_security_downgrade_guard(monkeypatch):
    from alembic import command
    from tests.integration.test_postgres_migrations import phase2b_schema
    with phase2b_schema(monkeypatch) as (engine,schema,config):
        command.upgrade(config,"d4e07f6a8b32")
        first, second = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            for ident,name in ((first,"CaseTest"),(second,"casetest")):
                conn.execute(text("INSERT INTO users (id,username,role,is_active) VALUES (:id,:name,'Admin',true)"),{"id":ident,"name":name})
        with pytest.raises(RuntimeError,match="Case-insensitive username collisions"):
            command.upgrade(config,"head")
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "d4e07f6a8b32"
            assert conn.scalar(text("SELECT count(*) FROM users")) == 2
            conn.execute(text("DELETE FROM users WHERE id=:id"),{"id":second})
        command.upgrade(config,"head")
        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            assert tuple(conn.execute(text("SELECT id,token_version,failed_login_count,must_change_password FROM users")).one()) == (first,0,0,False)
        command.downgrade(config,"d4e07f6a8b32")
        command.upgrade(config,"head")
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text("SELECT id FROM users")) == first
            conn.execute(text("UPDATE users SET token_version=1"))
        with pytest.raises(RuntimeError,match="Identity downgrade blocked"):
            command.downgrade(config,"d4e07f6a8b32")
        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "f6a07b8c9d54"
            assert conn.scalar(text("SELECT token_version FROM users")) == 1
