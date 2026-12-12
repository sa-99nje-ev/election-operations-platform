"""Redis ACL rules shared by deployment and disposable integration tests."""
import hashlib
import re

QUEUE_NAME = "arq:eop:json:v1"
JOB_PREFIX = "eop-json-v1-outbox"
USERS = ("eop_dispatcher", "eop_worker", "eop_health")
# Allow only ARQ 0.28 queue/transaction operations, plus its startup info probes.
# Separate identities aid credential isolation; both job identities need queue writes.
JOB_RULES = (
    "resetkeys", "resetchannels", "-@all", "~arq:*",
    "+ping", "+select", "+info", "+dbsize", "+client|setinfo", "+client|setname",
    "+get", "+mget", "+set", "+setex", "+psetex", "+del", "+exists", "+incr", "+incrby", "+expire",
    "+pexpire", "+ttl", "+pttl", "+zadd", "+zrem", "+zscore", "+zcard", "+zrange",
    "+zrangebyscore", "+zincrby", "+zremrangebyscore", "+watch", "+unwatch", "+multi", "+exec", "+discard",
)
HEALTH_RULES = ("resetkeys", "resetchannels", "-@all", "+ping")


def acl_tokens(user: str, password: str) -> list[str]:
    if user not in USERS or not re.fullmatch(r"[a-f0-9]{64}", password):
        raise ValueError("Invalid Redis ACL identity or non-random-format credential")
    rules = HEALTH_RULES if user == "eop_health" else JOB_RULES
    return ["reset", "on", "#" + hashlib.sha256(password.encode()).hexdigest(), *rules]


def render_acl(passwords: dict[str, str]) -> str:
    if set(passwords) != set(USERS) or len(set(passwords.values())) != len(USERS):
        raise ValueError("Redis identities require three distinct credentials")
    return "user default reset off\n" + "".join(
        "user " + user + " " + " ".join(acl_tokens(user, passwords[user])) + "\n" for user in USERS
    )

# Only the authentication limiter identity can access LIMITER keys. No queue keys,
# key enumeration, configuration, flush, publish, or administrative commands.
RATE_LIMIT_RULES = ('resetkeys','resetchannels','-@all','~LIMITER*',
                    '+ping','+select','+client|setinfo','+client|setname',
                    '+get','+incrby','+expire','+ttl','+exists','+evalsha','+script|load')


def rate_limit_acl(password):
    if not re.fullmatch(r'[a-f0-9]{64}',password):
        raise ValueError('Invalid rate-limit credential')
    return 'user ratelimit reset on #' + hashlib.sha256(password.encode()).hexdigest() + ' ' + ' '.join(RATE_LIMIT_RULES) + '\n'
