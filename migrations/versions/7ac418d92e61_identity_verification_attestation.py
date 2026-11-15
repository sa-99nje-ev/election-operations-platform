"""Add officer attestations and prevent duplicate voter-account links.

Revision ID: 7ac418d92e61
Revises: fb9a3e4c1d72
"""

import sqlalchemy as sa
from alembic import op

revision = "7ac418d92e61"
down_revision = "fb9a3e4c1d72"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql:
        duplicates = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT count(*) FROM (SELECT user_id FROM voters WHERE user_id IS NOT NULL "
                    "GROUP BY user_id HAVING count(*) > 1) duplicate_accounts"
                )
            )
            .scalar_one()
        )
        if duplicates:
            raise RuntimeError("Cannot enforce unique voter-account links: existing duplicate links require review")
    op.create_unique_constraint("uq_voters_user_id", "voters", ["user_id"])
    op.create_table(
        "identity_verifications",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("voter_id", sa.UUID(), sa.ForeignKey("voters.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("officer_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("reference", sa.UUID(), nullable=False, unique=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("identity_verifications")
    op.drop_constraint("uq_voters_user_id", "voters", type_="unique")
