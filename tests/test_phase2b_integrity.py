from types import SimpleNamespace

import pytest

from app.core.integrity import vote_constraint
from app.models.user import User


@pytest.mark.parametrize("name", ["uq_voting_records_voter_idempotency", "uq_voting_records_voter_election", "other_constraint"])
def test_driver_constraint_identity(name):
    assert vote_constraint(SimpleNamespace(orig=SimpleNamespace(diag=SimpleNamespace(constraint_name=name)))) == name
    assert vote_constraint(SimpleNamespace(orig=SimpleNamespace(constraint_name=name))) == name


def test_unknown_integrity_error_not_classified_as_retry():
    assert vote_constraint(ValueError("unrelated constraint")) is None


@pytest.mark.parametrize("role, canonical", [("ADMIN", "Admin"), ("voter", "Voter"), ("POLLING_OFFICER", "Polling_Officer")])
def test_canonical_role_assignment(role, canonical):
    assert User(role=role).role == canonical


def test_unknown_role_rejected():
    with pytest.raises(ValueError, match="Unsupported user role"):
        User(role="not_a_role")
