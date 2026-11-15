"""add_audit_hash_chain

Revision ID: a91f8bbd8e24
Revises: 6c0d7b2a9f1d
Create Date: 2026-10-31 20:10:00.000000

"""

from alembic import op
import sqlalchemy as sa
import hashlib
import json
from datetime import timezone


revision = "a91f8bbd8e24"
down_revision = "6c0d7b2a9f1d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_logs", sa.Column("previous_hash", sa.String(length=128), nullable=True))
    op.add_column("audit_logs", sa.Column("entry_hash", sa.String(length=128), nullable=True))

    op.create_index(op.f("ix_audit_logs_previous_hash"), "audit_logs", ["previous_hash"], unique=False)

    connection = op.get_bind()
    rows = (
        connection.execute(
            sa.text(
                "SELECT id, event_type, actor_id, target_id, outcome, ip_address, created_at "
                "FROM audit_logs ORDER BY created_at, id"
            )
        )
        .mappings()
        .all()
    )
    previous_hash = None
    for row in rows:
        created_at = row["created_at"]
        created_at = (
            created_at.replace(tzinfo=timezone.utc)
            if created_at.tzinfo is None
            else created_at.astimezone(timezone.utc)
        )
        payload = {
            "event_type": row["event_type"],
            "actor_id": str(row["actor_id"]) if row["actor_id"] else None,
            "target_id": str(row["target_id"]) if row["target_id"] else None,
            "outcome": row["outcome"],
            "ip_address": row["ip_address"],
            "previous_hash": previous_hash,
            "created_at": created_at.isoformat(timespec="microseconds"),
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        entry_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        connection.execute(
            sa.text("UPDATE audit_logs SET previous_hash = :previous_hash, entry_hash = :entry_hash WHERE id = :id"),
            {
                "previous_hash": previous_hash,
                "entry_hash": entry_hash,
                "id": row["id"],
            },
        )
        previous_hash = entry_hash

    op.create_index(op.f("ix_audit_logs_entry_hash"), "audit_logs", ["entry_hash"], unique=True)
    op.alter_column("audit_logs", "entry_hash", nullable=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_logs_entry_hash"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_previous_hash"), table_name="audit_logs")
    op.drop_column("audit_logs", "entry_hash")
    op.drop_column("audit_logs", "previous_hash")
