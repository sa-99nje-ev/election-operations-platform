from app.models.user import User
from app.models.constituency import Constituency
from app.models.candidate import Candidate
from app.models.polling_booth import PollingBooth
from app.models.election_candidate import ElectionCandidate
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models.election import Election
from app.repositories.election_repository import ElectionRepository
from app.services.election_service import ElectionService
from app.utils.enums import ElectionStatus
from app.utils.exceptions import ValidationError


@pytest_asyncio.fixture
async def election_service_fixture():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_transition_status_validates_allowed_sequence(election_service_fixture):
    session = election_service_fixture
    election = Election(
        id=uuid.uuid4(),
        name="Progressive Election",
        description="Check transition rules",
        status=ElectionStatus.DRAFT.value,
    )
    session.add(election)
    await session.commit()

    service = ElectionService(session=session, election_repo=ElectionRepository(session))
    admin=User(id=uuid.uuid4(),username="synthetic-admin",role="Admin",is_active=True)
    district=Constituency(id=uuid.uuid4(),name="Synthetic",region="Test")
    session.add_all([admin,district]); await session.flush()
    candidate=Candidate(id=uuid.uuid4(),national_id="SYN-CANDIDATE",full_name="Synthetic",party="Synthetic",constituency_id=district.id)
    booth=PollingBooth(id=uuid.uuid4(),booth_code="SYN-BOOTH",location="Synthetic",capacity=10,constituency_id=district.id,status="OPEN")
    session.add_all([candidate,booth]); await session.flush()
    session.add(ElectionCandidate(election_id=election.id,candidate_id=candidate.id,constituency_id=district.id,status="REGISTERED")); await session.commit()

    updated = await service.transition_status(election.id, ElectionStatus.SCHEDULED.value, admin)
    assert updated.status == ElectionStatus.SCHEDULED.value
    assert updated.started_at is None

    opened = await service.transition_status(updated.id, ElectionStatus.OPEN.value, admin)
    assert opened.status == ElectionStatus.OPEN.value
    assert opened.started_at is not None

    closed = await service.transition_status(opened.id, ElectionStatus.CLOSED.value, admin)
    assert closed.status == ElectionStatus.CLOSED.value
    assert closed.ended_at is not None

    with pytest.raises(ValidationError):
        await service.transition_status(closed.id, ElectionStatus.OPEN.value, admin)


@pytest.mark.asyncio
async def test_transition_status_rejects_unknown_state(election_service_fixture):
    session = election_service_fixture
    election = Election(
        id=uuid.uuid4(),
        name="Bad Election",
        description="Unknown state should fail",
        status=ElectionStatus.DRAFT.value,
    )
    session.add(election)
    await session.commit()

    service = ElectionService(session=session, election_repo=ElectionRepository(session))

    with pytest.raises(ValidationError):
        await service.transition_status(
            election.id,
            "INVALID_STATE",
            SimpleNamespace(role="ADMIN", constituency_id=None),
        )


@pytest.mark.asyncio
async def test_transition_requires_election_management_permission(election_service_fixture):
    session = election_service_fixture
    election = Election(
        id=uuid.uuid4(),
        name="Unauthorized Election",
        status=ElectionStatus.DRAFT.value,
    )
    session.add(election)
    await session.commit()
    service = ElectionService(session=session, election_repo=ElectionRepository(session))

    from app.utils.exceptions import AuthorizationError

    with pytest.raises(AuthorizationError):
        await service.transition_status(
            election.id,
            ElectionStatus.SCHEDULED.value,
            SimpleNamespace(role="POLLING_OFFICER", constituency_id=uuid.uuid4()),
        )
