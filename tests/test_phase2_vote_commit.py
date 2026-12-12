from app.models.election_candidate import ElectionCandidate
import uuid
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models.ballot_selection  # noqa: F401
import app.models.election  # noqa: F401
from app.database import Base
from app.models.candidate import Candidate
from app.models.constituency import Constituency
from app.models.election import Election
from app.models.polling_booth import PollingBooth
from app.models.user import User
from app.models.voter import Voter
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.candidate_repository import CandidateRepository
from app.repositories.election_repository import ElectionRepository
from app.repositories.outbox_event_repository import OutboxEventRepository
from app.repositories.polling_booth_repository import PollingBoothRepository
from app.repositories.voter_repository import VoterRepository
from app.repositories.voting_record_repository import VotingRecordRepository
from app.services.voting_service import VotingService
from app.utils.enums import ElectionStatus
from app.utils.exceptions import DuplicateVoteError


@pytest_asyncio.fixture
async def vote_service_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_submit_vote_commits_once_and_replays_idempotently(vote_service_session):
    session = vote_service_session
    admin = User(
        id=uuid.uuid4(),
        username="admin",
        hashed_password="hash",
        password_hash="hash",
        role="ADMIN",
        is_active=True,
    )
    constituency = Constituency(id=uuid.uuid4(), name="North", region="Region 1")
    voter = Voter(
        id=uuid.uuid4(),
        national_id="v-001",
        full_name="Alice Voter",
        dob=date(1990, 1, 2),
        constituency_id=constituency.id,
        user_id=admin.id,
        status="active",
    )
    candidate = Candidate(
        id=uuid.uuid4(),
        national_id="c-001",
        full_name="Candidate One",
        party="Party A",
        constituency_id=constituency.id,
        user_id=admin.id,
    )
    booth = PollingBooth(
        id=uuid.uuid4(),
        booth_code="B-01",
        location="B1",
        capacity=100,
        constituency_id=constituency.id,
        status="OPEN",
    )
    election = Election(
        id=uuid.uuid4(),
        name="Phase 2 Election",
        description="Open election for acceptance tests",
        status=ElectionStatus.OPEN.value,
    )

    session.add_all([admin, constituency, voter, candidate, booth, election])
    await session.flush()
    session.add_all([ElectionCandidate(election_id=election.id,candidate_id=c.id,constituency_id=constituency.id,status="REGISTERED") for c in [candidate]])
    await session.commit()

    service = VotingService(
        session=session,
        voting_record_repo=VotingRecordRepository(session),
        voter_repo=VoterRepository(session),
        candidate_repo=CandidateRepository(session),
        booth_repo=PollingBoothRepository(session),
        audit_log_repo=AuditLogRepository(session),
        election_repo=ElectionRepository(session),
        outbox_repo=OutboxEventRepository(session),
    )

    election_id = election.id
    idempotency_key = "repeatable-key-1"

    first = await service.submit_vote(
        voter_id=voter.id,
        candidate_id=candidate.id,
        booth_id=booth.id,
        election_id=election_id,
        idempotency_key=idempotency_key,
    )
    assert first["status"] == "COMMITTED"
    assert first["replayed"] is False

    replay = await service.submit_vote(
        voter_id=voter.id,
        candidate_id=candidate.id,
        booth_id=booth.id,
        election_id=election_id,
        idempotency_key=idempotency_key,
    )
    assert replay["status"] == "COMMITTED"
    assert replay["replayed"] is True
    assert replay["transaction_id"] == first["transaction_id"]

    pending_events = await OutboxEventRepository(session).list_pending()
    assert len(pending_events) == 1
    assert pending_events[0].event_type == "vote.accepted"
    assert str(pending_events[0].aggregate_id) == first["transaction_id"]

    with pytest.raises(DuplicateVoteError):
        await service.submit_vote(
            voter_id=voter.id,
            candidate_id=candidate.id,
            booth_id=booth.id,
            election_id=election_id,
            idempotency_key="different-key-same-voter",
        )


@pytest.mark.asyncio
async def test_duplicate_idempotency_key_rejected_with_conflicting_payload(vote_service_session):
    session = vote_service_session
    admin = User(
        id=uuid.uuid4(),
        username="admin-2",
        hashed_password="hash",
        password_hash="hash",
        role="ADMIN",
        is_active=True,
    )
    constituency = Constituency(id=uuid.uuid4(), name="South", region="Region 2")
    voter = Voter(
        id=uuid.uuid4(),
        national_id="v-002",
        full_name="Bob Voter",
        dob=date(1992, 2, 3),
        constituency_id=constituency.id,
        user_id=admin.id,
        status="active",
    )
    candidate_a = Candidate(
        id=uuid.uuid4(),
        national_id="c-002",
        full_name="Candidate A",
        party="Party A",
        constituency_id=constituency.id,
        user_id=admin.id,
    )
    candidate_b = Candidate(
        id=uuid.uuid4(),
        national_id="c-003",
        full_name="Candidate B",
        party="Party B",
        constituency_id=constituency.id,
        user_id=admin.id,
    )
    booth = PollingBooth(
        id=uuid.uuid4(),
        booth_code="B-02",
        location="B2",
        capacity=80,
        constituency_id=constituency.id,
        status="OPEN",
    )
    election = Election(
        id=uuid.uuid4(),
        name="Conflict Election",
        description="Election used for idempotency conflict tests",
        status=ElectionStatus.OPEN.value,
    )

    session.add_all([admin, constituency, voter, candidate_a, candidate_b, booth, election])
    await session.flush()
    session.add_all([ElectionCandidate(election_id=election.id,candidate_id=c.id,constituency_id=constituency.id,status="REGISTERED") for c in [candidate_a, candidate_b]])
    await session.commit()

    service = VotingService(
        session=session,
        voting_record_repo=VotingRecordRepository(session),
        voter_repo=VoterRepository(session),
        candidate_repo=CandidateRepository(session),
        booth_repo=PollingBoothRepository(session),
        audit_log_repo=AuditLogRepository(session),
        election_repo=ElectionRepository(session),
        outbox_repo=OutboxEventRepository(session),
    )

    await service.submit_vote(
        voter_id=voter.id,
        candidate_id=candidate_a.id,
        booth_id=booth.id,
        election_id=election.id,
        idempotency_key="must-conflict",
    )

    with pytest.raises(DuplicateVoteError):
        await service.submit_vote(
            voter_id=voter.id,
            candidate_id=candidate_b.id,
            booth_id=booth.id,
            election_id=election.id,
            idempotency_key="must-conflict",
        )
