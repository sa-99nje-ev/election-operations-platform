"""Real Redis proves ARQ result-retention suppression and generation-scoped IDs."""
import asyncio
import uuid

import pytest
from arq.worker import Worker
from testcontainers.redis import RedisContainer

from app.core.redis_security import JOB_PREFIX, QUEUE_NAME
from app.workers.serialization import deserialize_job, serialize_job
from tests.redis_fixture import authenticated_pools


async def synthetic_job(ctx, payload):
    return payload


@pytest.mark.asyncio
async def test_retained_arq_result_suppresses_same_id_not_next_generation():
    with RedisContainer("redis:7-alpine") as redis:
        producer, consumer = await authenticated_pools(redis.get_container_host_ip(), int(redis.get_exposed_port(6379)))
        worker = None
        try:
            event_id = str(uuid.uuid4())
            key = f"{JOB_PREFIX}-{event_id}-g0-a1"
            payload = {"event_id": event_id, "delivery_generation": 0, "claim_attempt": 1}
            job = await producer.enqueue_job("synthetic_job", payload, _job_id=key)
            assert job is not None
            worker = Worker(functions=[synthetic_job], redis_pool=consumer, queue_name=QUEUE_NAME,
                            job_serializer=serialize_job, job_deserializer=deserialize_job,
                            burst=True, handle_signals=False, poll_delay=0.1, keep_result=3600)
            await worker.async_run()
            await asyncio.gather(*worker.tasks.values())
            assert worker.jobs_complete == 1 and worker.jobs_failed == 0
            assert await job.result(timeout=3) == payload
            assert await producer.enqueue_job("synthetic_job", payload, _job_id=key) is None
            payload["delivery_generation"] = 1
            assert await producer.enqueue_job("synthetic_job", payload,
                                              _job_id=f"{JOB_PREFIX}-{event_id}-g1-a1") is not None
        finally:
            if worker is not None:
                await asyncio.gather(*worker.tasks.values())
            await producer.aclose()
            await consumer.aclose()
