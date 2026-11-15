"""phase2_vote_acceptance

Revision ID: d817aa99f8c8
Revises: 917949da489c
Create Date: 2026-10-31 19:30:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "d817aa99f8c8"
down_revision = "917949da489c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("voting_records", sa.Column("election_id", sa.UUID(), nullable=True))
    op.add_column("voting_records", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.add_column(
        "voting_records", sa.Column("status", sa.String(length=20), nullable=True, server_default="COMMITTED")
    )

    op.create_unique_constraint(
        "uq_voting_records_voter_election",
        "voting_records",
        ["voter_id", "election_id"],
    )
    op.create_unique_constraint(
        "uq_voting_records_idempotency_key",
        "voting_records",
        ["idempotency_key"],
    )

    op.create_table(
        "ballot_selections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("voting_record_id", sa.UUID(), nullable=False),
        sa.Column("candidate_id", sa.UUID(), nullable=False),
        sa.Column("booth_id", sa.UUID(), nullable=False),
        sa.Column("selection_hash", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["voting_record_id"], ["voting_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["candidate_id"], ["candidates.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["booth_id"], ["polling_booths.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("voting_record_id", name="uq_ballot_selections_record"),
    )

    op.create_index(
        "idx_voting_records_election_participation",
        "voting_records",
        ["voter_id", "election_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_voting_records_election_participation", table_name="voting_records")
    op.drop_table("ballot_selections")
    op.drop_constraint("uq_voting_records_idempotency_key", "voting_records", type_="unique")
    op.drop_constraint("uq_voting_records_voter_election", "voting_records", type_="unique")
    op.drop_column("voting_records", "status")
    op.drop_column("voting_records", "idempotency_key")
    op.drop_column("voting_records", "election_id")
