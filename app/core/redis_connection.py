"""Single configuration contract for the dispatcher and ARQ worker."""
from arq import create_pool
from arq.connections import RedisSettings

from app.config.settings import DispatcherRuntimeSettings, settings
from app.core.redis_security import QUEUE_NAME
from app.workers.serialization import deserialize_job, serialize_job


def redis_settings_for(identity: str) -> RedisSettings:
    if identity == "dispatcher":
        if settings.ENVIRONMENT.lower() in {"production", "staging"} and not isinstance(settings, DispatcherRuntimeSettings):
            raise RuntimeError("Production Redis publishing requires dispatcher runtime")
        username, password = "eop_dispatcher", getattr(settings, "REDIS_DISPATCHER_PASSWORD", None)
    elif identity == "worker":
        username, password = "eop_worker", settings.REDIS_WORKER_PASSWORD
    else:
        raise ValueError("Unknown Redis identity")
    secret = password.get_secret_value() if password else ""
    if settings.ENVIRONMENT.lower() in {"production", "staging"} and not secret:
        raise RuntimeError("Authenticated Redis credentials are required")
    return RedisSettings(host=settings.REDIS_HOST, port=settings.REDIS_PORT,
                         username=username if secret else None, password=secret or None)


async def create_eop_pool(connection: RedisSettings | None = None):
    return await create_pool(connection or redis_settings_for("dispatcher"),
                             job_serializer=serialize_job, job_deserializer=deserialize_job,
                             default_queue_name=QUEUE_NAME)
