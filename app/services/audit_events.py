"""Transactional metadata-only audit helper. Never include request bodies or ballot data."""
from app.repositories.audit_log_repository import AuditLogRepository

async def append_event(db,event,actor,target,outcome='success'):
    await db.flush()
    return await db.run_sync(lambda sync: AuditLogRepository(sync).create_audit_log(event,actor,target,outcome))
