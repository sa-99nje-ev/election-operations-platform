import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.core.redis_security import JOB_PREFIX
from app.models.outbox_event import OutboxEvent
from app.services.outbox_processor_service import OutboxProcessorService
from app.workers.voting_worker import WorkerSettings


@pytest_asyncio.fixture
async def outbox_processor_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatches_redacted_event_with_attempt_scoped_job_id(outbox_processor_session):
    session = outbox_processor_session
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload=json.dumps({"vote_id": str(uuid.uuid4())}),
        trace_context=json.dumps({"traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"}),
        status="PENDING",
    )
    session.add(event)
    await session.commit()

    class FakeArq:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, args, kwargs))

    arq_pool = FakeArq()
    processor = OutboxProcessorService(session=session, arq_pool=arq_pool)
    dispatched = await processor.drain_pending(limit=10)

    assert dispatched == 1
    name, args, kwargs = arq_pool.jobs[0]
    assert name == "process_outbox_event"
    assert args == (str(event.id), 1)
    assert kwargs["_job_id"] == f"{JOB_PREFIX}-{event.id}-1"
    assert kwargs["trace_context"]["traceparent"].startswith("00-")

    reloaded = await session.get(OutboxEvent, event.id)
    assert reloaded.status == "PROCESSING"
    assert reloaded.attempts == 1
    assert reloaded.locked_until is not None
    lease_deadline = reloaded.locked_until
    if lease_deadline.tzinfo is None:
        lease_deadline = lease_deadline.replace(tzinfo=timezone.utc)
    assert lease_deadline > datetime.now(timezone.utc) + timedelta(seconds=WorkerSettings.job_timeout)
    assert "candidate_id" not in reloaded.payload
    assert "voter_id" not in reloaded.payload


@pytest.mark.asyncio
async def test_enqueue_failure_schedules_bounded_retry(outbox_processor_session):
    session = outbox_processor_session
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload="{}",
        status="PENDING",
    )
    session.add(event)
    await session.commit()

    class UnavailableArq:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("Redis unavailable")

    processor = OutboxProcessorService(session=session, arq_pool=UnavailableArq())
    assert await processor.drain_pending() == 0

    reloaded = await session.get(OutboxEvent, event.id)
    assert reloaded.status == "RETRY"
    assert reloaded.attempts == 1
    assert reloaded.available_at > datetime.now(timezone.utc)
    assert "Redis unavailable" in reloaded.last_error


@pytest.mark.asyncio
async def test_exhausted_claims_become_terminal_failed(outbox_processor_session):
    session = outbox_processor_session
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload="{}",
        status="PROCESSING",
        attempts=8,
        locked_until=datetime(2000, 1, 1, tzinfo=timezone.utc),
    )
    session.add(event)
    await session.commit()

    class FakeArq:
        async def enqueue_job(self, *args, **kwargs):
            raise AssertionError("exhausted event must not be dispatched")

    processor = OutboxProcessorService(session=session, arq_pool=FakeArq())
    assert await processor.drain_pending() == 0
    reloaded = await session.get(OutboxEvent, event.id)
    assert reloaded.status == "FAILED"
    assert reloaded.last_error == "Delivery attempts exhausted"


@pytest.mark.asyncio
async def test_expired_processing_lease_is_reclaimed(outbox_processor_session):
    session = outbox_processor_session
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload="{}",
        status="PROCESSING",
        attempts=2,
        locked_until=datetime(2000, 1, 1, tzinfo=timezone.utc),
    )
    session.add(event)
    await session.commit()

    class FakeArq:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, *args, **kwargs):
            self.jobs.append((args, kwargs))

    arq_pool = FakeArq()
    processor = OutboxProcessorService(session=session, arq_pool=arq_pool)
    assert await processor.drain_pending() == 1

    reloaded = await session.get(OutboxEvent, event.id)
    assert reloaded.status == "PROCESSING"
    assert reloaded.attempts == 3
    assert len(arq_pool.jobs) == 1
    assert arq_pool.jobs[0][1]["_job_id"] == f"{JOB_PREFIX}-{event.id}-3"


@pytest.mark.asyncio
async def test_failed_event_requires_explicit_requeue(outbox_processor_session):
    session = outbox_processor_session
    event = OutboxEvent(
        aggregate_type="voting_record",
        aggregate_id=uuid.uuid4(),
        event_type="vote.accepted",
        payload="{}",
        status="FAILED",
        attempts=8,
        last_error="retry limit reached",
    )
    session.add(event)
    await session.commit()

    processor = OutboxProcessorService(session=session)
    assert await processor.requeue_failed(event.id, actor=SimpleNamespace(role="ADMIN", constituency_id=None)) is True
    reloaded = await session.get(OutboxEvent, event.id)
    assert reloaded.status == "RETRY"
    assert reloaded.attempts == 0
    assert reloaded.last_error is None
