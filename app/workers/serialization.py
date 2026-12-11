"""JSON-only ARQ wire contract. No legacy deserialization fallback."""
import json
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

MAX_MESSAGE = 64 * 1024


def serialize_job(value: dict[str, Any]) -> bytes:
    # ARQ itself falls back to a string failure result if an exception cannot be serialized.
    data = json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > MAX_MESSAGE:
        raise ValueError("ARQ message exceeds size limit")
    return data


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-finite JSON value")


def deserialize_job(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_MESSAGE:
        raise ValueError("ARQ message exceeds size limit")
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


class OutboxJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    delivery_generation: int = Field(strict=True, ge=0, le=2147483647)
    claim_attempt: int = Field(strict=True, ge=1, le=64)
    trace_context: dict[str, str] | None = None
