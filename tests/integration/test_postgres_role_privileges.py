from app.models.election_candidate import ElectionCandidate
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine


ROLE_URLS = {
    role: os.getenv(f"TEST_POSTGRES_{role.upper()}_ROLE_URL")
    for role in ("api", "ballot", "worker", "dashboard", "migrator", "dispatcher")
}
pytestmark = pytest.mark.skipif(
    not all(ROLE_URLS.values()),
    reason="Set all TEST_POSTGRES_*_ROLE_URL values to an isolated, migrated role-test database",
)


@pytest_asyncio.fixture
async def role_engines():
    engines = {role: create_async_engine(url) for role, url in ROLE_URLS.items() if url is not None}
    try:
        yield engines
    finally:
        for engine in engines.values():
            await engine.dispose()


async def _assert_statement_denied(connection, statement: str) -> None:
    with pytest.raises(DBAPIError):
        await connection.execute(text(statement))
    await connection.rollback()


@pytest.mark.asyncio
async def test_api_role_reads_aggregate_columns_without_voter_linkage(role_engines):
    async with role_engines["api"].connect() as connection:
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'voting_records', 'SELECT')"))
        assert await connection.scalar(
            text("SELECT has_column_privilege(current_user, 'voting_records', 'candidate_id', 'SELECT')")
        )
        assert not await connection.scalar(
            text("SELECT has_column_privilege(current_user, 'voting_records', 'voter_id', 'SELECT')")
        )
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'voting_records', 'INSERT')"))
        assert not await connection.scalar(
            text("SELECT has_table_privilege(current_user, 'ballot_selections', 'SELECT')")
        )
        assert not await connection.scalar(
            text("SELECT has_table_privilege(current_user, 'ballot_selections', 'INSERT')")
        )
        assert await connection.scalar(
            text(
                "SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole "
                "FROM pg_roles WHERE rolname = current_user"
            )
        )
        await _assert_statement_denied(connection, "SELECT voter_id FROM voting_records LIMIT 0")


@pytest.mark.asyncio
async def test_ballot_role_can_accept_votes_without_admin_or_audit_access(role_engines):
    async with role_engines["ballot"].connect() as connection:
        await connection.execute(text("SELECT voter_id, candidate_id FROM voting_records LIMIT 0"))
        assert await connection.scalar(text("SELECT has_table_privilege(current_user, 'voting_records', 'INSERT')"))
        assert await connection.scalar(text("SELECT has_table_privilege(current_user, 'ballot_selections', 'INSERT')"))
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'elections', 'UPDATE')"))
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'audit_logs', 'SELECT')"))
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'outbox_events', 'SELECT')"))
        await _assert_statement_denied(connection, "SELECT payload FROM outbox_events LIMIT 0")


@pytest.mark.asyncio
async def test_vote_acceptance_transaction_succeeds_as_restricted_ballot_role(role_engines):
    from datetime import date

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import delete, func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.models  # noqa: F401
    from app.core.security import create_access_token
    from app.database import get_ballot_db, get_db
    from app.main import app
    from app.models.ballot_selection import BallotSelection
    from app.models.candidate import Candidate
    from app.models.constituency import Constituency
    from app.models.election import Election
    from app.models.outbox_event import OutboxEvent
    from app.models.polling_booth import PollingBooth
    from app.models.user import User
    from app.models.voter import Voter
    from app.models.voting_record import VotingRecord

    ids = {key: uuid.uuid4() for key in ("user", "constituency", "voter", "candidate", "booth", "election")}
    key = f"role-acceptance-{uuid.uuid4()}"
    migration_sessions = async_sessionmaker(role_engines["migrator"], expire_on_commit=False)
    api_sessions = async_sessionmaker(role_engines["api"], expire_on_commit=False)
    ballot_sessions = async_sessionmaker(role_engines["ballot"], expire_on_commit=False)

    async with migration_sessions() as session:
        user = User(
            id=ids["user"],
            username=f"role-test-{ids['user']}",
            password_hash="test-hash",
            hashed_password="test-hash",
            role="VOTER",
            is_active=True,
        )
        constituency = Constituency(
            id=ids["constituency"],
            name=f"Role test {ids['constituency']}",
            region="Integration",
        )
        voter = Voter(
            id=ids["voter"],
            national_id=f"role-{ids['voter']}",
            full_name="Role Test Voter",
            dob=date(1990, 1, 1),
            constituency_id=ids["constituency"],
            user_id=ids["user"],
            status="active",
        )
        candidate = Candidate(
            id=ids["candidate"],
            national_id=f"role-{ids['candidate']}",
            full_name="Role Test Candidate",
            party="Integration",
            constituency_id=ids["constituency"],
            user_id=ids["user"],
        )
        booth = PollingBooth(
            id=ids["booth"],
            booth_code=f"R-{ids['booth'].hex[:12]}",
            location="Role test",
            capacity=10,
            constituency_id=ids["constituency"],
            status="OPEN",
        )
        election = Election(
            id=ids["election"],
            name=f"Role test election {ids['election']}",
            status="OPEN",
        )
        session.add_all([user, constituency, voter, candidate, booth, election])
        await session.flush()
        session.add(ElectionCandidate(election_id=election.id,candidate_id=candidate.id,constituency_id=constituency.id,status="REGISTERED"))
        await session.commit()

    try:
        async with role_engines["ballot"].connect() as connection:
            assert await connection.scalar(
                text("SELECT has_column_privilege(current_user, 'elections', 'ballot_lock_marker', 'UPDATE')")
            )
            with pytest.raises(DBAPIError, match="ck_elections_ballot_lock_marker"):
                await connection.execute(
                    text("UPDATE elections SET ballot_lock_marker = 1 WHERE id = :election_id"),
                    {"election_id": ids["election"]},
                )
            await connection.rollback()
            with pytest.raises(DBAPIError, match="ck_polling_booths_ballot_lock_marker"):
                await connection.execute(
                    text("UPDATE polling_booths SET ballot_lock_marker = 1 WHERE id = :booth_id"),
                    {"booth_id": ids["booth"]},
                )
            await connection.rollback()

        async def override_api_db():
            async with api_sessions() as session:
                yield session

        async def override_ballot_db():
            async with ballot_sessions() as session:
                yield session

        app.dependency_overrides[get_db] = override_api_db
        app.dependency_overrides[get_ballot_db] = override_ballot_db
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post(
                    "/vote/cast",
                    json={
                        "voter_id": str(ids["voter"]),
                        "candidate_id": str(ids["candidate"]),
                        "booth_id": str(ids["booth"]),
                        "election_id": str(ids["election"]),
                        "idempotency_key": key,
                    },
                    headers={"Authorization": f"Bearer {create_access_token({'sub': str(ids['user'])})}"},
                )
            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "COMMITTED"
        finally:
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(get_ballot_db, None)

        async with migration_sessions() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(VotingRecord)
                    .where(VotingRecord.id == uuid.UUID(result["transaction_id"]))
                )
                == 1
            )
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(BallotSelection)
                    .where(
                        BallotSelection.voting_record_id == uuid.UUID(result["transaction_id"]),
                        BallotSelection.candidate_id == ids["candidate"],
                    )
                )
                == 1
            )
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(OutboxEvent)
                    .where(OutboxEvent.aggregate_id == uuid.UUID(result["transaction_id"]))
                )
                == 1
            )
    finally:
        async with migration_sessions() as session:
            record_id = await session.scalar(select(VotingRecord.id).where(VotingRecord.idempotency_key == key))
            if record_id is not None:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_id == record_id))
                await session.execute(delete(BallotSelection).where(BallotSelection.voting_record_id == record_id))
                await session.execute(delete(VotingRecord).where(VotingRecord.id == record_id))
            await session.execute(delete(Voter).where(Voter.id == ids["voter"]))
            await session.execute(delete(ElectionCandidate).where(ElectionCandidate.election_id == ids["election"]))
            await session.execute(delete(Candidate).where(Candidate.id == ids["candidate"]))
            await session.execute(delete(PollingBooth).where(PollingBooth.id == ids["booth"]))
            await session.execute(delete(Election).where(Election.id == ids["election"]))
            await session.execute(delete(Constituency).where(Constituency.id == ids["constituency"]))
            await session.execute(delete(User).where(User.id == ids["user"]))
            await session.commit()


@pytest.mark.asyncio
async def test_worker_is_limited_to_outbox_processing_columns(role_engines):
    from unittest.mock import patch

    from sqlalchemy import delete, select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models.outbox_event import OutboxEvent
    from app.workers.voting_worker import process_outbox_event

    event_id = uuid.uuid4()
    migration_sessions = async_sessionmaker(role_engines["migrator"], expire_on_commit=False)
    worker_sessions = async_sessionmaker(role_engines["worker"], expire_on_commit=False)
    async with migration_sessions() as session:
        session.add(
            OutboxEvent(
                id=event_id,
                aggregate_type="voting_record",
                aggregate_id=uuid.uuid4(),
                event_type="test.role-ack",
                payload="{}",
                status="PROCESSING",
                attempts=1,
            )
        )
        await session.commit()

    async with role_engines["worker"].connect() as connection:
        await connection.execute(text("SELECT id, status, attempts FROM outbox_events LIMIT 0"))
        assert await connection.scalar(
            text("SELECT has_column_privilege(current_user, 'outbox_events', 'status', 'UPDATE')")
        )
        assert not await connection.scalar(
            text("SELECT has_column_privilege(current_user, 'outbox_events', 'payload', 'SELECT')")
        )
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'voting_records', 'SELECT')"))
        await _assert_statement_denied(connection, "SELECT payload FROM outbox_events LIMIT 0")

    try:
        with patch("app.workers.voting_worker.AsyncSessionLocal", worker_sessions):
            acknowledgement = await process_outbox_event({}, str(event_id), 1, {})
            replay = await process_outbox_event({}, str(event_id), 1, {})
        assert acknowledgement["status"] == "PROCESSED"
        assert replay["status"] == "PROCESSED"
        async with migration_sessions() as session:
            persisted = await session.scalar(select(OutboxEvent).where(OutboxEvent.id == event_id))
            assert persisted.status == "PROCESSED"
    finally:
        async with migration_sessions() as session:
            await session.execute(delete(OutboxEvent).where(OutboxEvent.id == event_id))
            await session.commit()


@pytest.mark.asyncio
async def test_dashboard_cannot_join_voter_identity_to_ballot_choice(role_engines):
    async with role_engines["dashboard"].connect() as connection:
        await connection.execute(text("SELECT COUNT(*) FROM voting_records"))
        await connection.execute(text("SELECT status, voter_count FROM public.dashboard_voter_counts"))
        for column in ("id", "national_id", "full_name", "status", "constituency_id", "dob", "user_id"):
            assert not await connection.scalar(text(
                "SELECT has_column_privilege(current_user, 'public.voters', :column, 'SELECT')"
            ), {"column": column})
            await _assert_statement_denied(connection, f"SELECT {column} FROM public.voters LIMIT 0")
        await _assert_statement_denied(connection, "SELECT COUNT(*) FROM public.voters")
        await connection.execute(text("SELECT candidate_id, voted_at FROM voting_records LIMIT 0"))
        await _assert_statement_denied(connection, "SELECT voter_id FROM voting_records LIMIT 0")
        await _assert_statement_denied(connection, "SELECT candidate_id FROM ballot_selections LIMIT 0")


@pytest.mark.asyncio
async def test_migrator_is_non_superuser_and_owns_migration_schema(role_engines):
    async with role_engines["migrator"].connect() as connection:
        assert await connection.scalar(
            text(
                "SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole "
                "FROM pg_roles WHERE rolname = current_user"
            )
        )
        assert await connection.scalar(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')"))
        await connection.rollback()
        transaction = await connection.begin()
        try:
            table_name = f"privilege_test_{uuid.uuid4().hex}"
            await connection.execute(text(f'CREATE TABLE public."{table_name}" (id integer)'))
            owner = await connection.scalar(
                text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass(:table_name)"),
                {"table_name": f"public.{table_name}"},
            )
            assert owner == await connection.scalar(text("SELECT current_user"))
        finally:
            await transaction.rollback()


@pytest.mark.asyncio
async def test_dashboard_aggregate_view_matches_authoritative_voter_counts(role_engines):
    district = uuid.uuid4()
    voter = uuid.uuid4()
    async with role_engines["migrator"].begin() as conn:
        await conn.execute(text("INSERT INTO constituencies (id, name, region) VALUES (:id, :name, 'Test')"),
                           {"id": district, "name": "Dashboard aggregate " + str(district)})
        await conn.execute(text("INSERT INTO voters (id, national_id, full_name, dob, constituency_id, status) "
                                "VALUES (:id, :nid, 'Synthetic', '1990-01-01', :district, 'active')"),
                           {"id": voter, "nid": str(voter), "district": district})
    try:
        async with role_engines["migrator"].connect() as conn:
            expected = dict((await conn.execute(text("SELECT status, count(*) FROM public.voters GROUP BY status"))).all())
        async with role_engines["dashboard"].connect() as conn:
            actual = dict((await conn.execute(text("SELECT status, voter_count FROM public.dashboard_voter_counts"))).all())
        assert actual == expected
        assert actual["active"] >= 1
    finally:
        async with role_engines["migrator"].begin() as conn:
            await conn.execute(text("DELETE FROM voters WHERE id=:id"), {"id": voter})
            await conn.execute(text("DELETE FROM constituencies WHERE id=:id"), {"id": district})


@pytest.mark.asyncio
async def test_ballot_voter_lock_privilege_without_status_update(role_engines):
    async with role_engines['ballot'].connect() as connection:
        await connection.execute(text('SELECT id FROM voters LIMIT 0 FOR SHARE'))
        assert await connection.scalar(text("SELECT has_column_privilege(current_user, 'voters', 'ballot_lock_marker', 'UPDATE')"))
        assert not await connection.scalar(text("SELECT has_column_privilege(current_user, 'voters', 'status', 'UPDATE')"))
        await _assert_statement_denied(connection, "UPDATE voters SET status='active' WHERE false")

@pytest.mark.asyncio
async def test_reporting_roles_use_canonical_booth_only(role_engines):
    for role in ('api', 'dashboard'):
        async with role_engines[role].connect() as conn:
            await conn.execute(text('SELECT booth_id FROM voting_records LIMIT 0'))
            assert not await conn.scalar(text("SELECT has_column_privilege(current_user, 'voting_records', 'polling_booth_id', 'SELECT')"))
            await _assert_statement_denied(conn, 'SELECT polling_booth_id FROM voting_records LIMIT 0')

@pytest.mark.asyncio
async def test_dispatcher_has_outbox_access_but_not_voter_or_ballot_access(role_engines):
    async with role_engines['dispatcher'].connect() as connection:
        await connection.execute(text('SELECT id, status, voted_at FROM voting_records LIMIT 0'))
        await connection.execute(text('SELECT id, status, delivery_generation FROM outbox_events LIMIT 0'))
        assert await connection.scalar(text("SELECT has_table_privilege(current_user, 'outbox_events', 'INSERT')"))
        assert await connection.scalar(text("SELECT has_table_privilege(current_user, 'outbox_events', 'UPDATE')"))
        await _assert_statement_denied(connection, 'SELECT voter_id FROM voting_records LIMIT 0')
        await _assert_statement_denied(connection, 'SELECT candidate_id FROM voting_records LIMIT 0')
        await _assert_statement_denied(connection, 'SELECT national_id FROM voters LIMIT 0')
        await _assert_statement_denied(connection, 'SELECT candidate_id FROM ballot_selections LIMIT 0')
        await _assert_statement_denied(connection, 'SELECT * FROM users LIMIT 0')
    async with role_engines['api'].connect() as connection:
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'outbox_events', 'INSERT')"))
        assert not await connection.scalar(text("SELECT has_table_privilege(current_user, 'outbox_events', 'UPDATE')"))
        assert await connection.scalar(text("SELECT has_column_privilege(current_user, 'outbox_events', 'status', 'UPDATE')"))
        await _assert_statement_denied(connection, "UPDATE outbox_events SET payload='{}' WHERE false")
        await _assert_statement_denied(connection, 'INSERT INTO outbox_events DEFAULT VALUES')
