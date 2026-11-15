from datetime import datetime, timedelta, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent
from app.repositories.base import BaseRepository


class OutboxEventRepository(BaseRepository[OutboxEvent]):
    def __init__(self, session: AsyncSession):
        super().__init__(OutboxEvent, session)

    async def get_by_id_for_update(self, event_id: UUID) -> OutboxEvent | None:
        statement = select(OutboxEvent).where(OutboxEvent.id == event_id).with_for_update()
        result = await self.session.execute(statement)
        return result.scalars().first()

    async def claim_pending(
        self,
        limit: int = 50,
        lease_seconds: int = 360,
        max_attempts: int = 8,
    ) -> Sequence[OutboxEvent]:
        now = datetime.now(timezone.utc)
        claimable = or_(
            (OutboxEvent.status.in_(("PENDING", "RETRY")) & (OutboxEvent.available_at <= now)),
            ((OutboxEvent.status == "PROCESSING") & (OutboxEvent.locked_until <= now)),
        )
        statement = (
            select(OutboxEvent)
            .where(claimable)
            .order_by(OutboxEvent.created_at, OutboxEvent.id)
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        claimed = list(result.scalars().all())

        for event in claimed:
            if event.attempts >= max_attempts:
                event.status = "FAILED"
                event.locked_until = None
                event.last_error = event.last_error or "Delivery attempts exhausted"
                continue

            event.attempts += 1
            event.status = "PROCESSING"
            event.locked_until = now + timedelta(seconds=lease_seconds)
            if event.last_error is None and event.attempts > 1:
                event.last_error = "Previous delivery lease expired"

        await self.session.flush()
        return [event for event in claimed if event.status == "PROCESSING"]

    async def mark_processed(self, event_id: UUID) -> bool:
        event = await self.get_by_id_for_update(event_id)
        if event is None or event.status == "PROCESSED":
            return False
        if event.status == "FAILED":
            return False
        event.status = "PROCESSED"
        event.processed_at = datetime.now(timezone.utc)
        event.locked_until = None
        event.last_error = None
        await self.session.flush()
        return True

    async def acknowledge_claim(self, event_id: UUID, claim_attempt: int) -> str | None:
        if claim_attempt < 1:
            raise ValueError("Claim attempt must be positive")
        statement = (
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.status == "PROCESSING",
                OutboxEvent.attempts == claim_attempt,
            )
            .values(
                status="PROCESSED",
                processed_at=datetime.now(timezone.utc),
                locked_until=None,
                last_error=None,
            )
            .returning(OutboxEvent.status)
        )
        result = await self.session.execute(statement)
        status = result.scalar_one_or_none()
        if status is not None:
            await self.session.flush()
            return status

        result = await self.session.execute(select(OutboxEvent.status).where(OutboxEvent.id == event_id))
        return result.scalar_one_or_none()

    async def mark_retry(
        self,
        event_id: UUID,
        error: str,
        max_attempts: int = 8,
        max_backoff_seconds: int = 300,
    ) -> None:
        event = await self.get_by_id(event_id)
        if event is None or event.status == "PROCESSED":
            return

        event.locked_until = None
        event.last_error = error[:2000]
        if event.attempts >= max_attempts:
            event.status = "FAILED"
            return

        event.status = "RETRY"
        delay = min(2 ** max(event.attempts - 1, 0), max_backoff_seconds)
        event.available_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        await self.session.flush()

    async def list_pending(self, limit: int = 50) -> Sequence[OutboxEvent]:
        statement = (
            select(OutboxEvent)
            .where(OutboxEvent.status.in_(("PENDING", "RETRY", "PROCESSING")))
            .order_by(OutboxEvent.created_at, OutboxEvent.id)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.scalars().all()
