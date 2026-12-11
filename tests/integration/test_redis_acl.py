"""Exercise the actual ACL rules and authenticated ARQ delivery on disposable Redis."""
import secrets
import uuid

import docker
import pytest
from arq.connections import RedisSettings
from arq.worker import Worker
from redis.asyncio import Redis
from redis.exceptions import AuthenticationError, NoPermissionError
from testcontainers.redis import RedisContainer

from app.core.redis_connection import create_eop_pool
from app.core.redis_security import QUEUE_NAME, USERS, acl_tokens
from app.workers.serialization import deserialize_job, serialize_job


async def example_job(ctx, event_id):
    return {"event_id": event_id}


@pytest.mark.asyncio
async def test_authenticated_json_queue_and_acl_denials():
    # A Docker failure must fail the mandatory regression gate, not silently skip.
    docker.from_env().ping()
    passwords = {user: secrets.token_hex(32) for user in USERS}
    with RedisContainer("redis:7-alpine") as container:
        host = container.get_container_host_ip()
        port = int(container.get_exposed_port(6379))
        admin = Redis(host=host, port=port)
        try:
            for user in USERS:
                await admin.execute_command("ACL", "SETUSER", user, *acl_tokens(user, passwords[user]))
            await admin.execute_command("ACL", "SETUSER", "default", "off")
        finally:
            await admin.aclose()
        anonymous = Redis(host=host, port=port)
        try:
            with pytest.raises(AuthenticationError):
                await anonymous.ping()
        finally:
            await anonymous.aclose()
        health = Redis(host=host, port=port, username="eop_health", password=passwords["eop_health"])
        producer = None
        consumer = None
        try:
            assert await health.ping()
            with pytest.raises(NoPermissionError):
                await health.get(QUEUE_NAME)
            producer = await create_eop_pool(RedisSettings(host=host, port=port, username="eop_dispatcher",
                                                          password=passwords["eop_dispatcher"]))
            consumer = await create_eop_pool(RedisSettings(host=host, port=port, username="eop_worker",
                                                          password=passwords["eop_worker"]))
            for pool in (producer, consumer):
                with pytest.raises(NoPermissionError):
                    await pool.config_get("*")
                with pytest.raises(NoPermissionError):
                    await pool.set("outside:eop", "denied")
            event_id = str(uuid.uuid4())
            job = await producer.enqueue_job("example_job", event_id)
            assert job is not None
            worker = Worker(functions=[example_job], redis_pool=consumer, queue_name=QUEUE_NAME,
                            job_serializer=serialize_job, job_deserializer=deserialize_job,
                            burst=True, handle_signals=False, poll_delay=0.1)
            await worker.async_run()
            assert worker.jobs_complete == 1 and worker.jobs_failed == 0
            assert await job.result(timeout=3) == {"event_id": event_id}
        finally:
            await health.aclose()
            if producer is not None:
                await producer.aclose()
            if consumer is not None:
                await consumer.aclose()
