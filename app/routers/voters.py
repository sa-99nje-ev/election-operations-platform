import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_current_user, require_permission
from app.database import get_db
from app.models.user import User
from app.models.voter import Voter
from app.schemas.domain import StrictModel, VoterCreate, VoterResponse
from app.utils.enums import VoterStatus
from app.services.factories import ServiceFactory
from app.services.identity_verification_service import attest_in_person
from app.services.account_activation import DualControlDemonstrationVerifier, TRUST_MODEL
from app.core.rate_limit import ip_limit
from app.utils.authorization import authorize_action

router = APIRouter()


class IdentityAttestationRequest(StrictModel):
    method: Literal["IN_PERSON"]
    reference: uuid.UUID
    attested: Literal[True]


class VoterStatusUpdate(StrictModel):
    status: VoterStatus


@router.post("/", response_model=VoterResponse, status_code=status.HTTP_201_CREATED)
async def register_voter(
    payload: VoterCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.register")),
):
    service = ServiceFactory.get_voter_service(db)
    return await service.register_voter(payload, actor=current_user)


@router.patch("/{voter_id}/status", response_model=VoterResponse)
async def update_voter_status(
    voter_id: uuid.UUID,
    payload: VoterStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.status")),
):
    service = ServiceFactory.get_voter_service(db)
    return await service.update_voter_status(voter_id, payload.status.value, actor=current_user)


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
    authorize_action(current_user, "voter.read", voter.constituency_id)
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
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Verification reference already used") from exc
    voter = await db.get(Voter, voter_id)
    activation = "approval_required" if voter.status == "pending_activation" and voter.user_id is None else "unavailable"
    return {"verification_id": str(result.id), "activation": activation, "trust_model": TRUST_MODEL}

class ActivationApprovalRequest(StrictModel):
    verification_id: uuid.UUID


@router.post("/{voter_id}/activation-approvals", status_code=201, dependencies=[Depends(ip_limit("approval",10))])
async def approve_voter_activation(
    voter_id: uuid.UUID,
    payload: ActivationApprovalRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("voter.activation.approve")),
):
    """Synthetic demonstration only: distinct human attestation and approval, not real-world identity proof."""
    return await DualControlDemonstrationVerifier(db).approve_activation(voter_id, payload.verification_id, current_user)
