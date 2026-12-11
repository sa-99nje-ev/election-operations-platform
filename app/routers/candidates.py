import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission
from app.database import get_db
from app.models.candidate import Candidate
from app.models.user import User
from app.schemas.domain import CandidateAdmin, CandidateCreate, CandidatePublic, CandidateResponse
from app.services.factories import ServiceFactory
from app.utils.exceptions import AuthorizationError, ElectionException
from app.utils.authorization import PERMISSIONS

router = APIRouter()


@router.post("/", response_model=CandidateResponse, status_code=status.HTTP_201_CREATED)
async def register_candidate(
    payload: CandidateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("candidate.register")),
):
    service = ServiceFactory.get_candidate_service(db)
    try:
        return await service.register_candidate(payload, actor=current_user)
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from exc
    except ElectionException as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc


@router.get("/{candidate_id}", response_model=CandidateAdmin | CandidatePublic)
async def get_candidate(
    candidate_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("candidate.read")),
):
    candidate = await db.get(Candidate, candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if current_user.role.upper() in PERMISSIONS["candidate.register"]:
        return CandidateAdmin.model_validate(candidate)
    return CandidatePublic.model_validate(candidate)
