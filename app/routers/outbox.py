from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent

from app.api.deps import require_permission
from app.database import get_db
from app.models.user import User
from app.services.outbox_processor_service import OutboxProcessorService

router = APIRouter(prefix="/outbox", tags=["Outbox"])


@router.post("/{event_id}/requeue")
async def requeue_failed_event(
    event_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("outbox.requeue")),
):
    processor = OutboxProcessorService(session=db)
    generation = await processor.requeue_failed(event_id, actor=current_user)
    if generation is None:
        if await db.scalar(select(OutboxEvent.id).where(OutboxEvent.id == event_id)) is None:
            raise HTTPException(status_code=404, detail="Outbox event not found")
        raise HTTPException(status_code=409, detail="Outbox event is not failed")
    return {"event_id": str(event_id), "status": "RETRY", "delivery_generation": generation}
