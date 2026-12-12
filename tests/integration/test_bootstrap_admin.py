"""Bootstrap tests in a uniquely named database on the already guarded test cluster."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import subprocess
import sys
import uuid

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from scripts.bootstrap_admin import BootstrapError, bootstrap, read_password, validate
from tests.isolation_guard import require_isolated_database


@pytest.mark.parametrize("username,password", [("a", "x" * 20), ("bad name", "x" * 20),
                                               ("admin", "short"), ("admin", " " * 20)])
def test_bootstrap_rejects_invalid_credentials(username, password):
    with pytest.raises(BootstrapError):
        validate(username, password)


def test_bootstrap_password_file(tmp_path, monkeypatch):
    password = secrets.token_urlsafe(32)
    path = tmp_path / "credential"
    path.write_text(password + "\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD_FILE", str(path))
    assert read_password() == password
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(BootstrapError, match="private"):
            read_password()


@pytest.fixture
def bootstrap_database():
    require_isolated_database(os.environ)
    admin = make_url(os.environ["TEST_POSTGRES_URL"])
    migrator = make_url(os.environ["TEST_POSTGRES_MIGRATOR_ROLE_URL"])
    api = make_url(os.environ["TEST_POSTGRES_API_ROLE_URL"])
    name = "eop_bootstrap_" + uuid.uuid4().hex + "_test"
    connect_url = admin.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(connect_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(migrator.username)))
    migration = migrator.set(database=name).render_as_string(hide_password=False)
    api_url = api.set(database=name).render_as_string(hide_password=False)
    try:
        # PostgreSQL 15 public defaults to pg_database_owner. The migrator is
        # NOINHERIT; mirror the real deployment's explicit schema ownership.
        target_admin = admin.set(database=name, drivername="postgresql").render_as_string(hide_password=False)
        with psycopg.connect(target_admin) as conn:
            assert conn.execute("SELECT current_database()").fetchone()[0] == name
            conn.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(migrator.username)))
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(api.username)))
            ballot=make_url(os.environ["TEST_POSTGRES_BALLOT_ROLE_URL"])
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(ballot.username)))
        # Fail early if ownership or permissions do not match the actual runtime.
        migration_sync = make_url(migration).set(drivername="postgresql").render_as_string(hide_password=False)
        with psycopg.connect(migration_sync) as conn:
            identity = conn.execute("""
                SELECT current_database(), current_user,
                       pg_get_userbyid(nspowner),
                       has_schema_privilege(current_user, 'public', 'USAGE'),
                       has_schema_privilege(current_user, 'public', 'CREATE'),
                       (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
                FROM pg_namespace WHERE nspname='public'
            """).fetchone()
            assert identity == (name, migrator.username, migrator.username, True, True, False)
        env = dict(os.environ, DATABASE_URL=migration, MIGRATION_DATABASE_URL=migration)
        env.pop("MIGRATION_TEST_SCHEMA", None)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True)
        subprocess.run([sys.executable, "scripts/postgres/apply_runtime_privileges.py"], env=env, check=True)
        yield migration, api_url
    finally:
        with psycopg.connect(connect_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.mark.asyncio
async def test_bootstrap_transaction_race_and_api_login(bootstrap_database, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.database import get_db
    from app.main import app
    from app.repositories.audit_log_repository import AuditLogRepository
    from app.core.security import verify_password

    migration, api_url = bootstrap_database
    password = secrets.token_urlsafe(32)
    engine = create_engine(make_url(migration).set(drivername="postgresql+psycopg"), hide_parameters=True)
    api_engine = create_async_engine(api_url, hide_parameters=True)
    try:
        # Audit failure must leave no account and no audit entry.
        with monkeypatch.context() as patch:
            original = AuditLogRepository.create_audit_log
            def fail_audit(*args, **kwargs):
                original(*args, **kwargs)
                raise RuntimeError("injected audit failure")
            patch.setattr(AuditLogRepository, "create_audit_log", fail_audit)
            with pytest.raises(RuntimeError, match="injected audit failure"):
                await asyncio.to_thread(bootstrap, migration, "bootstrap-admin", password)
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM users")) == 0
            assert conn.scalar(text("SELECT count(*) FROM audit_logs")) == 0
        # The API identity cannot call the privileged bootstrap.
        with pytest.raises(BootstrapError, match="non-migrator"):
            await asyncio.to_thread(bootstrap, api_url, "bootstrap-admin", password)

        def attempt(username):
            try:
                return username, bootstrap(migration, username, password)
            except BootstrapError as exc:
                assert "already exists" in str(exc)
                return username, None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, ["bootstrap-admin-a", "bootstrap-admin-b"]))
        winners = [(name, ident) for name, ident in results if ident is not None]
        assert len(winners) == 1
        username, user_id = winners[0]
        with pytest.raises(BootstrapError, match="already exists"):
            await asyncio.to_thread(bootstrap, migration, "bootstrap-admin-c", password)
        with pytest.raises(BootstrapError, match="Username already exists"):
            await asyncio.to_thread(bootstrap, migration, username, password, additional=True)
        with Session(engine) as session:
            row = session.execute(text("SELECT id, role, is_active, hashed_password, password_hash FROM users")).one()
            assert row.id == user_id and row.role == "Admin" and row.is_active
            assert row.hashed_password == row.password_hash and row.hashed_password.startswith("$argon2id$")
            assert verify_password(password, row.hashed_password)
            audit = session.execute(text("SELECT event_type, actor_id, target_id, outcome FROM audit_logs")).one()
            assert tuple(audit) == ("ADMIN_BOOTSTRAPPED", None, user_id, "success")
            assert AuditLogRepository(session).verify_chain()["valid"]

        sessions = async_sessionmaker(api_engine, expire_on_commit=False)
        async def override_db():
            async with sessions() as session:
                yield session
        monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/auth/login", data={"username": username, "password": password})
            assert response.status_code == 200
            headers = {"Authorization": "Bearer " + response.json()["access_token"]}
            assert (await client.get("/outbox/summary", headers=headers)).status_code == 200
            assert (await client.get("/outbox", headers=headers)).status_code == 200
            assert (await client.post("/auth/login", data={"username": username, "password": "wrong"})).status_code == 401
        extra = await asyncio.to_thread(bootstrap, migration, "bootstrap-admin-extra", password, additional=True)
        assert extra != user_id
        with Session(engine) as session:
            assert session.scalar(text("SELECT count(*) FROM users")) == 2
            assert session.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='ADMIN_BOOTSTRAPPED'")) == 2
            assert session.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='AUTH_LOGIN_FAILED'")) == 1
            assert AuditLogRepository(session).verify_chain()["valid"]
    finally:
        await api_engine.dispose()
        engine.dispose()
