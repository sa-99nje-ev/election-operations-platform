from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from app.database import get_db
from app.api.deps import require_permission
from app.models.constituency import Constituency
from app.models.user import User
from app.services.audit_events import append_event
from app.schemas.domain import ConstituencyCreate, ConstituencyResponse

router = APIRouter()


@router.post("/", response_model=ConstituencyResponse, status_code=status.HTTP_201_CREATED)
async def create_constituency(
    payload: ConstituencyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("constituency.manage")),
):
    constituency = Constituency(**payload.model_dump())
    db.add(constituency)
    await db.flush()
    await append_event(db,"CONSTITUENCY_CREATED",current_user.id,constituency.id)
    await db.commit()
    await db.refresh(constituency)
    return constituency


@router.get("/{constituency_id}", response_model=ConstituencyResponse)
async def get_constituency(
    constituency_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("constituency.read")),
):
    constituency = await db.get(Constituency, constituency_id)
    if not constituency:
        raise HTTPException(status_code=404, detail="Constituency not found")
    return constituency
