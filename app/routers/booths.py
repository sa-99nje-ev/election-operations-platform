from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission
from app.database import get_db
from app.models.polling_booth import PollingBooth
from app.models.user import User
from app.schemas.domain import BoothCreate, BoothResponse, StrictModel
from app.utils.enums import BoothStatus
from app.services.factories import ServiceFactory
from app.utils.authorization import authorize_action

router = APIRouter()


class BoothStatusUpdate(StrictModel):
    status: BoothStatus


@router.post("/", response_model=BoothResponse, status_code=status.HTTP_201_CREATED)
async def create_booth(
    payload: BoothCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("booth.manage")),
):
    service = ServiceFactory.get_polling_booth_service(db)
    return await service.create_booth_for_constituency(
        booth_code=payload.booth_code,
        location=payload.location,
        capacity=payload.capacity,
        constituency_id=payload.constituency_id,
        actor=current_user,
    )


@router.get("/{booth_id}", response_model=BoothResponse)
async def get_booth(
    booth_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("booth.read")),
):
    booth = await db.get(PollingBooth, booth_id)
    if not booth:
        raise HTTPException(status_code=404, detail="Polling booth not found")
    authorize_action(current_user, "booth.read", booth.constituency_id)
    return booth


@router.post("/{booth_id}/status", response_model=BoothResponse)
async def update_booth_status(
    booth_id: UUID,
    payload: BoothStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("booth.manage")),
):
    service = ServiceFactory.get_polling_booth_service(db)
    booth = await service.set_status_for_voting(booth_id, payload.status.value, actor=current_user)
    return booth
