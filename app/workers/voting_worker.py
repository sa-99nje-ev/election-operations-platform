import logging
import os
from uuid import UUID

from arq.connections import RedisSettings
from opentelemetry import trace
from sqlalchemy.exc import SQLAlchemyError

from app.core.tracing import configure_tracing, extract_trace_context
from app.database import AsyncSessionLocal, engine
from app.repositories.outbox_event_repository import OutboxEventRepository

logger = logging.getLogger("arq.worker")


async def startup(ctx: dict) -> None:
    configure_tracing(service_name=os.getenv("OTEL_SERVICE_NAME", "election-worker"), engine=engine)


async def process_outbox_event(
    ctx: dict,
    event_id: str,
    claim_attempt: int,
    trace_context: dict[str, str] | None = None,
) -> dict[str, str]:
    """Idempotently acknowledge a durable outbox event delivered by ARQ."""
    parent_context = extract_trace_context(trace_context)
    with trace.get_tracer(__name__).start_as_current_span("outbox.consume", context=parent_context) as span:
        try:
            parsed_event_id = UUID(event_id)
        except ValueError as exc:
            raise ValueError("Invalid outbox event ID") from exc

        async with AsyncSessionLocal() as session:
            try:
                repository = OutboxEventRepository(session)
                status = await repository.acknowledge_claim(parsed_event_id, claim_attempt)
                await session.commit()
            except SQLAlchemyError:
                await session.rollback()
                raise

        if status is None:
            return {"status": "MISSING", "event_id": event_id}
        if status == "PROCESSED":
            logger.info("Outbox event processed")
        return {"status": status, "event_id": event_id}


class WorkerSettings:
    functions = [process_outbox_event]
    on_startup = startup
    max_tries = 5
    job_timeout = 300
    redis_settings = RedisSettings(
        host=os.getenv("REDIS_HOST", "localhost"),
        port=int(os.getenv("REDIS_PORT", "6379")),
    )
