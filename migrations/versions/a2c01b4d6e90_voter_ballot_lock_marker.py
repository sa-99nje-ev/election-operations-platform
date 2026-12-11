"""M01: permit restricted ballot identity to acquire voter row locks."""
import sqlalchemy as sa
from alembic import op

revision = "a2c01b4d6e90"
down_revision = "7ac418d92e61"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("voters", sa.Column("ballot_lock_marker", sa.SmallInteger(), nullable=False, server_default="0"))
    op.create_check_constraint("ck_voters_ballot_lock_marker_zero", "voters", "ballot_lock_marker = 0")


def downgrade():
    op.drop_constraint("ck_voters_ballot_lock_marker_zero", "voters", type_="check")
    op.drop_column("voters", "ballot_lock_marker")
