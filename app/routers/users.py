"""Restricted synthetic-platform account administration; no ballot or identity binding writes."""
import asyncio
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_authenticated_user, require_permission
from app.core.security import get_password_hash, verify_login_password
from app.database import get_db
from app.models.candidate import Candidate
from app.models.constituency import Constituency
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.outbox_event_repository import database_now

router = APIRouter(prefix="/users", tags=["Users"])
StaffRole = Literal["Election_Officer", "Polling_Officer", "Candidate"]
STAFF = {"Election_Officer", "Polling_Officer", "Candidate"}
admin = require_permission("user.manage")


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


def validate_secret(secret: SecretStr) -> SecretStr:
    raw = secret.get_secret_value()
    if not 16 <= len(raw) <= 128 or not raw.strip() or "\x00" in raw:
        raise ValueError("Password must contain 16–128 nonblank characters")
    return secret


class CreateUser(StrictInput):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,49}$")
    role: StaffRole
    constituency_id: UUID | None = None
    password: SecretStr
    _validate = field_validator("password")(validate_secret)


class PatchUser(StrictInput):
    is_active: bool | None = Field(default=None, strict=True)
    constituency_id: UUID | None = None

    @model_validator(mode="after")
    def valid_patch(self):
        if not self.model_fields_set or ("is_active" in self.model_fields_set and self.is_active is None):
            raise ValueError("At least one valid change required")
        return self


class ResetPassword(StrictInput):
    password: SecretStr
    _validate = field_validator("password")(validate_secret)


class ChangePassword(StrictInput):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    new_password: SecretStr
    _validate = field_validator("new_password")(validate_secret)


class UserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    username: str
    role: str
    is_active: bool | None
    constituency_id: UUID | None
    must_change_password: bool
    created_at: datetime


class UserPage(BaseModel):
    items: list[UserView]
    next_after_id: UUID | None


async def validate_scope(db, role, scope):
    # Election officers are currently global under the existing authorization policy.
    if (role == "Election_Officer") != (scope is None):
        raise HTTPException(422, "Invalid constituency scope")
    if scope is not None and await db.scalar(select(Constituency.id).where(Constituency.id == scope)) is None:
        raise HTTPException(422, "Unknown constituency")


async def lock_user(db, user_id):
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SET LOCAL lock_timeout = '5s'"))
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))
    if user is None:
        raise HTTPException(404, "User not found")
    if user.role not in STAFF:
        raise HTTPException(403, "Account managed by a different workflow")
    return user


async def audit(db, event_type, actor_id, target_id):
    # Existing singleton checkpoint must exist; do not silently repair a broken chain.
    await db.flush()
    if await db.scalar(text("SELECT id FROM audit_chain_state WHERE id=1")) != 1:
        raise RuntimeError("Audit chain state missing")
    await db.run_sync(lambda session: AuditLogRepository(session).create_audit_log(event_type, actor_id, target_id, "success"))


async def invalidate(db, user):
    if user.token_version >= 2147483647:
        raise HTTPException(409, "Token version exhausted")
    user.token_version += 1
    now = await database_now(db)
    # Existing refresh rows are not redeemable yet; invalidate them nevertheless.
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.invalidated.is_(False)).values(
        invalidated=True, revoked_at=now, revoked_reason="account_changed").execution_options(synchronize_session=False))
    return now


@router.get("", response_model=UserPage)
async def list_users(db: AsyncSession = Depends(get_db), actor: User = Depends(admin),
                     limit: int = Query(50, ge=1, le=100), after_id: UUID | None = None):
    stmt = select(User).order_by(User.id).limit(limit + 1)
    if after_id is not None:
        stmt = stmt.where(User.id > after_id)
    rows = list((await db.scalars(stmt)).all())
    return UserPage(items=[UserView.model_validate(row) for row in rows[:limit]],
                    next_after_id=rows[limit-1].id if len(rows) > limit else None)


@router.post("", status_code=201, response_model=UserView)
async def create_user(payload: CreateUser, db: AsyncSession = Depends(get_db), actor: User = Depends(admin)):
    await validate_scope(db, payload.role, payload.constituency_id)
    digest = await asyncio.to_thread(get_password_hash, payload.password.get_secret_value())
    user = User(username=payload.username.lower(), role=payload.role, constituency_id=payload.constituency_id,
                is_active=True, hashed_password=digest, password_hash=digest, must_change_password=True,
                password_changed_at=await database_now(db))
    db.add(user)
    await db.flush()
    await audit(db, "USER_CREATED", actor.id, user.id)
    result = UserView.model_validate(user)
    await db.commit()
    return result


@router.patch("/{user_id}", response_model=UserView)
async def patch_user(user_id: UUID, payload: PatchUser, db: AsyncSession = Depends(get_db), actor: User = Depends(admin)):
    user = await lock_user(db, user_id)
    changed = False
    if "constituency_id" in payload.model_fields_set:
        await validate_scope(db, user.role, payload.constituency_id)
        if user.constituency_id != payload.constituency_id:
            if user.role == "Candidate" and await db.scalar(select(Candidate.id).where(Candidate.user_id == user.id).limit(1)) is not None:
                raise HTTPException(409, "Linked candidate scope cannot be changed")
            user.constituency_id = payload.constituency_id
            changed = True
    if "is_active" in payload.model_fields_set and user.is_active != payload.is_active:
        user.is_active = payload.is_active
        changed = True
    if changed:
        await invalidate(db, user)
        await audit(db, "USER_UPDATED", actor.id, user.id)
    result = UserView.model_validate(user)
    await db.commit()
    return result


@router.post("/{user_id}/password-reset", response_model=UserView)
async def reset_password(user_id: UUID, payload: ResetPassword, db: AsyncSession = Depends(get_db), actor: User = Depends(admin)):
    digest = await asyncio.to_thread(get_password_hash, payload.password.get_secret_value())
    user = await lock_user(db, user_id)
    user.hashed_password = user.password_hash = digest
    user.must_change_password = True
    user.password_changed_at = await invalidate(db, user)
    user.failed_login_count = 0
    user.locked_until = None
    await audit(db, "USER_PASSWORD_RESET", actor.id, user.id)
    result = UserView.model_validate(user)
    await db.commit()
    return result


@router.post("/me/password", status_code=204)
async def change_password(payload: ChangePassword, db: AsyncSession = Depends(get_db),
                          actor: User = Depends(get_authenticated_user)):
    # This is the only protected endpoint accepting a temporary-password session.
    version = actor.token_version
    user = await lock_user(db, actor.id)
    if not user.is_active or user.token_version != version:
        raise HTTPException(401, "Authentication required")
    current = payload.current_password.get_secret_value()
    new = payload.new_password.get_secret_value()
    if current == new or not await asyncio.to_thread(verify_login_password, current, user.hashed_password or user.password_hash):
        raise HTTPException(422, "Invalid password change")
    digest = await asyncio.to_thread(get_password_hash, new)
    user.hashed_password = user.password_hash = digest
    user.must_change_password = False
    user.password_changed_at = await invalidate(db, user)
    user.failed_login_count = 0
    user.locked_until = None
    await audit(db, "USER_PASSWORD_CHANGED", user.id, user.id)
    await db.commit()
