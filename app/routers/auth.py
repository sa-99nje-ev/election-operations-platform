"""
Authentication router using ServiceFactory and clean error handling.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.factories import ServiceFactory
from app.schemas.auth import TokenResponse, ActivationRequest
from app.services.account_activation import DualControlDemonstrationVerifier

router = APIRouter(
    tags=["Auth"],
    responses={
        401: {"description": "Not authenticated or invalid credentials"},
        422: {"description": "Validation Error"},
    },
)


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid username or password"},
        422: {"description": "Validation Error"},
    },
)
async def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    """Authenticate user and return JWT tokens cleanly."""
    auth_service = ServiceFactory.get_auth_service(db)
    token = await auth_service.login(username=form_data.username, password=form_data.password)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token

@router.post("/activate", status_code=201)
async def activate_demo_account(payload: ActivationRequest, db: AsyncSession = Depends(get_db)):
    """Consume a one-time credential for a local synthetic account, not real identity proofing."""
    return await DualControlDemonstrationVerifier(db).activate(
        payload.code.get_secret_value(), payload.username, payload.password.get_secret_value())
