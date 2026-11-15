"""harden_outbox_and_audit_chain

Revision ID: c4c91f20a752
Revises: a91f8bbd8e24
Create Date: 2026-10-31 20:45:00.000000

"""

import hashlib
import json
from datetime import timezone

from alembic import op
import sqlalchemy as sa


revision = "c4c91f20a752"
down_revision = "a91f8bbd8e24"
branch_labels = None
depends_on = None


def _canonical_time(value):
    value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return value.isoformat(timespec="microseconds")


def _audit_digest(row, sequence_number, previous_hash):
    payload = {
        "id": str(row["id"]),
        "sequence_number": sequence_number,
        "event_type": row["event_type"],
        "actor_id": str(row["actor_id"]) if row["actor_id"] else None,
        "target_id": str(row["target_id"]) if row["target_id"] else None,
        "outcome": row["outcome"],
        "ip_address": row["ip_address"],
        "previous_hash": previous_hash,
        "created_at": _canonical_time(row["created_at"]),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def upgrade() -> None:
    op.alter_column(
        "outbox_events",
        "payload",
        existing_type=sa.String(length=4096),
        type_=sa.Text(),
        existing_nullable=False,
    )
    op.add_column("outbox_events", sa.Column("trace_context", sa.String(length=512), nullable=True))
    op.add_column(
        "outbox_events",
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.add_column("outbox_events", sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("outbox_events", sa.Column("last_error", sa.Text(), nullable=True))

    connection = op.get_bind()
    old_events = (
        connection.execute(sa.text("SELECT id, aggregate_id FROM outbox_events WHERE event_type = 'vote.accepted'"))
        .mappings()
        .all()
    )
    for event in old_events:
        connection.execute(
            sa.text("UPDATE outbox_events SET payload = :payload WHERE id = :id"),
            {
                "payload": json.dumps({"vote_id": str(event["aggregate_id"])}, sort_keys=True),
                "id": event["id"],
            },
        )

    connection.execute(
        sa.text(
            "UPDATE outbox_events SET status = 'PENDING', attempts = 0, "
            "processed_at = NULL, locked_until = NULL, last_error = NULL"
        )
    )
    op.create_unique_constraint(
        "uq_outbox_event_aggregate",
        "outbox_events",
        ["event_type", "aggregate_id"],
    )
    op.drop_index("idx_outbox_events_status_created", table_name="outbox_events")
    op.create_index(
        "idx_outbox_events_status_available",
        "outbox_events",
        ["status", "available_at", "created_at"],
        unique=False,
    )

    op.add_column("audit_logs", sa.Column("sequence_number", sa.BigInteger(), nullable=True))
    audit_rows = (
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
    sequence_number = 0
    for row in audit_rows:
        sequence_number += 1
        entry_hash = _audit_digest(row, sequence_number, previous_hash)
        connection.execute(
            sa.text(
                "UPDATE audit_logs SET sequence_number = :sequence_number, "
                "previous_hash = :previous_hash, entry_hash = :entry_hash WHERE id = :id"
            ),
            {
                "sequence_number": sequence_number,
                "previous_hash": previous_hash,
                "entry_hash": entry_hash,
                "id": row["id"],
            },
        )
        previous_hash = entry_hash

    op.alter_column("audit_logs", "sequence_number", nullable=False)
    op.create_unique_constraint(
        "uq_audit_logs_sequence_number",
        "audit_logs",
        ["sequence_number"],
    )
    op.create_table(
        "audit_chain_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("latest_hash", sa.String(length=128), nullable=True),
        sa.Column("next_sequence", sa.BigInteger(), server_default="1", nullable=False),
        sa.CheckConstraint("id = 1", name="ck_audit_chain_state_singleton"),
        sa.PrimaryKeyConstraint("id"),
    )
    connection.execute(
        sa.text(
            "INSERT INTO audit_chain_state (id, latest_hash, next_sequence) VALUES (1, :latest_hash, :next_sequence)"
        ),
        {"latest_hash": previous_hash, "next_sequence": sequence_number + 1},
    )


def downgrade() -> None:
    op.drop_table("audit_chain_state")
    op.drop_constraint("uq_audit_logs_sequence_number", "audit_logs", type_="unique")
    op.drop_column("audit_logs", "sequence_number")

    op.drop_index("idx_outbox_events_status_available", table_name="outbox_events")
    op.create_index(
        "idx_outbox_events_status_created",
        "outbox_events",
        ["status", "created_at"],
        unique=False,
    )
    op.drop_constraint("uq_outbox_event_aggregate", "outbox_events", type_="unique")
    op.drop_column("outbox_events", "last_error")
    op.drop_column("outbox_events", "locked_until")
    op.drop_column("outbox_events", "available_at")
    op.drop_column("outbox_events", "trace_context")
    op.alter_column(
        "outbox_events",
        "payload",
        existing_type=sa.Text(),
        type_=sa.String(length=4096),
        existing_nullable=False,
    )
