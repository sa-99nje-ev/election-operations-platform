"""Add constrained lock markers for ballot-role row locking.

Revision ID: fb9a3e4c1d72
Revises: 2f7c1b9a6d30
"""

from alembic import op
import sqlalchemy as sa


revision = "fb9a3e4c1d72"
down_revision = "2f7c1b9a6d30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "elections",
        sa.Column(
            "ballot_lock_marker",
            sa.SmallInteger(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_elections_ballot_lock_marker",
        "elections",
        "ballot_lock_marker = 0",
    )
    op.add_column(
        "polling_booths",
        sa.Column(
            "ballot_lock_marker",
            sa.SmallInteger(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_polling_booths_ballot_lock_marker",
        "polling_booths",
        "ballot_lock_marker = 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_polling_booths_ballot_lock_marker",
        "polling_booths",
        type_="check",
    )
    op.drop_column("polling_booths", "ballot_lock_marker")
    op.drop_constraint(
        "ck_elections_ballot_lock_marker",
        "elections",
        type_="check",
    )
    op.drop_column("elections", "ballot_lock_marker")
