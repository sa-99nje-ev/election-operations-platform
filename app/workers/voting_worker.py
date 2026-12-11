import logging
import os

from app.config.settings import WorkerRuntimeSettings, settings
from app.core.redis_connection import redis_settings_for
from app.core.redis_security import QUEUE_NAME
from app.workers.serialization import OutboxJob, deserialize_job, serialize_job
from opentelemetry import trace
from sqlalchemy.exc import SQLAlchemyError

from app.core.tracing import configure_tracing, extract_trace_context
from app.database import AsyncSessionLocal, engine
from app.repositories.outbox_event_repository import OutboxEventRepository

logger = logging.getLogger("arq.worker")


async def startup(ctx: dict) -> None:
    if settings.ENVIRONMENT.lower() in {"production", "staging"} and not isinstance(settings, WorkerRuntimeSettings):
        raise RuntimeError("Production workers require EOP_RUNTIME_ROLE=worker")
    configure_tracing(service_name=os.getenv("OTEL_SERVICE_NAME", "election-worker"), engine=engine)


async def process_outbox_event(
    ctx: dict,
    event_id: str,
    claim_attempt: int,
    trace_context: dict[str, str] | None = None,
) -> dict[str, str]:
    """Idempotently acknowledge a durable outbox event delivered by ARQ."""
    job = OutboxJob(event_id=event_id, claim_attempt=claim_attempt, trace_context=trace_context)
    parent_context = extract_trace_context(job.trace_context)
    with trace.get_tracer(__name__).start_as_current_span("outbox.consume", context=parent_context) as span:
        async with AsyncSessionLocal() as session:
            try:
                repository = OutboxEventRepository(session)
                status = await repository.acknowledge_claim(job.event_id, job.claim_attempt)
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
    redis_settings = redis_settings_for("worker")
    queue_name = QUEUE_NAME
    job_serializer = serialize_job
    job_deserializer = deserialize_job
