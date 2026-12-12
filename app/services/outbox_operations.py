"""Administrative outbox operations; no Redis or authoritative vote writes."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent
from app.models.user import User
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.outbox_event_repository import database_now
from app.utils.authorization import authorize_action
from app.services.outbox_processor_service import OutboxProcessorService, GenerationExhausted, MAX_GENERATION

OutboxStatus = Literal['PENDING', 'PROCESSING', 'RETRY', 'PROCESSED', 'FAILED']
STATUSES = ('PENDING', 'PROCESSING', 'RETRY', 'PROCESSED', 'FAILED')


class CursorNotFound(Exception):
    pass


async def list_events(session: AsyncSession, actor: User, status: OutboxStatus | None,
                      limit: int, before_id: UUID | None) -> dict:
    authorize_action(actor, 'outbox.read')
    if not 1 <= limit <= 500 or (status is not None and status not in STATUSES):
        raise ValueError('Invalid outbox listing options')
    # Deliberate allowlist. Never select raw payload, trace context, aggregate ID or raw error text.
    e = OutboxEvent
    stmt = select(e.id, e.status, e.attempts, e.delivery_generation, e.created_at,
                  e.available_at, e.locked_until, e.processed_at, e.last_dispatch_outcome)
    if status is not None:
        stmt = stmt.where(e.status == status)
    if before_id is not None:
        anchor = (await session.execute(select(e.created_at, e.id).where(e.id == before_id))).one_or_none()
        if anchor is None:
            raise CursorNotFound()
        stmt = stmt.where(or_(e.created_at < anchor.created_at,
                              and_(e.created_at == anchor.created_at, e.id < anchor.id)))
    rows = (await session.execute(stmt.order_by(e.created_at.desc(), e.id.desc()).limit(limit + 1))).mappings().all()
    items = []
    # Only known machine outcomes are safe to return, even for legacy rows.
    known = {'CLAIMED', 'ENQUEUED', 'ACKNOWLEDGED', 'EXHAUSTED', 'DUPLICATE_SUPPRESSED', 'ENQUEUE_ERROR'}
    for row in rows[:limit]:
        item = dict(row)
        if item['last_dispatch_outcome'] not in known:
            item['last_dispatch_outcome'] = None
        items.append(item)
    return {'items': items, 'next_before_id': items[-1]['id'] if len(rows) > limit else None}


async def summary(session: AsyncSession, actor: User) -> dict:
    authorize_action(actor, 'outbox.read')
    e = OutboxEvent
    # One grouped snapshot for both counts and the oldest pending event.
    rows = (await session.execute(select(e.status, func.count(), func.min(e.created_at)).group_by(e.status))).all()
    counts = dict.fromkeys(STATUSES, 0)
    oldest: datetime | None = None
    for status, count, created_at in rows:
        counts[status] = count
        if status == 'PENDING':
            oldest = created_at
    now = await database_now(session)
    if oldest is not None and oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=now.tzinfo)
    return {'counts': counts, 'total': sum(counts.values()),
            'oldest_pending_age_seconds': max(0.0, (now - oldest).total_seconds()) if oldest else None}


async def _audit(session: AsyncSession, actor: User, ids: list[UUID], *, bulk: bool) -> UUID | None:
    # Existing audit schema has no metadata column. A batch marker encodes count,
    # followed by one canonical OUTBOX_REQUEUED entry per event, all in one transaction.
    def write(sync):
        repo = AuditLogRepository(sync)
        marker = repo.create_audit_log(f'OUTBOX_REQUEUE_BATCH_{len(ids)}', actor.id, None, 'success') if bulk else None
        for event_id in ids:
            repo.create_audit_log('OUTBOX_REQUEUED', actor.id, event_id, 'success')
        return marker.id if marker else None
    return await session.run_sync(write)


async def requeue_one(session: AsyncSession, actor: User, event_id: UUID) -> int | None:
    authorize_action(actor, 'outbox.requeue')
    try:
        generation = await OutboxProcessorService(session).requeue_failed(event_id, actor, commit=False)
        if generation is None:
            return None
        await _audit(session, actor, [event_id], bulk=False)
        await session.commit()
        return generation
    except BaseException:
        await session.rollback()
        raise


async def requeue_bulk(session: AsyncSession, actor: User, maximum: int) -> dict:
    authorize_action(actor, 'outbox.requeue')
    if type(maximum) is not int or not 1 <= maximum <= 500:
        raise ValueError('Invalid bulk limit')
    if session.get_bind().dialect.name != 'postgresql':
        raise RuntimeError('Bulk recovery requires PostgreSQL row locking')
    e = OutboxEvent
    try:
        # One bounded UPDATE, with a locking CTE and repeat status guard.
        # Concurrent operators skip locked rows rather than resetting the same generation twice.
        selected = (select(e.id).where(e.status == 'FAILED', e.delivery_generation < MAX_GENERATION)
                    .order_by(e.created_at, e.id).limit(maximum).with_for_update(skip_locked=True).cte('selected'))
        stmt = (update(e).where(e.id.in_(select(selected.c.id)), e.status == 'FAILED')
                .values(status='RETRY', attempts=0, delivery_generation=e.delivery_generation + 1,
                        available_at=func.clock_timestamp(), locked_until=None, last_error=None,
                        last_dispatch_outcome=None)
                .returning(e.id, e.delivery_generation).execution_options(synchronize_session=False))
        rows = (await session.execute(stmt)).all()
        ids = sorted((row.id for row in rows), key=str)
        batch_id = await _audit(session, actor, ids, bulk=True)
        await session.commit()
        return {'count': len(rows), 'batch_audit_id': batch_id,
                'events': [{'event_id': row.id, 'delivery_generation': row.delivery_generation}
                           for row in sorted(rows, key=lambda row: str(row.id))]}
    except BaseException:
        await session.rollback()
        raise
