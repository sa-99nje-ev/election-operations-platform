"""Reject ambiguous historical records, then validate storage invariants."""
import sqlalchemy as sa
from alembic import op

revision = "c3d06e5f7a21"
down_revision = "b2c05d4e6f10"
branch_labels = None
depends_on = None

CHECKS = [('voting_records', 'ck_vote_election_present', 'election_id IS NOT NULL'),
 ('voting_records', 'ck_vote_booth_present', 'booth_id IS NOT NULL'),
 ('voting_records',
  'ck_vote_booth_agreement',
  'polling_booth_id IS NOT NULL AND polling_booth_id = booth_id'),
 ('voting_records', 'ck_vote_status', "status IS NOT NULL AND status = 'COMMITTED'"),
 ('voters', 'ck_voter_status', "status IN ('active','inactive','suspended')"),
 ('polling_booths', 'ck_booth_status', "status IN ('OPEN','CLOSED')"),
 ('polling_booths', 'ck_booth_capacity', 'capacity BETWEEN 1 AND 10000'),
 ('elections', 'ck_election_status', "status IN ('DRAFT','SCHEDULED','OPEN','CLOSED','CERTIFIED')"),
 ('users', 'ck_user_role', "role IN ('Admin','Election_Officer','Polling_Officer','Candidate','Voter')")]

PREFLIGHT = "SELECT 'null_election' AS invariant, count(*) AS violations FROM voting_records WHERE election_id IS NULL\nUNION ALL\nSELECT 'null_booth' AS invariant, count(*) AS violations FROM voting_records WHERE booth_id IS NULL\nUNION ALL\nSELECT 'booth_mismatch' AS invariant, count(*) AS violations FROM voting_records WHERE polling_booth_id IS DISTINCT FROM booth_id\nUNION ALL\nSELECT 'bad_vote_status' AS invariant, count(*) AS violations FROM voting_records WHERE status IS NULL OR status <> 'COMMITTED'\nUNION ALL\nSELECT 'bad_voter_status' AS invariant, count(*) AS violations FROM voters WHERE status IS NULL OR status NOT IN ('active','inactive','suspended')\nUNION ALL\nSELECT 'bad_booth_status' AS invariant, count(*) AS violations FROM polling_booths WHERE status IS NULL OR status NOT IN ('OPEN','CLOSED')\nUNION ALL\nSELECT 'bad_booth_capacity' AS invariant, count(*) AS violations FROM polling_booths WHERE capacity IS NULL OR capacity NOT BETWEEN 1 AND 10000\nUNION ALL\nSELECT 'bad_election_status' AS invariant, count(*) AS violations FROM elections WHERE status IS NULL OR status NOT IN ('DRAFT','SCHEDULED','OPEN','CLOSED','CERTIFIED')\nUNION ALL\nSELECT 'bad_role' AS invariant, count(*) AS violations FROM users WHERE role IS NULL OR upper(role) NOT IN ('ADMIN','ELECTION_OFFICER','POLLING_OFFICER','CANDIDATE','VOTER')"


def upgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Offline upgrade cannot inspect historical data")
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE users, voters, elections, polling_booths, voting_records IN SHARE ROW EXCLUSIVE MODE")
    violations = {name: count for name, count in op.get_bind().execute(sa.text(PREFLIGHT)) if count}
    if violations:
        raise RuntimeError(f"Invariant preflight failed (counts only): {violations}; no automatic repair")
    op.execute("UPDATE users SET role = CASE upper(role) WHEN 'ADMIN' THEN 'Admin' "
               "WHEN 'ELECTION_OFFICER' THEN 'Election_Officer' WHEN 'POLLING_OFFICER' THEN 'Polling_Officer' "
               "WHEN 'CANDIDATE' THEN 'Candidate' WHEN 'VOTER' THEN 'Voter' ELSE role END "
               "WHERE role NOT IN ('Admin','Election_Officer','Polling_Officer','Candidate','Voter')")
    for table, name, expression in CHECKS:
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expression}) NOT VALID")
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
    for column in ("election_id", "booth_id", "status"):
        op.alter_column("voting_records", column, nullable=False)
    # Temporary NOT NULL witnesses have served their purpose. Model metadata
    # matches the durable checks that remain after this migration.
    for name in ("ck_vote_election_present", "ck_vote_booth_present"):
        op.drop_constraint(name, "voting_records", type_="check")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    for column in ("election_id", "booth_id", "status"):
        op.alter_column("voting_records", column, nullable=True)
    for table, name, _ in reversed(CHECKS):
        if name not in {"ck_vote_election_present", "ck_vote_booth_present"}:
            op.drop_constraint(name, table, type_="check")
    # Canonical role values remain; their semantics are unchanged.
