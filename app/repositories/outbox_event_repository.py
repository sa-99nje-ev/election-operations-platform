"""Database-clock outbox claims and generation/attempt-fenced transitions."""
from datetime import datetime, timedelta, timezone
from random import uniform
from typing import Sequence
from uuid import UUID

from sqlalchemy import DateTime, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent
from app.repositories.base import BaseRepository


async def database_now(session: AsyncSession) -> datetime:
    """Use the DB clock (including the SQLite test clock), never the host clock."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        expression = func.clock_timestamp(type_=DateTime(timezone=True))
    elif dialect == "sqlite":
        expression = func.strftime("%Y-%m-%d %H:%M:%f", "now", type_=DateTime(timezone=True))
    else:
        raise RuntimeError("Unsupported outbox database dialect")
    value = await session.scalar(select(expression))
    if not isinstance(value, datetime):
        raise RuntimeError("Database clock did not return a timestamp")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class OutboxEventRepository(BaseRepository[OutboxEvent]):
    def __init__(self, session: AsyncSession):
        super().__init__(OutboxEvent, session)

    async def get_by_id_for_update(self, event_id: UUID) -> OutboxEvent | None:
        statement = (select(OutboxEvent).where(OutboxEvent.id == event_id)
                     .with_for_update().execution_options(populate_existing=True))
        return (await self.session.execute(statement)).scalars().first()

    async def claim_pending(self, limit: int = 50, lease_seconds: int = 360,
                            max_attempts: int = 8) -> Sequence[OutboxEvent]:
        if not 1 <= limit <= 500 or lease_seconds <= 0 or not 1 <= max_attempts <= 64:
            raise ValueError("Invalid outbox claim limits")
        now = await database_now(self.session)
        claimable = or_(
            (OutboxEvent.status.in_(("PENDING", "RETRY")) & (OutboxEvent.available_at <= now)),
            ((OutboxEvent.status == "PROCESSING") & (OutboxEvent.locked_until <= now)),
        )
        statement = (select(OutboxEvent).where(claimable)
                     .order_by(OutboxEvent.created_at, OutboxEvent.id)
                     .with_for_update(skip_locked=True).limit(limit)
                     .execution_options(populate_existing=True))
        claimed = list((await self.session.execute(statement)).scalars().all())
        # Read the clock after locking, so the claim gets a full lease.
        now = await database_now(self.session)
        for event in claimed:
            if event.attempts >= max_attempts:
                event.status = "FAILED"
                event.locked_until = None
                event.last_error = event.last_error or "Delivery attempts exhausted"
                event.last_dispatch_outcome = "EXHAUSTED"
                continue
            if event.status == "PROCESSING":
                event.last_error = "Previous delivery lease expired"
            event.attempts += 1
            event.status = "PROCESSING"
            event.locked_until = now + timedelta(seconds=lease_seconds)
            event.last_dispatch_outcome = "CLAIMED"
        await self.session.flush()
        return [event for event in claimed if event.status == "PROCESSING"]

    @staticmethod
    def _fence(event_id: UUID, generation: int, attempt: int):
        if type(generation) is not int or generation < 0 or type(attempt) is not int or not 1 <= attempt <= 64:
            raise ValueError("Invalid delivery fence")
        return (OutboxEvent.id == event_id, OutboxEvent.status == "PROCESSING",
                OutboxEvent.delivery_generation == generation, OutboxEvent.attempts == attempt)

    async def _transition(self, event_id: UUID, generation: int, attempt: int, **values) -> bool:
        statement = (update(OutboxEvent).where(*self._fence(event_id, generation, attempt))
                     .values(**values).returning(OutboxEvent.id)
                     .execution_options(synchronize_session="fetch"))
        return (await self.session.execute(statement)).scalar_one_or_none() is not None

    async def acknowledge_claim(self, event_id: UUID, generation: int, claim_attempt: int) -> str | None:
        now = await database_now(self.session)
        if await self._transition(event_id, generation, claim_attempt, status="PROCESSED",
                                  processed_at=now, locked_until=None, last_error=None,
                                  last_dispatch_outcome="ACKNOWLEDGED"):
            return "PROCESSED"
        row = (await self.session.execute(select(OutboxEvent.status, OutboxEvent.delivery_generation,
                                                 OutboxEvent.attempts).where(OutboxEvent.id == event_id))).one_or_none()
        if row is None:
            return None
        if row.status == "PROCESSED" and row.delivery_generation == generation and row.attempts == claim_attempt:
            return "PROCESSED"
        return "STALE"

    async def record_dispatch_outcome(self, event_id: UUID, generation: int, attempt: int) -> bool:
        return await self._transition(event_id, generation, attempt, last_dispatch_outcome="ENQUEUED")

    async def mark_retry(self, event_id: UUID, generation: int, attempt: int, *,
                         suppressed: bool = False, max_attempts: int = 8,
                         max_backoff_seconds: int = 300) -> bool:
        if not 1 <= max_attempts <= 64 or max_backoff_seconds <= 0:
            raise ValueError("Invalid retry limits")
        self._fence(event_id, generation, attempt)
        now = await database_now(self.session)
        # Suppressed IDs get a fixed delay. Other failures get bounded jitter.
        delay = 60 if suppressed else min(max_backoff_seconds, 2 ** (attempt - 1) * uniform(0.75, 1.25))
        return await self._transition(
            event_id, generation, attempt,
            status="FAILED" if attempt >= max_attempts else "RETRY",
            locked_until=None, available_at=now + timedelta(seconds=delay),
            last_error="Job identity already retained" if suppressed else "Redis unavailable or dispatch failed",
            last_dispatch_outcome="DUPLICATE_SUPPRESSED" if suppressed else "ENQUEUE_ERROR",
        )

    async def list_pending(self, limit: int = 50) -> Sequence[OutboxEvent]:
        statement = (select(OutboxEvent).where(OutboxEvent.status.in_(("PENDING", "RETRY", "PROCESSING")))
                     .order_by(OutboxEvent.created_at, OutboxEvent.id).limit(limit))
        return (await self.session.execute(statement)).scalars().all()
