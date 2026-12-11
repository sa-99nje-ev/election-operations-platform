"""Configure the exact deployment ACL on a newly created disposable Redis instance."""
import secrets

from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.core.redis_connection import create_eop_pool
from app.core.redis_security import USERS, acl_tokens


async def authenticated_pools(host, port):
    passwords = {user: secrets.token_hex(32) for user in USERS}
    admin = Redis(host=host, port=port)
    try:
        for user in USERS:
            await admin.execute_command("ACL", "SETUSER", user, *acl_tokens(user, passwords[user]))
        await admin.execute_command("ACL", "SETUSER", "default", "off")
    finally:
        await admin.aclose()
    producer = await create_eop_pool(RedisSettings(host=host, port=port, username="eop_dispatcher",
                                                  password=passwords["eop_dispatcher"]))
    try:
        consumer = await create_eop_pool(RedisSettings(host=host, port=port, username="eop_worker",
                                                      password=passwords["eop_worker"]))
    except BaseException:
        await producer.aclose()
        raise
    return producer, consumer
