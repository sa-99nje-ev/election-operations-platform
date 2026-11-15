"""add_audit_merkle_checkpoints

Revision ID: 2f7c1b9a6d30
Revises: e4b9d0a6c712
Create Date: 2026-11-01 11:10:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "2f7c1b9a6d30"
down_revision = "e4b9d0a6c712"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_checkpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("first_sequence", sa.BigInteger(), nullable=False),
        sa.Column("last_sequence", sa.BigInteger(), nullable=False),
        sa.Column("leaf_count", sa.Integer(), nullable=False),
        sa.Column("root_hash", sa.String(length=64), nullable=False),
        sa.Column("signature", sa.String(length=256), nullable=False),
        sa.Column("signing_public_key", sa.String(length=128), nullable=False),
        sa.Column("anchor_reference", sa.String(length=1024), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_checkpoints_root_hash",
        "audit_checkpoints",
        ["root_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_audit_checkpoints_root_hash", table_name="audit_checkpoints")
    op.drop_table("audit_checkpoints")
