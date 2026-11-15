import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission
from app.database import get_db
from app.models.audit_checkpoint import AuditCheckpoint
from app.models.audit_log import AuditLog
from app.models.user import User
from app.repositories.audit_log_repository import AuditLogRepository
from app.services.audit_checkpoints import (
    AuditCheckpointService,
    MerkleCheckpointData,
    checkpoint_manifest,
    verify_checkpoint_signature,
    verify_inclusion_proof,
)
from app.utils.exceptions import AuditLogError

router = APIRouter(prefix="/audit", tags=["Audit"])


@router.get("/verify")
async def verify_audit_chain(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("audit.verify")),
):
    return await AuditLogRepository(db).verify_chain_async()


@router.get("/checkpoints/{sequence}/proof")
async def get_audit_inclusion_proof(
    sequence: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("audit.verify")),
):
    result = await db.execute(
        select(AuditCheckpoint)
        .where(
            AuditCheckpoint.first_sequence <= sequence,
            AuditCheckpoint.last_sequence >= sequence,
        )
        .order_by(AuditCheckpoint.created_at.desc())
        .limit(1)
    )
    stored = result.scalars().first()
    if stored is None:
        raise HTTPException(status_code=404, detail="Audit checkpoint not found")

    service = AuditCheckpointService(db)
    try:
        checkpoint_data, proof = await service.get_inclusion_proof(sequence, last_sequence=stored.last_sequence)
    except AuditLogError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from exc
    manifest = checkpoint_manifest(checkpoint_data)
    try:
        signature = base64.b64decode(stored.signature, validate=True)
        public_key = base64.b64decode(stored.signing_public_key, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=409, detail="Invalid checkpoint signature data") from exc
    entry_result = await db.execute(select(AuditLog.entry_hash).where(AuditLog.sequence_number == sequence))
    entry_hash = entry_result.scalar_one_or_none()
    if (
        checkpoint_data.root_hash != stored.root_hash
        or checkpoint_data.version != stored.version
        or checkpoint_data.leaf_count != stored.leaf_count
        or not verify_checkpoint_signature(manifest, signature, public_key)
        or entry_hash is None
        or not verify_inclusion_proof(
            sequence=sequence,
            entry_hash=entry_hash,
            proof=proof,
            checkpoint=checkpoint_data,
        )
    ):
        raise HTTPException(status_code=409, detail="Audit checkpoint verification failed")

    return {
        "version": checkpoint_data.version,
        "sequence": sequence,
        "entry_hash": entry_hash,
        "root_hash": checkpoint_data.root_hash,
        "leaf_count": checkpoint_data.leaf_count,
        "proof": [{"sibling_hash": step.sibling_hash, "sibling_side": step.sibling_side} for step in proof],
        "signature": stored.signature,
        "signing_public_key": stored.signing_public_key,
        "anchor_reference": stored.anchor_reference,
    }
