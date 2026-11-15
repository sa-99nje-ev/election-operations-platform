"""add_outbox_event

Revision ID: 6c0d7b2a9f1d
Revises: 8ea52d90d6b4
Create Date: 2026-10-31 20:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "6c0d7b2a9f1d"
down_revision = "8ea52d90d6b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("aggregate_type", sa.String(length=64), nullable=False, server_default="voting_record"),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.String(length=4096), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_index("idx_outbox_events_status_created", "outbox_events", ["status", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_outbox_events_status_created", table_name="outbox_events")
    op.drop_table("outbox_events")
