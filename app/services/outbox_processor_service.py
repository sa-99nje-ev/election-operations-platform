import json
import logging
import uuid
from datetime import datetime
from typing import Any
from uuid import UUID

from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.repositories.outbox_event_repository import OutboxEventRepository, database_now
from app.core.tracing import extract_trace_context
from app.core.redis_security import JOB_PREFIX
from app.models.outbox_event import OutboxEvent
from app.models.voting_record import VotingRecord
from app.models.user import User
from app.utils.authorization import authorize_action

logger = logging.getLogger(__name__)
MAX_GENERATION = 2147483647


class GenerationExhausted(Exception):
    """No further generation is representable by the persistent integer."""
    pass


class OutboxProcessorService:
    """Dispatch committed outbox events as idempotently named ARQ jobs."""

    def __init__(self, session: Any, arq_pool: Any | None = None):
        self.session = session
        self.arq_pool = arq_pool
        self.outbox_repo = OutboxEventRepository(session)

    async def reconcile_missing_events(self, limit: int = 100, since: datetime | None = None) -> int:
        if not 1 <= limit <= 500:
            raise ValueError("Invalid reconcile limit")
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
        if since is not None:
            statement = statement.where(VotingRecord.voted_at >= since)
        result = await self.session.execute(statement)
        vote_ids = list(result.scalars().all())
        if not vote_ids:
            await self.session.commit()
            return 0

        created_at = await database_now(self.session)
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

    async def drain_pending(self, limit: int = 50, *, reconcile: bool = True) -> int:
        if reconcile:
            await self.reconcile_missing_events()
        if self.arq_pool is None:
            return 0

        with trace.get_tracer(__name__).start_as_current_span("outbox.claim"):
            events = await self.outbox_repo.claim_pending(limit=limit)
            # Capture immutable claim data before releasing locks. ORM rows may
            # subsequently be changed by another process or expired by a session.
            claims = [(e.id, e.delivery_generation, e.attempts, e.trace_context) for e in events]
            await self.session.commit()

        dispatched = 0
        for event_id, generation, attempt, trace_context in claims:
            try:
                carrier = json.loads(trace_context) if trace_context else {}
                if not isinstance(carrier, dict):
                    carrier = {}
            except (TypeError, ValueError):
                carrier = {}
            job_payload = {"event_id": str(event_id), "delivery_generation": generation,
                           "claim_attempt": attempt, "trace_context": carrier}
            parent_context = extract_trace_context(carrier)
            with trace.get_tracer(__name__).start_as_current_span("outbox.dispatch", context=parent_context):
                try:
                    job = await self.arq_pool.enqueue_job(
                        "process_outbox_event", job_payload,
                        _job_id=f"{JOB_PREFIX}-{event_id}-g{generation}-a{attempt}",
                    )
                except Exception:
                    await self.outbox_repo.mark_retry(event_id, generation, attempt)
                    await self.session.commit()
                    logger.warning("Outbox dispatch failed")
                    continue
                if job is None:
                    await self.outbox_repo.mark_retry(event_id, generation, attempt, suppressed=True)
                    await self.session.commit()
                    logger.warning("Outbox job identity suppressed")
                    continue
                # The worker may already have acknowledged. A stale dispatch
                # outcome must never overwrite a newer claim or acknowledgement.
                await self.outbox_repo.record_dispatch_outcome(event_id, generation, attempt)
                await self.session.commit()
                dispatched += 1
        return dispatched

    async def requeue_failed(self, event_id: UUID, actor: User, *, commit: bool = True) -> int | None:
        authorize_action(actor, "outbox.requeue")
        event = await self.outbox_repo.get_by_id_for_update(event_id)
        if event is None or event.status != "FAILED":
            return None
        if event.delivery_generation >= MAX_GENERATION:
            raise GenerationExhausted()
        event.status = "RETRY"
        event.delivery_generation += 1
        event.attempts = 0
        event.available_at = await database_now(self.session)
        event.locked_until = None
        event.last_error = None
        event.last_dispatch_outcome = None
        generation = event.delivery_generation
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return generation
