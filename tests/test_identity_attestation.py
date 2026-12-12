import uuid
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.core.security import create_access_token
from app.database import Base, get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.constituency import Constituency
from app.models.identity_verification import IdentityVerification
from app.models.user import User
from app.models.voter import Voter


@pytest_asyncio.fixture
async def setup_attestation():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        district = Constituency(id=uuid.uuid4(), name="verified", region="synthetic")
        other = Constituency(id=uuid.uuid4(), name="outside", region="synthetic")
        session.add_all([district, other])
        await session.flush()
        officer = User(
            id=uuid.uuid4(),
            username="officer-attest",
            role="POLLING_OFFICER",
            is_active=True,
            constituency_id=district.id,
            hashed_password="hash",
        )
        voter_user = User(
            id=uuid.uuid4(), username="voter-attest", role="VOTER", is_active=True, hashed_password="hash"
        )
        voter = Voter(
            id=uuid.uuid4(),
            national_id="synthetic-identity",
            full_name="Synthetic",
            dob=date(1990, 1, 1),
            constituency_id=district.id,
            status="active",
        )
        outside = Voter(
            id=uuid.uuid4(),
            national_id="synthetic-outside",
            full_name="Synthetic",
            dob=date(1990, 1, 1),
            constituency_id=other.id,
            status="active",
        )
        session.add_all([officer, voter_user, voter, outside])
        await session.commit()

        async def override_db():
            yield session

        app.dependency_overrides[get_db] = override_db
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                yield session, client, officer, voter_user, voter, outside
        finally:
            app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


def auth(user):
    return {"Authorization": "Bearer " + create_access_token({"sub": str(user.id)})}


@pytest.mark.asyncio
async def test_attestation_is_authorized_scoped_audited_and_never_links(setup_attestation):
    session, client, officer, voter_user, voter, outside = setup_attestation
    payload = {"method": "IN_PERSON", "reference": str(uuid.uuid4()), "attested": True}
    endpoint = f"/voters/{voter.id}/identity-verifications"
    assert (await client.post(endpoint, json=payload, headers=auth(voter_user))).status_code == 403
    assert (
        await client.post(f"/voters/{outside.id}/identity-verifications", json=payload, headers=auth(officer))
    ).status_code == 403
    assert (await client.post(endpoint, json={**payload, "attested": False}, headers=auth(officer))).status_code == 422
    assert (
        await client.post(endpoint, json={**payload, "officer_id": str(voter_user.id)}, headers=auth(officer))
    ).status_code == 422
    response = await client.post(endpoint, json=payload, headers=auth(officer))
    assert response.status_code == 201
    assert response.json()["activation"] == "unavailable"
    assert response.json()["trust_model"] == "demonstration-dual-control"
    verification = (await session.execute(select(IdentityVerification))).scalar_one()
    assert verification.officer_id == officer.id
    assert verification.voter_id == voter.id
    assert verification.method == "IN_PERSON"
    assert verification.verified_at is not None
    audit = (await session.execute(select(AuditLog))).scalar_one()
    assert audit.actor_id == officer.id and audit.target_id == verification.id
    await session.refresh(voter)
    assert voter.user_id is None
    assert (await client.post(endpoint, json=payload, headers=auth(officer))).status_code == 409
    assert (await session.scalar(select(func.count()).select_from(IdentityVerification))) == 1
    assert (await session.scalar(select(func.count()).select_from(AuditLog))) == 1


@pytest.mark.asyncio
async def test_database_rejects_two_voters_linked_to_one_account(setup_attestation):
    from sqlalchemy.exc import IntegrityError

    session, _, _, voter_user, voter, outside = setup_attestation
    voter.user_id = voter_user.id
    outside.user_id = voter_user.id
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()
