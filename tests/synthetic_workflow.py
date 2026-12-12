"""Exercise a synthetic activation only in a disposable Testcontainers database."""
from app.models.election_candidate import ElectionCandidate

import asyncio
import base64
import secrets
import uuid

import pytest
from arq.worker import Worker
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config.settings import settings
from app.core.security import create_access_token
from app.core.error_handlers import register_error_handlers
from app.database import get_ballot_db, get_db
from app.main import app as production_app
from app.models.ballot_selection import BallotSelection
from app.models.candidate import Candidate
from app.models.election import Election
from app.models.outbox_event import OutboxEvent
from app.models.polling_booth import PollingBooth
from app.models.user import User
from app.models.voter import Voter
from app.models.voting_record import VotingRecord
from app.routers import auth, vote, voters
from app.dispatcher import DispatcherState, cycle
from app.workers import voting_worker
from app.core.redis_security import QUEUE_NAME
from app.workers.serialization import deserialize_job, serialize_job
from tests.synthetic_activation import test_activation_router as build_synthetic_router


async def exercise_synthetic_workflow(
    *,
    admin_engine,
    admin_url,
    api_factory,
    dispatcher_factory,
    ballot_engine,
    pool,
    worker_pool,
    district_id,
    officer,
    monkeypatch,
    caplog,
):
    assert admin_engine.url == admin_url
    assert not any(getattr(route, "path", "") == "/_synthetic/activate" for route in production_app.routes)
    marker = uuid.uuid4().hex
    monkeypatch.setenv("ELECTION_SYNTHETIC_ACTIVATION_TEST", "true")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError):
        build_synthetic_router(admin_engine, expected_url=admin_url, marker=marker)
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", secrets.token_urlsafe(32))

    admin_factory = async_sessionmaker(admin_engine, expire_on_commit=False)
    ballot_factory = async_sessionmaker(ballot_engine, expire_on_commit=False)
    ids = {name: uuid.uuid4() for name in ("candidate", "booth", "election", "approver")}
    # Only fixture operators are seeded in this disposable container. The
    # synthetic voter account is now provisioned through the actual API.
    async with admin_factory() as session:
        session.add_all(
            [
                User(id=ids["approver"], username="demo-approver-" + marker,
                     role="Election_Officer", is_active=True),
                Candidate(
                    id=ids["candidate"],
                    national_id="synthetic-workflow-candidate",
                    full_name="Synthetic",
                    party="Synthetic",
                    constituency_id=district_id,
                    user_id=officer.id,
                ),
                PollingBooth(
                    id=ids["booth"],
                    booth_code="SYNTHETIC-WORKFLOW",
                    location="Synthetic",
                    capacity=100,
                    constituency_id=district_id,
                    status="OPEN",
                ),
                Election(id=ids["election"], name="synthetic-workflow-" + marker, status="OPEN"),
            ]
        )
        await session.flush()
        session.add(ElectionCandidate(election_id=ids["election"],candidate_id=ids["candidate"],constituency_id=district_id,status="REGISTERED"))
        await session.commit()

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(auth.router, prefix="/auth")
    app.include_router(voters.router, prefix="/voters")
    app.include_router(vote.router)

    async def api_db():
        async with api_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def ballot_db():
        async with ballot_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = api_db
    app.dependency_overrides[get_ballot_db] = ballot_db
    officer_headers = {"Authorization": "Bearer " + create_access_token({"sub": str(officer.id)})}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic.invalid", timeout=30) as client:
        registration = await client.post(
            "/voters/",
            headers=officer_headers,
            json={
                "national_id": "synthetic-workflow-id",
                "full_name": "Synthetic",
                "dob": "1990-01-01",
                "constituency_id": str(district_id),
            },
        )
        assert registration.status_code == 201
        assert registration.json()["status"] == "pending_activation"
        voter_id = uuid.UUID(registration.json()["id"])
        attestation = await client.post(
            f"/voters/{voter_id}/identity-verifications",
            headers=officer_headers,
            json={"method": "IN_PERSON", "reference": str(uuid.uuid4()), "attested": True},
        )
        assert attestation.status_code == 201
        assert attestation.json()["activation"] == "approval_required"
        verification_id = uuid.UUID(attestation.json()["verification_id"])

        approver_headers = {"Authorization": "Bearer " + create_access_token({"sub": str(ids["approver"])})}
        approval = await client.post(f"/voters/{voter_id}/activation-approvals", headers=approver_headers,
                                     json={"verification_id": str(verification_id)})
        assert approval.status_code == 201, approval.text
        assert approval.json()["trust_model"] == "demonstration-dual-control"
        secret = approval.json()["activation_code"]
        invalid_secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
        password = secrets.token_urlsafe(24)
        username = "synthetic_" + uuid.uuid4().hex
        payload = {"code": secret, "username": username, "password": password}
        invalid = await client.post("/auth/activate", json={**payload, "code": invalid_secret})
        assert invalid.status_code == 400
        attempts = await asyncio.gather(*(client.post("/auth/activate", json=payload) for _ in range(3)))
        assert sorted(result.status_code for result in attempts) == [201, 400, 400]
        assert (await client.post("/auth/activate", json=payload)).status_code == 400
        for value in (secret, invalid_secret, password):
            if value in caplog.text or any(value in result.text for result in attempts):
                raise AssertionError("Synthetic activation credential appeared in logs or responses")

        login = await client.post("/auth/login", data={"username": username, "password": password})
        assert login.status_code == 200
        voter_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        ballot = {
            "voter_id": str(voter_id),
            "candidate_id": str(ids["candidate"]),
            "booth_id": str(ids["booth"]),
            "election_id": str(ids["election"]),
            "idempotency_key": uuid.uuid4().hex,
        }
        accepted = await client.post("/vote/cast", headers=voter_headers, json=ballot)
        assert accepted.status_code == 200 and accepted.json()["status"] == "COMMITTED"
        vote_id = uuid.UUID(accepted.json()["transaction_id"])
        replay = await client.post("/vote/cast", headers=voter_headers, json=ballot)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        duplicate = await client.post(
            "/vote/cast", headers=voter_headers, json={**ballot, "idempotency_key": uuid.uuid4().hex}
        )
        assert duplicate.status_code == 409

    state = DispatcherState()
    await cycle(dispatcher_factory, pool, state)
    assert state.dispatched == 1
    worker = Worker(
        functions=voting_worker.WorkerSettings.functions,
        redis_pool=worker_pool,
        queue_name=QUEUE_NAME,
        job_serializer=serialize_job,
        job_deserializer=deserialize_job,
        burst=True,
        handle_signals=False,
        poll_delay=0.1,
    )
    await worker.async_run()
    assert worker.jobs_complete == 1
    await asyncio.gather(*worker.tasks.values())
    async with admin_factory() as session:
        registered = await session.get(Voter, voter_id)
        account = await session.get(User, registered.user_id)
        assert account is not None and account.username == username and account.role == "Voter"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(VotingRecord)
                .where(VotingRecord.voter_id == voter_id, VotingRecord.election_id == ids["election"])
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count()).select_from(BallotSelection).where(BallotSelection.voting_record_id == vote_id)
            )
            == 1
        )
        event = (await session.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == vote_id))).scalar_one()
        assert event.status == "PROCESSED"
