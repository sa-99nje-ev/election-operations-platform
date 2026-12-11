from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.api.deps import require_permission
from app.models.user import User
from app.services.factories import ServiceFactory
from app.schemas.domain import StrictModel
from app.utils.enums import ElectionStatus

router = APIRouter(prefix="/elections", tags=["Elections"])


class ElectionCreateRequest(StrictModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    status: ElectionStatus = ElectionStatus.DRAFT


class ElectionStatusUpdateRequest(StrictModel):
    status: ElectionStatus


@router.post("", response_model=dict, status_code=status.HTTP_201_CREATED)
async def create_election(
    payload: ElectionCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("election.manage")),
):
    service = ServiceFactory.get_election_service(db)
    election = await service.create_election(
        name=payload.name,
        description=payload.description,
        status=payload.status.value,
        actor=current_user,
    )
    return {"id": str(election.id), "name": election.name, "status": election.status}


@router.get("/{election_id}", response_model=dict)
async def get_election(
    election_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("election.read")),
):
    service = ServiceFactory.get_election_service(db)
    election = await service.get_election(election_id)
    if not election:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Election not found")
    return {"id": str(election.id), "name": election.name, "status": election.status}


@router.post("/{election_id}/status", response_model=dict)
async def update_election_status(
    election_id: UUID,
    payload: ElectionStatusUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("election.manage")),
):
    service = ServiceFactory.get_election_service(db)
    election = await service.transition_status(election_id, payload.status.value, actor=current_user)
    return {"id": str(election.id), "name": election.name, "status": election.status}
