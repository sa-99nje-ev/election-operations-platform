"""
Unit tests for domain services using AsyncSession.
"""

import pytest
import uuid
from unittest.mock import AsyncMock
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories.audit_log_repository import AuditLogRepository
from app.services.voting_service import VotingService


@pytest.mark.asyncio
async def test_voting_service_instantiation():
    mock_session = AsyncMock()
    service = VotingService(
        session=mock_session,
        voting_record_repo=AsyncMock(),
        voter_repo=AsyncMock(),
        candidate_repo=AsyncMock(),
        booth_repo=AsyncMock(),
        audit_log_repo=AsyncMock(),
        election_repo=AsyncMock(),
        outbox_repo=AsyncMock(),
    )
    assert service is not None


def test_audit_log_repository_writes_hash_chain():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    with Session() as session:
        repo = AuditLogRepository(session)

        first = repo.create_audit_log("USER_LOGIN", None, None, "success", "127.0.0.1")
        second = repo.create_audit_log("VOTE_SUBMISSION", None, None, "success", "127.0.0.1")

        assert first.previous_hash is None
        assert second.previous_hash == first.entry_hash
        assert first.entry_hash != second.entry_hash
        assert first.entry_hash
        assert second.entry_hash
        assert repo.verify_chain() == {
            "valid": True,
            "entries_checked": 2,
            "error": None,
        }

        first.outcome = "failure"
        session.flush()
        assert repo.verify_chain()["error"] == "entry_hash_mismatch"

        session.commit()


def test_vote_audit_does_not_store_voter_or_candidate_ids():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    voter_id = uuid.uuid4()
    candidate_id = uuid.uuid4()
    with Session() as session:
        repo = AuditLogRepository(session)
        entry = repo.log_vote_submission(voter_id, candidate_id, "success")
        assert entry.actor_id is None
        assert entry.target_id is None
