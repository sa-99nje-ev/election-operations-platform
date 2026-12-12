"""FastAPI voting router with authoritative database acceptance and idempotent replay handling."""
from fastapi import Request

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, UUID4
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_ballot_db
from app.api.deps import get_current_user
from app.core.rate_limit import limiter, voter_key, prepare_ballot_limit
from app.models.user import User
from app.models.voter import Voter
from app.services.factories import ServiceFactory
from app.schemas.domain import StrictModel
from app.utils.exceptions import VoterNotEligibleError

VOTE_RESPONSES = {
    200: {"description": "Vote accepted and durably committed"},
    400: {"description": "Malformed request payload"},
    401: {"description": "Not authenticated"},
    403: {"description": "Voter is not eligible or not permitted"},
    404: {"description": "Election, candidate or booth not found"},
    503: {"description": "Database busy; retry with the original idempotency key"},
    409: {"description": "Vote already accepted or idempotency key reused with different payload"},
    422: {"description": "Validation Error (Invalid UUID format)"},
}

router = APIRouter(prefix="/vote", tags=["Voting"], responses=VOTE_RESPONSES)


class VoteRequest(StrictModel):
    # Historical opaque retry keys must not be silently normalized.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    voter_id: UUID4 = Field(..., json_schema_extra={"example": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"})
    candidate_id: UUID4 = Field(..., json_schema_extra={"example": "b1fefd00-0d1c-4fa9-cc7e-7cc0ce491b22"})
    booth_id: UUID4 = Field(..., json_schema_extra={"example": "c20f0e11-1e2d-40ba-dd8f-8dd1df502c33"})
    election_id: UUID4 = Field(
        ..., json_schema_extra={"example": "6d02c0cb-f5a7-4a6e-9a01-3e1e3f781a47"}
    )
    idempotency_key: str = Field(..., min_length=1, max_length=128)


class VoteResponse(BaseModel):
    status: str
    request_id: str
    transaction_id: str
    idempotency_key: str
    election_id: str
    replayed: bool = False


@router.post("/cast", response_model=VoteResponse, status_code=status.HTTP_200_OK, dependencies=[Depends(prepare_ballot_limit)])
@limiter.limit("10/minute",key_func=voter_key)
async def cast_vote(
    request: Request,
    payload: VoteRequest,
    db: AsyncSession = Depends(get_ballot_db),
    current_user: User = Depends(get_current_user),
):
    voter = await db.get(Voter, payload.voter_id)
    if current_user.role.upper() != "VOTER":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Operation not permitted")
    if voter is None or voter.user_id != current_user.id:
        raise VoterNotEligibleError("Voter not eligible")
    service = ServiceFactory.get_voting_service(db)
    result = await service.submit_vote(
        voter_id=payload.voter_id,
        candidate_id=payload.candidate_id,
        booth_id=payload.booth_id,
        election_id=payload.election_id,
        idempotency_key=payload.idempotency_key,
        actor_user_id=current_user.id,
    )

    return VoteResponse(**result)
