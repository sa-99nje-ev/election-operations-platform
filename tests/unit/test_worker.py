import json
import os
import subprocess
import sys
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.outbox_event import OutboxEvent
from app.workers.voting_worker import process_outbox_event


@pytest_asyncio.fixture
async def in_memory_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_worker_acknowledgement_is_idempotent(in_memory_db):
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload=json.dumps({"vote_id": str(uuid.uuid4())}),
        status="PROCESSING",
        attempts=1,
    )
    async with in_memory_db() as session:
        session.add(event)
        await session.commit()

    with patch("app.workers.voting_worker.AsyncSessionLocal", in_memory_db):
        first = await process_outbox_event({}, str(event.id), 1, {})
        replay = await process_outbox_event({}, str(event.id), 1, {})

    assert first["status"] == "PROCESSED"
    assert replay["status"] == "PROCESSED"
    async with in_memory_db() as session:
        persisted = await session.get(OutboxEvent, event.id)
        assert persisted.status == "PROCESSED"


@pytest.mark.asyncio
async def test_stale_worker_claim_cannot_acknowledge_newer_attempt(in_memory_db):
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload="{}",
        status="PROCESSING",
        attempts=2,
    )
    async with in_memory_db() as session:
        session.add(event)
        await session.commit()

    with patch("app.workers.voting_worker.AsyncSessionLocal", in_memory_db):
        stale = await process_outbox_event({}, str(event.id), 1, {})

    assert stale["status"] == "PROCESSING"
    async with in_memory_db() as session:
        persisted = await session.get(OutboxEvent, event.id)
        assert persisted.status == "PROCESSING"
        assert persisted.attempts == 2


def test_worker_models_configure_in_fresh_process():
    env = os.environ.copy()
    env["DEBUG"] = "false"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import app.workers.voting_worker; from sqlalchemy.orm import configure_mappers; configure_mappers()",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
