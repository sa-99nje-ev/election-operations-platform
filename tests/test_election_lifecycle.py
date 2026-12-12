from app.models.election_candidate import ElectionCandidate
import uuid
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models.election  # noqa: F401
import app.models.ballot_selection  # noqa: F401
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
from app.utils.exceptions import ElectionNotActiveError


@pytest_asyncio.fixture
async def election_service_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_vote_rejected_when_election_is_not_open(election_service_session):
    session = election_service_session
    admin = User(
        id=uuid.uuid4(),
        username="admin-e",
        hashed_password="hash",
        password_hash="hash",
        role="ADMIN",
        is_active=True,
    )
    constituency = Constituency(id=uuid.uuid4(), name="East", region="Region E")
    voter = Voter(
        id=uuid.uuid4(),
        national_id="v-e1",
        full_name="Eve Voter",
        dob=date(2000, 5, 1),
        constituency_id=constituency.id,
        user_id=admin.id,
        status="active",
    )
    candidate = Candidate(
        id=uuid.uuid4(),
        national_id="c-e1",
        full_name="Candidate East",
        party="Party E",
        constituency_id=constituency.id,
        user_id=admin.id,
    )
    booth = PollingBooth(
        id=uuid.uuid4(),
        booth_code="E-01",
        location="East Booth",
        capacity=50,
        constituency_id=constituency.id,
        status="OPEN",
    )
    election = Election(
        id=uuid.uuid4(),
        name="East Local Election",
        description="Not yet open",
        status=ElectionStatus.DRAFT.value,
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

    with pytest.raises(ElectionNotActiveError):
        await service.submit_vote(
            voter_id=voter.id,
            candidate_id=candidate.id,
            booth_id=booth.id,
            election_id=election.id,
            idempotency_key="draft-election-key",
        )


@pytest.mark.asyncio
async def test_vote_accepts_only_when_election_is_open(election_service_session):
    session = election_service_session
    admin = User(
        id=uuid.uuid4(),
        username="admin-open",
        hashed_password="hash",
        password_hash="hash",
        role="ADMIN",
        is_active=True,
    )
    constituency = Constituency(id=uuid.uuid4(), name="West", region="Region W")
    voter = Voter(
        id=uuid.uuid4(),
        national_id="v-w1",
        full_name="Wes Voter",
        dob=date(2001, 6, 4),
        constituency_id=constituency.id,
        user_id=admin.id,
        status="active",
    )
    candidate = Candidate(
        id=uuid.uuid4(),
        national_id="c-w1",
        full_name="Candidate West",
        party="Party W",
        constituency_id=constituency.id,
        user_id=admin.id,
    )
    booth = PollingBooth(
        id=uuid.uuid4(),
        booth_code="W-01",
        location="West Booth",
        capacity=70,
        constituency_id=constituency.id,
        status="OPEN",
    )
    election = Election(
        id=uuid.uuid4(),
        name="West Local Election",
        description="Open election",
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

    result = await service.submit_vote(
        voter_id=voter.id,
        candidate_id=candidate.id,
        booth_id=booth.id,
        election_id=election.id,
        idempotency_key="open-election-key",
    )

    assert result["status"] == "COMMITTED"
    assert result["election_id"] == str(election.id)

    election.status = ElectionStatus.CLOSED.value
    await session.commit()
    replay = await service.submit_vote(
        voter_id=voter.id,
        candidate_id=candidate.id,
        booth_id=booth.id,
        election_id=election.id,
        idempotency_key="open-election-key",
    )
    assert replay["replayed"] is True
    assert replay["transaction_id"] == result["transaction_id"]
