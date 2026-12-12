from fastapi import Query
from sqlalchemy import select
from app.models.election import Election
from app.models.candidate import Candidate
from app.models.election_candidate import ElectionCandidate as EC
from app.services import election_operations as ops
from app.services.listing import page, scope_for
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

class CandidacyRequest(StrictModel):
    candidate_id: UUID


@router.post('/{election_id}/candidates',status_code=201)
async def register_for_election(election_id: UUID,payload: CandidacyRequest,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('candidate.register'))):
    return await ops.register(db,election_id,payload.candidate_id,actor)


@router.delete('/{election_id}/candidates/{candidate_id}')
async def withdraw_from_election(election_id: UUID,candidate_id: UUID,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('candidate.register'))):
    return await ops.withdraw(db,election_id,candidate_id,actor)


@router.get('/{election_id}/candidates')
async def election_candidates(election_id: UUID,constituency_id: UUID|None=None,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('candidate.read'))):
    if await db.get(Election,election_id) is None:
        raise HTTPException(404,'Election not found')
    scope=scope_for(actor,constituency_id)
    stmt=select(EC,Candidate.full_name,Candidate.party).join(Candidate,Candidate.id==EC.candidate_id).where(EC.election_id==election_id)
    if scope is not None:
        stmt=stmt.where(EC.constituency_id==scope)
    if actor.role.upper() not in {'ADMIN','ELECTION_OFFICER'}:
        stmt=stmt.where(EC.status=='REGISTERED')
    rows=(await db.execute(stmt.order_by(EC.candidate_id))).all()
    return [{'candidate_id':str(row[0].candidate_id),'constituency_id':str(row[0].constituency_id),'status':row[0].status,'candidate_name':row[1],'party':row[2]} for row in rows]


@router.get('/{election_id}/results')
async def election_results(election_id: UUID,constituency_id: UUID|None=None,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('election.read'))):
    return await ops.read_results(db,election_id,actor,constituency_id)


@router.get('/{election_id}/results/final')
async def final_results(election_id: UUID,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('election.read'))):
    return await ops.snapshot(db,election_id)


@router.get('')
async def list_elections(status: ElectionStatus|None=None,limit: int=Query(50,ge=1,le=100),cursor: str|None=None,db: AsyncSession=Depends(get_db),actor: User=Depends(require_permission('election.read'))):
    return await page(db,Election,actor,limit,cursor,status=status.value if status else None,serialize=lambda r:{'id':str(r.id),'name':r.name,'status':r.status,'created_at':r.created_at})
