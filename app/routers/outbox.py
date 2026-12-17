from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission
from app.database import get_db
from app.models.outbox_event import OutboxEvent
from app.models.user import User
from app.schemas.domain import StrictModel
from app.services import outbox_operations as ops
from app.services.audit_events import append_event

router = APIRouter(prefix='/outbox', tags=['Outbox'])


class BulkRequeueRequest(StrictModel):
    max: int = Field(ge=1, le=500, strict=True)


@router.get('')
async def list_outbox_events(
    status: ops.OutboxStatus | None = None,
    limit: int = Query(50, ge=1, le=500),
    before_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission('outbox.read')),
):
    try:
        return await ops.list_events(db, current_user, status, limit, before_id)
    except ops.CursorNotFound:
        raise HTTPException(status_code=404, detail='Outbox cursor not found') from None


@router.get('/summary')
async def outbox_summary(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission('outbox.read')),
):
    return await ops.summary(db, current_user)


@router.post('/requeue-failed')
async def bulk_requeue_failed_events(
    payload: BulkRequeueRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission('outbox.requeue')),
):
    return await ops.requeue_bulk(db, current_user, payload.max)


@router.post('/{event_id}/requeue')
async def requeue_failed_event(
    event_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission('outbox.requeue')),
):
    actor_id=current_user.id
    try:
        generation = await ops.requeue_one(db, current_user, event_id)
    except ops.GenerationExhausted:
        await append_event(db,'OUTBOX_REQUEUE_REJECTED',actor_id,event_id,'failure')
        await db.commit()
        raise HTTPException(status_code=409, detail='Delivery generation exhausted; operator review required') from None
    if generation is None:
        exists=await db.scalar(select(OutboxEvent.id).where(OutboxEvent.id == event_id)) is not None
        await append_event(db,'OUTBOX_REQUEUE_REJECTED',actor_id,event_id,'failure')
        await db.commit()
        if not exists:
            raise HTTPException(status_code=404, detail='Outbox event not found')
        raise HTTPException(status_code=409, detail='Outbox event is not failed')
    return {'event_id': str(event_id), 'status': 'RETRY', 'delivery_generation': generation}
