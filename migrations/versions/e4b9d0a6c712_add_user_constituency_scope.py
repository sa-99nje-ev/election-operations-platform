"""add_user_constituency_scope

Revision ID: e4b9d0a6c712
Revises: c4c91f20a752
Create Date: 2026-11-01 10:45:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "e4b9d0a6c712"
down_revision = "c4c91f20a752"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("constituency_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_users_constituency_id_constituencies",
        "users",
        "constituencies",
        ["constituency_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_users_constituency_id", "users", ["constituency_id"])


def downgrade() -> None:
    op.drop_index("ix_users_constituency_id", table_name="users")
    op.drop_constraint(
        "fk_users_constituency_id_constituencies",
        "users",
        type_="foreignkey",
    )
    op.drop_column("users", "constituency_id")
