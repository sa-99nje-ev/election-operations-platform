"""add_election_lifecycle

Revision ID: 8ea52d90d6b4
Revises: d817aa99f8c8
Create Date: 2026-10-31 19:45:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "8ea52d90d6b4"
down_revision = "d817aa99f8c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "elections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="DRAFT"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_foreign_key(
        "fk_voting_records_election_id",
        "voting_records",
        "elections",
        ["election_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint("fk_voting_records_election_id", "voting_records", type_="foreignkey")
    op.drop_table("elections")
