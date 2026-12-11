import asyncio
import os
import secrets
import shutil
import subprocess
import sys
import uuid
from datetime import date

import docker
import pytest
from arq.worker import Worker
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from app.models.audit_log import AuditLog
from app.models.constituency import Constituency
from app.models.identity_verification import IdentityVerification
from app.models.outbox_event import OutboxEvent
from app.models.user import User
from app.models.voter import Voter
from app.services.identity_verification_service import attest_in_person
from app.dispatcher import DispatcherState, cycle
from app.workers import voting_worker
from tests.synthetic_workflow import exercise_synthetic_workflow
from tests.redis_fixture import authenticated_pools
from app.core.redis_security import QUEUE_NAME
from app.workers.serialization import deserialize_job, serialize_job


@pytest.mark.asyncio
async def test_container_migrations_roles_dispatch_and_worker_ack(monkeypatch, caplog):
    try:
        docker.from_env().ping()
    except docker.errors.DockerException as exc:
        pytest.skip(f"Docker unavailable: {type(exc).__name__}")
    psql = shutil.which("psql")
    if not psql:
        pytest.skip("PostgreSQL client is unavailable for restricted-role bootstrap")

    password = secrets.token_urlsafe(24)
    with (
        PostgresContainer(
            "postgres:17-alpine",
            username="container_admin",
            password=password,
            dbname="election_container_test",
            driver="psycopg",
        ) as postgres,
        RedisContainer("redis:7-alpine") as redis,
    ):
        admin = make_url(postgres.get_connection_url(driver="psycopg"))
        admin_async = admin.set(drivername="postgresql+asyncpg")
        env = os.environ.copy()
        env.update(
            {
                "PGHOST": admin.host,
                "PGPORT": str(admin.port),
                "PGUSER": admin.username,
                "PGPASSWORD": password,
                "PGDATABASE": admin.database,
                "DEBUG": "false",
                "ENVIRONMENT": "testing",
                "JWT_SECRET_KEY": secrets.token_urlsafe(32),
            }
        )
        env.pop("MIGRATION_TEST_SCHEMA", None)
        for role in ("API", "BALLOT", "WORKER", "MIGRATOR", "DASHBOARD", "DISPATCHER"):
            env[f"ELECTION_{role}_DB_USER"] = "container_" + role.lower()
            env[f"ELECTION_{role}_DB_PASSWORD"] = password
        subprocess.run(
            [psql, "-X", "-v", "ON_ERROR_STOP=1", "-f", "scripts/postgres/docker-entrypoint/10-bootstrap-roles.sql"],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        api_url = admin_async.set(username="container_api")
        worker_url = admin_async.set(username="container_worker")
        env["MIGRATION_DATABASE_URL"] = admin_async.set(username="container_migrator").render_as_string(
            hide_password=False
        )
        env["DATABASE_URL"] = env["MIGRATION_DATABASE_URL"]
        env["BALLOT_DATABASE_URL"] = ""
        for command in (
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            [sys.executable, "scripts/postgres/apply_runtime_privileges.py"],
        ):
            subprocess.run(command, env=env, check=True, capture_output=True, text=True, timeout=120)

        admin_engine = create_async_engine(admin_async)
        dispatcher_engine = create_async_engine(admin_async.set(username="container_dispatcher"))
        api_engine = create_async_engine(api_url)
        worker_engine = create_async_engine(worker_url)
        ballot_engine = create_async_engine(admin_async.set(username="container_ballot"))
        admin_factory = async_sessionmaker(admin_engine, expire_on_commit=False)
        api_factory = async_sessionmaker(api_engine, expire_on_commit=False)
        dispatcher_factory = async_sessionmaker(dispatcher_engine, expire_on_commit=False)
        monkeypatch.setattr(
            voting_worker, "AsyncSessionLocal", async_sessionmaker(worker_engine, expire_on_commit=False)
        )
        pool = None
        worker_pool = None
        worker = None
        try:
            async with admin_factory() as session:
                district = Constituency(id=uuid.uuid4(), name="container-synthetic", region="test")
                officer = User(
                    id=uuid.uuid4(),
                    username="container-officer",
                    role="POLLING_OFFICER",
                    constituency_id=district.id,
                    is_active=True,
                )
                voter = Voter(
                    id=uuid.uuid4(),
                    national_id="container-synthetic",
                    full_name="Synthetic",
                    dob=date(1990, 1, 1),
                    constituency_id=district.id,
                    status="active",
                )
                session.add(district)
                await session.flush()
                session.add_all([officer, voter])
                await session.commit()
            async with api_factory() as session:
                verification = await attest_in_person(session, voter.id, uuid.uuid4(), officer)
                verification_id = verification.id
            async with admin_factory() as session:
                assert (await session.get(IdentityVerification, verification_id)).officer_id == officer.id
                assert (
                    await session.execute(select(AuditLog.event_type).where(AuditLog.target_id == verification_id))
                ).scalar_one() == "VOTER_IDENTITY_ATTESTED"
                assert (await session.get(Voter, voter.id)).user_id is None
            async with worker_engine.connect() as connection:
                allowed = await connection.scalar(
                    text("SELECT has_table_privilege(current_user, 'identity_verifications', 'SELECT')")
                )
                assert not allowed
            async with admin_factory() as session:
                event = OutboxEvent(
                    aggregate_type="voting_record", aggregate_id=uuid.uuid4(), event_type="vote.accepted", payload="{}"
                )
                session.add(event)
                await session.commit()
                event_id = event.id
            pool, worker_pool = await authenticated_pools(
                redis.get_container_host_ip(), int(redis.get_exposed_port(6379))
            )
            state = DispatcherState()
            await cycle(dispatcher_factory, pool, state)
            assert state.dispatched == 1
            worker = Worker(
                functions=voting_worker.WorkerSettings.functions,
                redis_pool=worker_pool,
                queue_name=QUEUE_NAME,
                job_serializer=serialize_job,
                job_deserializer=deserialize_job,
                burst=True,
                handle_signals=False,
                poll_delay=0.1,
            )
            await worker.async_run()
            assert worker.jobs_complete == 1
            async with admin_factory() as session:
                result = (
                    await session.execute(
                        select(OutboxEvent.status, OutboxEvent.attempts).where(OutboxEvent.id == event_id)
                    )
                ).one()
            assert result == ("PROCESSED", 1)
            await exercise_synthetic_workflow(
                admin_engine=admin_engine,
                admin_url=admin_async,
                api_factory=api_factory,
                dispatcher_factory=dispatcher_factory,
                ballot_engine=ballot_engine,
                pool=pool,
                worker_pool=worker_pool,
                district_id=district.id,
                officer=officer,
                monkeypatch=monkeypatch,
                caplog=caplog,
            )
        finally:
            if worker is not None and sys.platform == "win32":
                # ARQ 0.28 close() references SIGUSR1, which Windows does not provide.
                await asyncio.gather(*worker.tasks.values())
                await worker_pool.delete(worker.health_check_key)
                await worker_pool.aclose()
            elif worker is not None:
                await worker.close()
            elif worker_pool is not None:
                await worker_pool.aclose()
            if pool is not None:
                await pool.aclose()
            await admin_engine.dispose()
            await api_engine.dispose()
            await dispatcher_engine.dispose()
            await worker_engine.dispose()
            await ballot_engine.dispose()
