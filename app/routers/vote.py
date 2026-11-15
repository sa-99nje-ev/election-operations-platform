"""FastAPI voting router with authoritative database acceptance and idempotent replay handling."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, UUID4
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_ballot_db
from app.api.deps import get_current_user
from app.models.user import User
from app.models.voter import Voter
from app.services.factories import ServiceFactory
from app.utils.exceptions import DuplicateVoteError

VOTE_RESPONSES = {
    200: {"description": "Vote accepted and durably committed"},
    400: {"description": "Malformed request payload"},
    401: {"description": "Not authenticated"},
    409: {"description": "Vote already accepted or idempotency key reused with different payload"},
    422: {"description": "Validation Error (Invalid UUID format)"},
}

router = APIRouter(prefix="/vote", tags=["Voting"], responses=VOTE_RESPONSES)


class VoteRequest(BaseModel):
    voter_id: UUID4 = Field(..., json_schema_extra={"example": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"})
    candidate_id: UUID4 = Field(..., json_schema_extra={"example": "b1fefd00-0d1c-4fa9-cc7e-7cc0ce491b22"})
    booth_id: UUID4 = Field(..., json_schema_extra={"example": "c20f0e11-1e2d-40ba-dd8f-8dd1df502c33"})
    election_id: UUID4 = Field(
        default_factory=uuid.uuid4, json_schema_extra={"example": "6d02c0cb-f5a7-4a6e-9a01-3e1e3f781a47"}
    )
    idempotency_key: str = Field(..., min_length=1, max_length=128)


class VoteResponse(BaseModel):
    status: str
    request_id: str
    transaction_id: str
    idempotency_key: str
    election_id: str
    replayed: bool = False


@router.post("/cast", response_model=VoteResponse, status_code=status.HTTP_200_OK)
async def cast_vote(
    payload: VoteRequest,
    db: AsyncSession = Depends(get_ballot_db),
    current_user: User = Depends(get_current_user),
):
    voter = await db.get(Voter, payload.voter_id)
    if current_user.role.upper() != "VOTER" or voter is None or voter.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Operation not permitted")
    service = ServiceFactory.get_voting_service(db)
    try:
        result = await service.submit_vote(
            voter_id=payload.voter_id,
            candidate_id=payload.candidate_id,
            booth_id=payload.booth_id,
            election_id=payload.election_id,
            idempotency_key=payload.idempotency_key,
        )
    except DuplicateVoteError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return VoteResponse(**result)
