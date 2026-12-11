import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_current_user, require_permission
from app.database import get_db
from app.models.user import User
from app.models.voter import Voter
from app.schemas.domain import VoterCreate, VoterResponse
from app.services.factories import ServiceFactory
from app.services.identity_verification_service import attest_in_person
from app.utils.authorization import authorize_action
from app.utils.exceptions import AuthorizationError, ElectionException

router = APIRouter()


class IdentityAttestationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["IN_PERSON"]
    reference: uuid.UUID
    attested: Literal[True]


class VoterStatusUpdate(BaseModel):
    status: str


@router.post("/", response_model=VoterResponse, status_code=status.HTTP_201_CREATED)
async def register_voter(
    payload: VoterCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.register")),
):
    service = ServiceFactory.get_voter_service(db)
    try:
        return await service.register_voter(payload, actor=current_user)
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except ElectionException as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc


@router.patch("/{voter_id}/status", response_model=VoterResponse)
async def update_voter_status(
    voter_id: uuid.UUID,
    payload: VoterStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.status")),
):
    service = ServiceFactory.get_voter_service(db)
    try:
        return await service.update_voter_status(voter_id, payload.status, actor=current_user)
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except ElectionException as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc


@router.get("/{voter_id}", response_model=VoterResponse)
async def get_voter(
    voter_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    voter = await db.get(Voter, voter_id)
    if not voter:
        raise HTTPException(status_code=404, detail="Voter not found")
    if current_user.role.upper() == "VOTER" and voter.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Operation not permitted")
    try:
        authorize_action(current_user, "voter.read", voter.constituency_id)
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    response = VoterResponse.model_validate(voter)
    if current_user.role.upper() == "VOTER":
        identifier = response.national_id
        masked = "X" * len(identifier) if len(identifier) <= 4 else "X" * (len(identifier) - 4) + identifier[-4:]
        response = response.model_copy(update={"national_id": masked})
    return response


@router.post("/{voter_id}/identity-verifications", status_code=status.HTTP_201_CREATED)
async def attest_voter_identity(
    voter_id: uuid.UUID,
    payload: IdentityAttestationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.identity.verify")),
):
    """Record an in-person check; this does not activate or link an account."""
    try:
        result = await attest_in_person(db, voter_id, payload.reference, current_user)
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Verification reference already used") from exc
    except ElectionException as exc:
        raise HTTPException(status_code=404, detail=exc.message) from exc
    return {"verification_id": str(result.id), "activation": "unavailable"}
