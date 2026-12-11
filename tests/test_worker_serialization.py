import json
import uuid

import pytest
from pydantic import ValidationError

from app.core.redis_security import QUEUE_NAME, USERS, render_acl
from app.workers.serialization import OutboxJob, deserialize_job, serialize_job
from app.workers.voting_worker import WorkerSettings


def test_worker_uses_json_contract():
    assert WorkerSettings.job_serializer is serialize_job
    assert WorkerSettings.job_deserializer is deserialize_job
    assert WorkerSettings.queue_name == QUEUE_NAME
    job = {"f": "process_outbox_event", "a": [{"event_id": str(uuid.uuid4()), "delivery_generation": 0, "claim_attempt": 1}], "k": {}}
    assert deserialize_job(serialize_job(job)) == job


@pytest.mark.parametrize("payload", [b"\x80\x04N.", b"[]", b'{"a":1,"a":2}', b'{"a":NaN}', b" " * 65537], ids=lambda _: 'invalid-payload')
def test_invalid_wire_payload_rejected(payload):
    with pytest.raises((ValueError, UnicodeError, json.JSONDecodeError)):
        deserialize_job(payload)


@pytest.mark.parametrize("attempt", [0, -1, 65, "1", True])
def test_invalid_claim_attempt_rejected(attempt):
    with pytest.raises(ValidationError):
        OutboxJob(event_id=str(uuid.uuid4()), delivery_generation=0, claim_attempt=attempt)


def test_invalid_uuid_and_extra_fields_rejected():
    with pytest.raises(ValidationError):
        OutboxJob(event_id="bad", delivery_generation=0, claim_attempt=1)
    with pytest.raises(ValidationError):
        OutboxJob.model_validate({"event_id": str(uuid.uuid4()), "delivery_generation": 0, "claim_attempt": 1, "extra": True})


def test_acl_is_hash_only_and_distinct():
    passwords = {user: str(i + 1) * 64 for i, user in enumerate(USERS)}
    result = render_acl(passwords)
    assert "user default reset off" in result
    assert all(value not in result for value in passwords.values())
    assert "+config" not in result and "+flushall" not in result
    with pytest.raises(ValueError):
        render_acl(dict.fromkeys(USERS, "a" * 64))

@pytest.mark.parametrize("generation", [-1, "0", True])
def test_invalid_generation_rejected(generation):
    with pytest.raises(ValidationError):
        OutboxJob(event_id=str(uuid.uuid4()), delivery_generation=generation, claim_attempt=1)
