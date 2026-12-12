"""
Authentication router using ServiceFactory and clean error handling.
"""
from fastapi import Request

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.factories import ServiceFactory
from app.schemas.auth import TokenResponse, ActivationRequest, RefreshTokenRequest
from app.api.deps import get_authenticated_user
from app.models.user import User
from app.core.rate_limit import limiter
from app.utils.exceptions import RefreshTokenInvalidError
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
@limiter.limit("10/minute")
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    """Authenticate user and return JWT tokens cleanly."""
    if not 1 <= len(form_data.username) <= 50 or not 1 <= len(form_data.password) <= 128:
        raise HTTPException(401, "Invalid credentials")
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
@limiter.limit("5/minute")
async def activate_demo_account(request: Request, payload: ActivationRequest, db: AsyncSession = Depends(get_db)):
    """Consume a one-time credential for a local synthetic account, not real identity proofing."""
    return await DualControlDemonstrationVerifier(db).activate(
        payload.code.get_secret_value(), payload.username, payload.password.get_secret_value())

@router.post('/refresh', response_model=TokenResponse)
@limiter.limit('30/minute')
async def rotate_refresh(request: Request, payload: RefreshTokenRequest, db: AsyncSession=Depends(get_db)):
    pair=await ServiceFactory.get_auth_service(db).refresh(payload.refresh_token.get_secret_value())
    if pair is None:
        raise RefreshTokenInvalidError('Invalid refresh token')
    return pair


@router.post('/logout', status_code=204)
@limiter.limit('30/minute')
async def logout(request: Request, payload: RefreshTokenRequest, db: AsyncSession=Depends(get_db)):
    await ServiceFactory.get_auth_service(db).logout(payload.refresh_token.get_secret_value())


@router.post('/logout-all', status_code=204)
async def logout_all(db: AsyncSession=Depends(get_db), actor: User=Depends(get_authenticated_user)):
    if not await ServiceFactory.get_auth_service(db).logout_all(actor):
        raise HTTPException(401,'Authentication required')
