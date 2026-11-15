import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.deps import get_current_user, require_permission
from app.database import get_db
from app.core.security import create_access_token
from app.database import Base
from app.main import app
from app.models.constituency import Constituency
from app.models.user import User
from app.utils.authorization import authorize_action
from app.utils.exceptions import AuthorizationError


@pytest_asyncio.fixture
async def authorization_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_permission_policy_allows_and_denies_roles():
    admin = SimpleNamespace(role="ADMIN", constituency_id=None)
    officer = SimpleNamespace(role="ELECTION_OFFICER", constituency_id=None)
    polling_officer = SimpleNamespace(role="POLLING_OFFICER", constituency_id=uuid.uuid4())

    await require_permission("election.manage")(current_user=admin)
    await require_permission("candidate.register")(current_user=officer)
    with pytest.raises(HTTPException) as denied:
        await require_permission("election.manage")(current_user=polling_officer)
    assert denied.value.status_code == 403


def test_polling_officer_is_limited_to_assigned_constituency():
    assigned = uuid.uuid4()
    officer = SimpleNamespace(role="POLLING_OFFICER", constituency_id=assigned)

    authorize_action(officer, "booth.manage", assigned)
    with pytest.raises(AuthorizationError):
        authorize_action(officer, "booth.manage", uuid.uuid4())
    with pytest.raises(AuthorizationError):
        authorize_action(
            SimpleNamespace(role="POLLING_OFFICER", constituency_id=None),
            "voter.register",
            assigned,
        )


@pytest.mark.asyncio
async def test_current_user_rejects_inactive_accounts(authorization_session):
    user = User(
        id=uuid.uuid4(),
        username="inactive",
        hashed_password="hash",
        role="ADMIN",
        is_active=False,
    )
    authorization_session.add(user)
    await authorization_session.commit()
    token = create_access_token({"sub": str(user.id)})

    with pytest.raises(HTTPException) as denied:
        await get_current_user(authorization_session, token)
    assert denied.value.status_code == 401


@pytest.mark.asyncio
async def test_current_user_rejects_expired_access_tokens(authorization_session):
    token = create_access_token(
        {"sub": str(uuid.uuid4())},
        expires_delta=timedelta(seconds=-1),
    )

    with pytest.raises(HTTPException) as denied:
        await get_current_user(authorization_session, token)
    assert denied.value.status_code == 401


@pytest.mark.asyncio
async def test_current_user_resolves_subject_as_user_id(authorization_session):
    constituency = Constituency(name="Assigned", region="North")
    authorization_session.add(constituency)
    await authorization_session.flush()
    user = User(
        id=uuid.uuid4(),
        username="polling-officer",
        hashed_password="hash",
        role="POLLING_OFFICER",
        is_active=True,
        constituency_id=constituency.id,
    )
    authorization_session.add(user)
    await authorization_session.commit()
    token = create_access_token({"sub": str(user.id)})

    resolved = await get_current_user(authorization_session, token)
    assert resolved.id == user.id
    assert resolved.constituency_id == constituency.id


@pytest.mark.asyncio
async def test_election_creation_route_allows_admin_and_denies_voter(
    authorization_session,
):
    admin = User(
        id=uuid.uuid4(),
        username="route-admin",
        hashed_password="hash",
        role="ADMIN",
        is_active=True,
    )
    voter = User(
        id=uuid.uuid4(),
        username="route-voter",
        hashed_password="hash",
        role="VOTER",
        is_active=True,
    )
    authorization_session.add_all([admin, voter])
    await authorization_session.commit()

    async def override_db():
        yield authorization_session

    app.dependency_overrides[get_db] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            allowed = await client.post(
                "/elections",
                json={"name": "Authorized Election", "status": "DRAFT"},
                headers={"Authorization": f"Bearer {create_access_token({'sub': str(admin.id)})}"},
            )
            denied = await client.post(
                "/elections",
                json={"name": "Denied Election", "status": "DRAFT"},
                headers={"Authorization": f"Bearer {create_access_token({'sub': str(voter.id)})}"},
            )
        assert allowed.status_code == 201
        assert denied.status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_polling_officer_booth_routes_enforce_assigned_constituency(authorization_session):
    from app.models.polling_booth import PollingBooth

    assigned = Constituency(id=uuid.uuid4(), name="Assigned route district", region="Test")
    other = Constituency(id=uuid.uuid4(), name="Other route district", region="Test")
    officer = User(
        id=uuid.uuid4(),
        username="route-polling-officer",
        hashed_password="hash",
        role="POLLING_OFFICER",
        is_active=True,
        constituency_id=assigned.id,
    )
    own = PollingBooth(
        id=uuid.uuid4(),
        booth_code="OWN-BOOTH",
        location="Test",
        capacity=100,
        constituency_id=assigned.id,
        status="OPEN",
    )
    outside = PollingBooth(
        id=uuid.uuid4(),
        booth_code="OTHER-BOOTH",
        location="Test",
        capacity=100,
        constituency_id=other.id,
        status="OPEN",
    )
    authorization_session.add_all([assigned, other])
    await authorization_session.flush()
    authorization_session.add_all([officer, own, outside])
    await authorization_session.commit()

    async def override_db():
        yield authorization_session

    app.dependency_overrides[get_db] = override_db
    headers = {"Authorization": f"Bearer {create_access_token({'sub': str(officer.id)})}"}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(f"/booths/{own.id}", headers=headers)).status_code == 200
            assert (await client.get(f"/booths/{outside.id}", headers=headers)).status_code == 403
            assert (
                await client.post(f"/booths/{own.id}/status", headers=headers, json={"status": "CLOSED"})
            ).status_code == 200
            assert (
                await client.post(f"/booths/{outside.id}/status", headers=headers, json={"status": "CLOSED"})
            ).status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)
