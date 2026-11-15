"""Test-only synthetic account activation; never imported by the application."""

import asyncio
import hashlib
import os
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.config.settings import settings
from app.core.security import get_password_hash


class ActivationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: SecretStr = Field(min_length=32, max_length=128)
    username: str = Field(min_length=3, max_length=50)
    password: SecretStr = Field(min_length=12, max_length=128)


def test_activation_router(engine, *, expected_url, marker):
    if os.getenv("ELECTION_SYNTHETIC_ACTIVATION_TEST") != "true" or settings.ENVIRONMENT != "testing":
        raise RuntimeError("Synthetic activation requires an isolated test environment")
    if engine.url != expected_url or expected_url.drivername != "postgresql+asyncpg":
        raise RuntimeError("Synthetic activation database target mismatch")
    router = APIRouter()

    @router.post("/_synthetic/activate")
    async def activate(payload: ActivationPayload):
        if os.getenv("ELECTION_SYNTHETIC_ACTIVATION_TEST") != "true" or settings.ENVIRONMENT != "testing":
            raise HTTPException(status_code=404, detail="Unavailable")
        digest = hashlib.sha256(payload.code.get_secret_value().encode("utf-8")).hexdigest()
        password_hash = await asyncio.to_thread(get_password_hash, payload.password.get_secret_value())
        try:
            async with engine.begin() as connection:
                current_marker = await connection.scalar(text("SELECT marker FROM synthetic_test_environment"))
                if current_marker != marker:
                    raise HTTPException(status_code=404, detail="Unavailable")
                result = await connection.execute(
                    text(
                        "UPDATE synthetic_test_activations SET consumed_at=now() "
                        "WHERE secret_hash=:digest AND consumed_at IS NULL AND expires_at>now() "
                        "RETURNING voter_id, verification_id"
                    ),
                    {"digest": digest},
                )
                row = result.one_or_none()
                if row is None:
                    raise HTTPException(status_code=409, detail="Activation unavailable")
                verified = await connection.scalar(
                    text("SELECT count(*) FROM identity_verifications WHERE id=:verification AND voter_id=:voter"),
                    {"verification": row.verification_id, "voter": row.voter_id},
                )
                if verified != 1:
                    raise HTTPException(status_code=409, detail="Activation unavailable")
                account_id = uuid.uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO users (id, username, hashed_password, role, is_active) "
                        "VALUES (:id, :username, :password, 'VOTER', true)"
                    ),
                    {"id": account_id, "username": payload.username, "password": password_hash},
                )
                linked = await connection.execute(
                    text("UPDATE voters SET user_id=:user_id WHERE id=:voter_id AND user_id IS NULL RETURNING id"),
                    {"user_id": account_id, "voter_id": row.voter_id},
                )
                if linked.scalar_one_or_none() is None:
                    raise HTTPException(status_code=409, detail="Activation unavailable")
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Activation unavailable") from exc
        return {"status": "activated"}

    return router
