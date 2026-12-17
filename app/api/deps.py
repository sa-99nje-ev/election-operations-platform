"""
FastAPI Security and Database Dependency Injection.
"""

from typing import Annotated
from uuid import UUID
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.user import User
from app.models.refresh_token import RefreshToken
from app.repositories.user_repository import UserRepository
from app.core.security import decode_access_token
from app.utils.authorization import PERMISSIONS, authorize_role
from app.utils.exceptions import AuthorizationError

# Connects /auth/login as the token URL for FastAPI Swagger UI docs
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")

DbSession = Annotated[AsyncSession, Depends(get_db)]
TokenDep = Annotated[str, Depends(oauth2_scheme)]


async def get_authenticated_user(db: DbSession, token: TokenDep) -> User:
    """
    Validate JWT access token and return current User entity from database.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    payload = decode_access_token(token)
    if not payload or payload.get("type") != "access":
        raise credentials_exception

    subject = payload.get("sub")
    if not subject:
        raise credentials_exception

    user_repo = UserRepository(db)
    try:
        user = await user_repo.get_by_id(UUID(subject))
    except (TypeError, ValueError):
        raise credentials_exception

    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account is inactive or disabled")

    version = payload.get("tv")
    if type(version) is not int or version != user.token_version:
        raise credentials_exception

    # New API-issued JWTs are bound to a refresh family. This indexed check
    # uses authoritative DB state rather than a Redis cache and rejects
    # revoked/expired sessions, including sessions terminated by replay.
    # Already-issued legacy JWTs without sid remain valid only under their
    # existing signature, expiry and user-version checks.
    if "sid" in payload:
        try:
            family = UUID(payload["sid"])
        except (TypeError, ValueError, AttributeError):
            raise credentials_exception
        active = await db.scalar(select(RefreshToken.id).where(
            RefreshToken.user_id == user.id,
            RefreshToken.family_id == family,
            RefreshToken.invalidated.is_(False),
            RefreshToken.expires_at > func.now(),
        ).limit(1))
        if active is None:
            raise credentials_exception
    return user


async def get_current_user(db: DbSession, token: TokenDep) -> User:
    user = await get_authenticated_user(db, token)
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="Password change required")
    return user


def require_permission(permission: str):
    if permission not in PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")

    async def role_checker(current_user: Annotated[User, Depends(get_current_user)]) -> User:
        try:
            authorize_role(current_user, permission)
        except AuthorizationError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=exc.message,
            ) from exc
        return current_user

    return role_checker


def require_roles(allowed_roles: list[str]):
    async def role_checker(current_user: Annotated[User, Depends(get_current_user)]) -> User:
        if current_user.role.upper() not in {role.upper() for role in allowed_roles}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Operation not permitted for user role",
            )
        return current_user

    return role_checker
