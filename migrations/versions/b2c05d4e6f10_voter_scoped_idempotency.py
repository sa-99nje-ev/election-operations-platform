"""Scope opaque retry keys to voters, without rewriting any historical keys."""
from alembic import op
import sqlalchemy as sa

revision = "b2c05d4e6f10"
down_revision = "a2c01b4d6e90"
branch_labels = None
depends_on = None


def upgrade():
    # The local demo is stopped for migration. Keep DDL atomic; never drop the
    # existing unique constraint before the replacement has been established.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_unique_constraint("uq_voting_records_voter_idempotency", "voting_records", ["voter_id", "idempotency_key"])
    op.drop_constraint("uq_voting_records_idempotency_key", "voting_records", type_="unique")


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Offline downgrade cannot safely check cross-voter key collisions")
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE voting_records IN ACCESS EXCLUSIVE MODE")
    duplicates = op.get_bind().execute(sa.text(
        "SELECT count(*) FROM (SELECT idempotency_key FROM voting_records "
        "WHERE idempotency_key IS NOT NULL GROUP BY idempotency_key HAVING count(*) > 1) AS collisions"
    )).scalar_one()
    if duplicates:
        raise RuntimeError("Global retry-key downgrade blocked: cross-voter collisions exist; no rows changed")
    op.create_unique_constraint("uq_voting_records_idempotency_key", "voting_records", ["idempotency_key"])
    op.drop_constraint("uq_voting_records_voter_idempotency", "voting_records", type_="unique")
