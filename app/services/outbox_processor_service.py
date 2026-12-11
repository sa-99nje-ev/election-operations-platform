import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.repositories.outbox_event_repository import OutboxEventRepository
from app.core.tracing import extract_trace_context
from app.core.redis_security import JOB_PREFIX
from app.models.outbox_event import OutboxEvent
from app.models.voting_record import VotingRecord
from app.models.user import User
from app.utils.authorization import authorize_action

logger = logging.getLogger(__name__)


class OutboxProcessorService:
    """Dispatch committed outbox events as idempotently named ARQ jobs."""

    def __init__(self, session: Any, arq_pool: Any | None = None):
        self.session = session
        self.arq_pool = arq_pool
        self.outbox_repo = OutboxEventRepository(session)

    async def reconcile_missing_events(self, limit: int = 100) -> int:
        missing_event = (
            select(OutboxEvent.id)
            .where(
                OutboxEvent.event_type == "vote.accepted",
                OutboxEvent.aggregate_id == VotingRecord.id,
            )
            .exists()
        )
        statement = (
            select(VotingRecord.id)
            .where(VotingRecord.status == "COMMITTED", ~missing_event)
            .order_by(VotingRecord.id)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        vote_ids = list(result.scalars().all())
        if not vote_ids:
            return 0

        created_at = datetime.now(timezone.utc)
        rows = [
            {
                "id": uuid.uuid4(),
                "aggregate_type": "voting_record",
                "aggregate_id": vote_id,
                "event_type": "vote.accepted",
                "payload": json.dumps({"vote_id": str(vote_id)}, sort_keys=True),
                "status": "PENDING",
                "created_at": created_at,
                "available_at": created_at,
                "attempts": 0,
            }
            for vote_id in vote_ids
        ]

        dialect_name = self.session.bind.dialect.name
        if dialect_name == "postgresql":
            statement = (
                pg_insert(OutboxEvent).values(rows).on_conflict_do_nothing(constraint="uq_outbox_event_aggregate")
            )
            insert_result = await self.session.execute(statement)
            await self.session.commit()
            return insert_result.rowcount or 0

        self.session.add_all([OutboxEvent(**row) for row in rows])
        await self.session.commit()
        return len(rows)

    async def drain_pending(self, limit: int = 50) -> int:
        await self.reconcile_missing_events()
        if self.arq_pool is None:
            return 0

        with trace.get_tracer(__name__).start_as_current_span("outbox.claim"):
            events = await self.outbox_repo.claim_pending(limit=limit)
            await self.session.commit()

        dispatched = 0
        for event in events:
            carrier = json.loads(event.trace_context) if event.trace_context else {}
            parent_context = extract_trace_context(carrier)
            with trace.get_tracer(__name__).start_as_current_span("outbox.dispatch", context=parent_context):
                try:
                    await self.arq_pool.enqueue_job(
                        "process_outbox_event",
                        str(event.id),
                        event.attempts,
                        trace_context=carrier,
                        _job_id=f"{JOB_PREFIX}-{event.id}-{event.attempts}",
                    )
                except Exception as exc:
                    await self.outbox_repo.mark_retry(event.id, repr(exc))
                    await self.session.commit()
                    logger.exception("Outbox dispatch failed")
                    continue
                dispatched += 1

        return dispatched

    async def requeue_failed(self, event_id: UUID, actor: User) -> bool:
        authorize_action(actor, "outbox.requeue")
        event = await self.outbox_repo.get_by_id_for_update(event_id)
        if event is None or event.status != "FAILED":
            return False
        event.status = "RETRY"
        event.attempts = 0
        event.available_at = event.created_at
        event.locked_until = None
        event.last_error = None
        await self.session.commit()
        return True
