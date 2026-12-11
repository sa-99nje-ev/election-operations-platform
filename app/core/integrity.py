"""Identify known uniqueness conflicts across PostgreSQL drivers and SQLite tests."""


def vote_constraint(exc):
    current = exc
    seen = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        name = getattr(current, "constraint_name", None) or getattr(getattr(current, "diag", None), "constraint_name", None)
        if name:
            return name
        # SQLite reports a column tuple, not a constraint name. Match only the
        # two exact expected forms; never turn unrelated errors into replays.
        message = str(current)
        if message == "UNIQUE constraint failed: voting_records.voter_id, voting_records.idempotency_key":
            return "uq_voting_records_voter_idempotency"
        if message == "UNIQUE constraint failed: voting_records.voter_id, voting_records.election_id":
            return "uq_voting_records_voter_election"
        current = getattr(current, "orig", None) or current.__cause__ or current.__context__
    return None
