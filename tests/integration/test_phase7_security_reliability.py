"""Phase 7 checks using the disposable restricted-role PostgreSQL fixtures."""
import asyncio
import os
import secrets
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import create_access_token, decode_access_token, get_password_hash
from app.database import get_ballot_db
from app.main import app
from tests.integration.test_auth_security import auth, sign_in, staff
from tests.integration.test_bootstrap_admin import bootstrap_database  # noqa: F401
from tests.integration.test_user_administration import users_env  # noqa: F401
from tests.integration.test_phase5_election_operations import (
    bind_voter, create_election, register, seed_booth, seed_candidate, status,
)

async def check_access(env, pair, expected):
    client = env[0]
    response = await client.get(f"/constituencies/{env[5]}", headers=auth(pair))
    assert response.status_code == expected, response.text


@pytest.mark.asyncio
async def test_session_logout_isolated_from_other_login(users_env):
    client = users_env[0]
    user, password = await staff(users_env)
    first = await sign_in(client, user["username"], password)
    other = await sign_in(client, user["username"], password)
    claims = decode_access_token(first["access_token"])
    other_claims = decode_access_token(other["access_token"])
    assert UUID(claims["sid"]) != UUID(other_claims["sid"])
    await check_access(users_env, first, 200)
    await check_access(users_env, other, 200)
    # A correctly signed token still cannot authenticate a nonexistent or
    # malformed session. Signing here is solely synthetic test setup.
    for sid in (str(uuid4()), "not-a-uuid", None):
        bad = create_access_token({"sub": user["id"], "tv": claims["tv"], "sid": sid})
        await check_access(users_env, {"access_token": bad}, 401)
    rotated = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200, rotated.text
    successor = rotated.json()
    assert decode_access_token(successor["access_token"])["sid"] == claims["sid"]
    await check_access(users_env, successor, 200)
    assert (await client.post("/auth/logout", json={"refresh_token": successor["refresh_token"]})).status_code == 204
    await check_access(users_env, first, 401)
    await check_access(users_env, successor, 401)
    await check_access(users_env, other, 200)
    # Other device can refresh; logout must not invalidate its session.
    assert (await client.post("/auth/refresh", json={"refresh_token": other["refresh_token"]})).status_code == 200


@pytest.mark.asyncio
async def test_parallel_refresh_reuse_revokes_access(users_env):
    client = users_env[0]
    user, password = await staff(users_env)
    first = await sign_in(client, user["username"], password)
    body = {"refresh_token": first["refresh_token"]}
    results = await asyncio.wait_for(asyncio.gather(
        client.post("/auth/refresh", json=body),
        client.post("/auth/refresh", json=body),
    ), timeout=30)
    assert sorted(r.status_code for r in results) == [200, 401]
    successor = next(r.json() for r in results if r.status_code == 200)
    await check_access(users_env, first, 401)
    await check_access(users_env, successor, 401)
    assert (await client.post("/auth/refresh", json={"refresh_token": successor["refresh_token"]})).status_code == 401


@pytest.mark.asyncio
async def test_concurrent_logout_is_idempotent(users_env):
    client, _, owner, *_ = users_env
    user, password = await staff(users_env)
    pair = await sign_in(client, user["username"], password)
    body = {"refresh_token": pair["refresh_token"]}
    results = await asyncio.wait_for(asyncio.gather(
        client.post("/auth/logout", json=body),
        client.post("/auth/logout", json=body),
    ), timeout=30)
    assert [r.status_code for r in results] == [204, 204]
    assert (await client.post("/auth/logout", json=body)).status_code == 204
    await check_access(users_env, pair, 401)
    with owner.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM audit_logs WHERE event_type='AUTH_LOGOUT' AND actor_id=:u"), {"u": UUID(user["id"])}) == 1
        sid = UUID(decode_access_token(pair["access_token"])["sid"])
        assert conn.scalar(text("SELECT count(*) FROM refresh_tokens WHERE family_id=:sid AND NOT invalidated"), {"sid": sid}) == 0


@pytest.mark.asyncio
async def test_refresh_racing_logout_cannot_leave_live_session(users_env):
    client = users_env[0]
    user, password = await staff(users_env)
    pair = await sign_in(client, user["username"], password)
    body = {"refresh_token": pair["refresh_token"]}
    refresh, logout = await asyncio.wait_for(asyncio.gather(
        client.post("/auth/refresh", json=body),
        client.post("/auth/logout", json=body),
    ), timeout=30)
    assert logout.status_code == 204
    assert refresh.status_code in (200, 401), refresh.text
    await check_access(users_env, pair, 401)
    if refresh.status_code == 200:
        successor = refresh.json()
        await check_access(users_env, successor, 401)
        assert (await client.post("/auth/refresh", json={"refresh_token": successor["refresh_token"]})).status_code == 401


@pytest.mark.asyncio
async def test_http_vote_retries_and_conflicts_commit_once(users_env, monkeypatch):
    client, admin, owner, api, _, district, _, voter_user = users_env
    a, b = seed_candidate(owner, district), seed_candidate(owner, district)
    booth = seed_booth(owner, district)
    voter = bind_voter(owner, district, voter_user)
    election = await create_election(client, admin)
    for candidate in (a, b):
        await register(client, admin, election, candidate)
    await status(client, admin, election, "SCHEDULED")
    await status(client, admin, election, "OPEN")
    password = secrets.token_urlsafe(24)
    digest = await asyncio.to_thread(get_password_hash, password)
    with owner.begin() as c:
        c.execute(text("UPDATE users SET hashed_password=:h,password_hash=:h WHERE id=:u"), {"h": digest, "u": voter_user})
    pair = await sign_in(client, "synthetic-voter", password)
    headers = auth(pair)
    ballot_url = make_url(os.environ["TEST_POSTGRES_BALLOT_ROLE_URL"]).set(database=api.url.database)
    engine = create_async_engine(ballot_url, hide_parameters=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async def ballot_db():
        async with factory() as s:
            yield s
    monkeypatch.setitem(app.dependency_overrides, get_ballot_db, ballot_db)
    body = {"voter_id": str(voter), "candidate_id": str(a), "booth_id": str(booth),
            "election_id": str(election), "idempotency_key": uuid4().hex}
    async def cast(data):
        return await client.post("/vote/cast", headers=headers, json=data)
    try:
        # Actual HTTP requests; independent restricted-role DB sessions.
        replies = await asyncio.wait_for(asyncio.gather(*(cast(body) for _ in range(4))), timeout=30)
        assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
        receipts = [r.json() for r in replies]
        assert sum(not r["replayed"] for r in receipts) == 1
        assert len({r["transaction_id"] for r in receipts}) == 1
        assert len({r["request_id"] for r in receipts}) == 1
        conflicts = await asyncio.wait_for(asyncio.gather(
            cast({**body, "candidate_id": str(b)}),
            cast({**body, "idempotency_key": uuid4().hex}),
        ), timeout=30)
        assert [r.status_code for r in conflicts] == [409, 409]
        with owner.connect() as c:
            record = c.execute(text("SELECT id, candidate_id FROM voting_records WHERE election_id=:e AND voter_id=:v"), {"e": election, "v": voter}).one()
            assert str(record.id) == receipts[0]["transaction_id"]
            assert record.candidate_id == a
            assert c.scalar(text("SELECT count(*) FROM ballot_selections WHERE voting_record_id=:id"), {"id": record.id}) == 1
            assert c.scalar(text("SELECT count(*) FROM outbox_events WHERE aggregate_id=:id AND event_type='vote.accepted'"), {"id": record.id}) == 1
        assert (await client.post("/auth/logout", json={"refresh_token": pair["refresh_token"]})).status_code == 204
        assert (await cast(body)).status_code == 401
    finally:
        await engine.dispose()
