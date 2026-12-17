from app.models.election_candidate import ElectionCandidate
import asyncio
import os
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from arq.connections import ArqRedis
from redis.asyncio import ConnectionPool
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base
from app.models.audit_chain_state import AuditChainState
from app.models.audit_log import AuditLog
from app.models.candidate import Candidate
from app.models.constituency import Constituency
from app.models.election import Election
from app.models.outbox_event import OutboxEvent
from app.models.polling_booth import PollingBooth
from app.models.user import User
from app.models.voter import Voter
from app.models.voting_record import VotingRecord
from app.models.ballot_selection import BallotSelection
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.candidate_repository import CandidateRepository
from app.repositories.constituency_repository import ConstituencyRepository
from app.repositories.election_repository import ElectionRepository
from app.repositories.outbox_event_repository import OutboxEventRepository
from app.repositories.polling_booth_repository import PollingBoothRepository
from app.repositories.voter_repository import VoterRepository
from app.repositories.voting_record_repository import VotingRecordRepository
from app.services.election_service import ElectionService
from app.services.outbox_processor_service import OutboxProcessorService
from app.services.polling_booth_service import PollingBoothService
from app.services.voting_service import VotingService
from app.utils.enums import ElectionStatus
from app.utils.exceptions import BoothClosedError, DuplicateVoteError, ElectionNotActiveError


POSTGRES_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="Set TEST_POSTGRES_URL to run real PostgreSQL integration tests",
)


@pytest_asyncio.fixture
async def postgres_sessions(request):
    from contextlib import AsyncExitStack
    import importlib
    import time
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    stress = getattr(request.node, "originalname", None) == "test_fifty_concurrent_voter_suspension_pairs"
    schema_name = f"test_election_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(POSTGRES_URL)
    engine = None
    created = False
    try:
        async with admin_engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        created = True
        # Previous peak was SQLAlchemy defaults: 5 persistent + 10 overflow.
        # For the stress rounds only, retain those same 15 connections so
        # connection establishment is not part of the row-lock timing test.
        pool_options = {"pool_size": 15, "max_overflow": 0} if stress else {}
        engine = create_async_engine(
            POSTGRES_URL,
            connect_args={"server_settings": {"search_path": schema_name}},
            **pool_options,
        )
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(text('INSERT INTO audit_chain_state(id,next_sequence) VALUES (1,1)'))
            if stress:
                # Reuse actual migration code, not a second audit implementation.
                def install_m09(sync):
                    assert sync.scalar(text('SELECT current_schema()')) == schema_name
                    migration = importlib.import_module('migrations.versions.d0e09a2f3b94_audit_append')
                    with Operations.context(MigrationContext.configure(sync)):
                        migration.upgrade()
                await connection.run_sync(install_m09)
                assert await connection.scalar(text("SELECT to_regprocedure('eop_audit_append(text,uuid,uuid,text,text)') IS NOT NULL"))
        if stress:
            start = time.perf_counter()
            async with AsyncExitStack() as stack:
                for _ in range(15):
                    c = await stack.enter_async_context(engine.connect())
                    assert await c.scalar(text('SELECT current_schema()')) == schema_name
            print(f'Synthetic stress pool preflight: 15 connections ready in {time.perf_counter()-start:.3f}s', flush=True)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        yield factory, engine, schema_name
    finally:
        try:
            if engine is not None:
                await engine.dispose()
            if created:
                async with admin_engine.begin() as connection:
                    await connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        finally:
            await admin_engine.dispose()


async def _make_dataset(factory, constituency_name="Concurrency District", election_id=None):
    ids = {
        key: uuid.uuid4()
        for key in ("user", "constituency", "voter", "candidate_a", "candidate_b", "booth", "election")
    }
    async with factory() as session:
        user = User(
            id=ids["user"],
            username=f"pg-{ids['user']}",
            password_hash="hash",
            hashed_password="hash",
            role="ADMIN",
            is_active=True,
        )
        constituency = Constituency(
            id=ids["constituency"],
            name=f"{constituency_name}-{ids['constituency']}",
            region="Integration",
        )
        voter = Voter(
            id=ids["voter"],
            national_id=f"v-{ids['voter']}",
            full_name="Postgres Voter",
            dob=date(1990, 1, 1),
            constituency_id=ids["constituency"],
            user_id=ids["user"],
            status="active",
        )
        candidates = [
            Candidate(
                id=ids[key],
                national_id=f"c-{ids[key]}",
                full_name=key,
                party="Integration Party",
                constituency_id=ids["constituency"],
                user_id=ids["user"],
            )
            for key in ("candidate_a", "candidate_b")
        ]
        booth = PollingBooth(
            id=ids["booth"],
            booth_code=f"B-{ids['booth'].hex[:12]}",
            location="Integration booth",
            capacity=100,
            constituency_id=ids["constituency"],
            status="OPEN",
        )
        election = None
        if election_id is None:
            election = Election(
                id=ids["election"],
                name=f"Integration election {ids['election']}",
                status=ElectionStatus.OPEN.value,
            )
        else:
            ids["election"] = election_id
        entities = [user, constituency, voter, *candidates, booth]
        if election is not None:
            entities.append(election)
        session.add_all(entities)
        await session.flush()
        session.add_all([ElectionCandidate(election_id=ids["election"],candidate_id=c.id,constituency_id=ids["constituency"],status="REGISTERED") for c in candidates])
        await session.commit()
    return ids


def _voting_service(session):
    return VotingService(
        session=session,
        voting_record_repo=VotingRecordRepository(session),
        voter_repo=VoterRepository(session),
        candidate_repo=CandidateRepository(session),
        booth_repo=PollingBoothRepository(session),
        audit_log_repo=AuditLogRepository(session),
        election_repo=ElectionRepository(session),
        outbox_repo=OutboxEventRepository(session),
    )


async def _submit(factory, ids, key, candidate_key="candidate_a"):
    async with factory() as session:
        return await _voting_service(session).submit_vote(
            voter_id=ids["voter"],
            candidate_id=ids[candidate_key],
            booth_id=ids["booth"],
            election_id=ids["election"],
            idempotency_key=key,
        )


@pytest.mark.asyncio
async def test_two_concurrent_votes_for_one_voter_commit_exactly_once(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    results = await asyncio.gather(
        _submit(factory, ids, "concurrent-a"),
        _submit(factory, ids, "concurrent-b"),
        return_exceptions=True,
    )

    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, DuplicateVoteError) for result in results) == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 1
        assert await session.scalar(select(func.count()).select_from(BallotSelection)) == 1
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 1


@pytest.mark.asyncio
async def test_simultaneous_identical_idempotency_key_replays(postgres_sessions, monkeypatch):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    barrier = asyncio.Barrier(2)
    original_lock = PollingBoothRepository.get_by_id_for_update

    async def synchronized_lock(repository, booth_id):
        await barrier.wait()
        return await original_lock(repository, booth_id)

    monkeypatch.setattr(PollingBoothRepository, "get_by_id_for_update", synchronized_lock)
    results = await asyncio.gather(
        _submit(factory, ids, "same-concurrent-key"),
        _submit(factory, ids, "same-concurrent-key"),
    )

    assert sorted(result["replayed"] for result in results) == [False, True]
    assert results[0]["transaction_id"] == results[1]["transaction_id"]
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 1
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 1


@pytest.mark.asyncio
async def test_conflicting_idempotency_key_reuse_is_rejected(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    await _submit(factory, ids, "conflict-key")
    with pytest.raises(DuplicateVoteError):
        await _submit(factory, ids, "conflict-key", candidate_key="candidate_b")
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 1


@pytest.mark.asyncio
async def test_simultaneous_votes_in_different_constituencies_both_commit(postgres_sessions):
    factory, _, _ = postgres_sessions
    first = await _make_dataset(factory, "North")
    second = await _make_dataset(factory, "South", election_id=first["election"])

    results = await asyncio.gather(
        _submit(factory, first, "north-vote"),
        _submit(factory, second, "south-vote"),
    )
    assert all(result["status"] == "COMMITTED" for result in results)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 2
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 2


@pytest.mark.asyncio
async def test_vote_waiting_for_election_close_is_rejected(postgres_sessions):
    factory, engine, _ = postgres_sessions
    ids = await _make_dataset(factory)
    close_locked = asyncio.Event()
    vote_lock_query = asyncio.Event()
    close_connection = None

    def observe_lock(connection, cursor, statement, parameters, context, executemany):
        nonlocal close_connection
        normalized = statement.lower()
        if "from elections" in normalized and ("for update" in normalized or "for share" in normalized):
            if close_connection is None:
                close_connection = connection
            elif connection is not close_connection:
                vote_lock_query.set()

    event.listen(engine.sync_engine, "before_cursor_execute", observe_lock)

    async def close_election():
        async with factory() as session:
            actor = await session.get(User, ids["user"])
            original_commit = session.commit

            async def delay_close_until_vote_waits():
                close_locked.set()
                await vote_lock_query.wait()
                await original_commit()

            session.commit = delay_close_until_vote_waits
            await ElectionService(
                session=session,
                election_repo=ElectionRepository(session),
            ).transition_status(ids["election"], ElectionStatus.CLOSED.value, actor=actor)

    close_task = asyncio.create_task(close_election())
    try:
        await close_locked.wait()
        vote_task = asyncio.create_task(_submit(factory, ids, "race-election-close"))
        await vote_lock_query.wait()
        await close_task
        with pytest.raises(ElectionNotActiveError):
            await vote_task
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe_lock)

    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 0


@pytest.mark.asyncio
async def test_outbox_claims_are_disjoint_between_processors(postgres_sessions):
    factory, _, _ = postgres_sessions
    async with factory() as setup:
        setup.add_all(
            [
                OutboxEvent(
                    aggregate_type="voting_record",
                    aggregate_id=uuid.uuid4(),
                    event_type="test.event",
                    payload="{}",
                    status="PENDING",
                )
                for _ in range(2)
            ]
        )
        await setup.commit()

    async def claim_one():
        async with factory() as session:
            events = await OutboxEventRepository(session).claim_pending(limit=1)
            await session.commit()
            return {event.id for event in events}

    claimed_a, claimed_b = await asyncio.gather(claim_one(), claim_one())
    assert len(claimed_a) == len(claimed_b) == 1
    assert claimed_a.isdisjoint(claimed_b)


@pytest.mark.asyncio
async def test_transaction_failure_leaves_no_partial_ballot_or_outbox(postgres_sessions):
    factory, engine, _ = postgres_sessions
    ids = await _make_dataset(factory)

    def fail_outbox_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("insert into outbox_events"):
            raise RuntimeError("injected outbox persistence failure")

    event.listen(engine.sync_engine, "before_cursor_execute", fail_outbox_insert)
    try:
        async with factory() as session:
            with pytest.raises(RuntimeError, match="injected outbox"):
                await _voting_service(session).submit_vote(
                    voter_id=ids["voter"],
                    candidate_id=ids["candidate_a"],
                    booth_id=ids["booth"],
                    election_id=ids["election"],
                    idempotency_key="rollback-test",
                )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", fail_outbox_insert)

    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 0
        assert await session.scalar(select(func.count()).select_from(BallotSelection)) == 0
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 0


@pytest.mark.asyncio
async def test_database_disconnect_during_commit_leaves_no_partial_ballot(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)

    async with factory() as session:
        original_commit = session.commit

        async def disconnect_then_commit():
            connection = await session.connection()
            await connection.invalidate()
            await original_commit()

        session.commit = disconnect_then_commit
        with pytest.raises(SQLAlchemyError):
            await _voting_service(session).submit_vote(
                voter_id=ids["voter"],
                candidate_id=ids["candidate_a"],
                booth_id=ids["booth"],
                election_id=ids["election"],
                idempotency_key="disconnect-test",
            )

    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 0
        assert await session.scalar(select(func.count()).select_from(BallotSelection)) == 0
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 0


@pytest.mark.asyncio
async def test_abandoned_outbox_claim_is_recovered_after_worker_crash(postgres_sessions):
    factory, _, _ = postgres_sessions
    event_id = uuid.uuid4()
    async with factory() as session:
        session.add(
            OutboxEvent(
                id=event_id,
                aggregate_type="voting_record",
                aggregate_id=uuid.uuid4(),
                event_type="test.crash-recovery",
                payload="{}",
                status="PROCESSING",
                attempts=1,
                locked_until=datetime(2000, 1, 1, tzinfo=timezone.utc),
            )
        )
        await session.commit()

    async with factory() as session:
        reclaimed = await OutboxEventRepository(session).claim_pending(limit=10)
        await session.commit()

    assert [event.id for event in reclaimed] == [event_id]
    assert reclaimed[0].attempts == 2
    assert reclaimed[0].status == "PROCESSING"


@pytest.mark.asyncio
async def test_reconciler_creates_redacted_event_for_committed_vote(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    record = VotingRecord(
        id=uuid.uuid4(),
        request_id=uuid.uuid4(),
        election_id=ids["election"],
        idempotency_key="legacy-committed-record",
        status="COMMITTED",
        voter_id=ids["voter"],
        candidate_id=ids["candidate_a"],
        booth_id=ids["booth"],
        polling_booth_id=ids["booth"],
    )
    async with factory() as session:
        session.add(record)
        await session.commit()

    class FakeArq:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.jobs.append((name, args, kwargs))
            return object()

    arq_pool = FakeArq()
    async with factory() as session:
        from app.services.outbox_processor_service import OutboxProcessorService

        processor = OutboxProcessorService(session, arq_pool=arq_pool)
        assert await processor.drain_pending() == 1
        outbox = await session.scalar(select(OutboxEvent))
        assert outbox.status == "PROCESSING"
        assert outbox.aggregate_id == record.id
        assert "voter_id" not in outbox.payload
        assert "candidate_id" not in outbox.payload
    assert arq_pool.jobs[0][0] == "process_outbox_event"


@pytest.mark.asyncio
async def test_vote_waiting_for_booth_close_is_rejected(postgres_sessions):
    factory, engine, _ = postgres_sessions
    ids = await _make_dataset(factory)
    close_locked = asyncio.Event()
    vote_lock_query = asyncio.Event()
    close_connection = None

    def observe_lock(connection, cursor, statement, parameters, context, executemany):
        nonlocal close_connection
        normalized = statement.lower()
        if "from polling_booths" in normalized and "for update" in normalized:
            if close_connection is None:
                close_connection = connection
            elif connection is not close_connection:
                vote_lock_query.set()

    event.listen(engine.sync_engine, "before_cursor_execute", observe_lock)

    async def hold_booth_lock():
        async with factory() as session:
            async with session.begin():
                booth = await session.scalar(
                    select(PollingBooth).where(PollingBooth.id == ids["booth"]).with_for_update()
                )
                booth.status = "CLOSED"
                close_locked.set()
                await vote_lock_query.wait()

    close_task = asyncio.create_task(hold_booth_lock())
    try:
        await close_locked.wait()
        vote_task = asyncio.create_task(_submit(factory, ids, "race-booth-close"))
        await vote_lock_query.wait()
        await close_task
        with pytest.raises(BoothClosedError):
            await vote_task
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe_lock)

    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 0


@pytest.mark.asyncio
async def test_booth_status_service_commits_status_change(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    async with factory() as session:
        actor = await session.get(User, ids["user"])
        service = PollingBoothService(
            session=session,
            booth_repo=PollingBoothRepository(session),
            constituency_repo=ConstituencyRepository(session),
        )
        booth = await service.set_status_for_voting(ids["booth"], "CLOSED", actor=actor)
        assert booth.status == "CLOSED"


@pytest.mark.asyncio
async def test_real_redis_connection_failure_preserves_committed_vote(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    await _submit(factory, ids, "redis-outage")

    with socket.socket() as unused_socket:
        unused_socket.bind(("127.0.0.1", 0))
        unavailable_port = unused_socket.getsockname()[1]

    redis_pool = ArqRedis(
        pool_or_conn=ConnectionPool(
            host="127.0.0.1",
            port=unavailable_port,
            socket_connect_timeout=1,
        )
    )
    try:
        async with factory() as session:
            processor = OutboxProcessorService(session=session, arq_pool=redis_pool)
            assert await processor.drain_pending() == 0
    finally:
        await redis_pool.aclose()

    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(VotingRecord)) == 1
        assert await session.scalar(select(func.count()).select_from(BallotSelection)) == 1
        outbox = await session.scalar(select(OutboxEvent))
        assert outbox.status == "RETRY"
        assert outbox.attempts == 1
        assert outbox.locked_until is None


@pytest.mark.asyncio
async def test_audit_appends_serialize_and_deleted_entries_are_detected(postgres_sessions):
    _, _, schema_name = postgres_sessions
    sync_url = POSTGRES_URL.replace("+asyncpg", "+psycopg")
    sync_engine = create_engine(
        sync_url,
        connect_args={"options": f"-csearch_path={schema_name}"},
    )
    sync_sessions = sessionmaker(sync_engine)
    try:
        with sync_sessions() as session:
            state=session.get(AuditChainState,1)
            assert state is not None and state.next_sequence==1 and state.latest_hash is None

        def append_entry(index):
            with sync_sessions() as session:
                repository = AuditLogRepository(session)
                repository.create_audit_log(
                    "CONCURRENT_TEST",
                    None,
                    None,
                    "success",
                    f"127.0.0.{index + 1}",
                )
                session.commit()

        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(append_entry, range(8)))

        with sync_sessions() as session:
            repository = AuditLogRepository(session)
            assert repository.verify_chain() == {
                "valid": True,
                "entries_checked": 8,
                "error": None,
            }
            last_entry = session.scalar(select(AuditLog).where(AuditLog.sequence_number == 8))
            session.delete(last_entry)
            session.commit()
            assert repository.verify_chain()["error"] == "checkpoint_mismatch"
    finally:
        sync_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize('vote_first', [True, False], ids=['vote-lock-first', 'suspension-lock-first'])
@pytest.mark.parametrize("round_index", range(20))
async def test_voter_suspension_serializes_with_ballot(postgres_sessions, monkeypatch, vote_first, round_index):
    from app.services.voter_service import VoterService
    from app.utils.exceptions import VoterNotEligibleError

    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    first_locked = asyncio.Event()
    second_entered = asyncio.Event()
    release = asyncio.Event()
    original_ballot = VoterRepository.get_by_id_for_ballot
    original_update = VoterRepository.get_by_id_for_update

    async def ballot(repository, voter_id):
        if not vote_first:
            second_entered.set()
        voter = await original_ballot(repository, voter_id)
        if vote_first:
            first_locked.set()
            await release.wait()
        return voter

    async def update(repository, voter_id):
        if vote_first:
            second_entered.set()
        voter = await original_update(repository, voter_id)
        if not vote_first:
            first_locked.set()
            await release.wait()
        return voter

    monkeypatch.setattr(VoterRepository, 'get_by_id_for_ballot', ballot)
    monkeypatch.setattr(VoterRepository, 'get_by_id_for_update', update)

    async def suspend():
        async with factory() as session:
            actor = await session.get(User, ids['user'])
            service = VoterService(session, VoterRepository(session), ConstituencyRepository(session))
            return (await service.update_voter_status(ids['voter'], 'suspended', actor)).status

    async def vote():
        return await _submit(factory, ids, 'suspension-race-key')

    tasks = []
    try:
        first = asyncio.create_task(vote() if vote_first else suspend())
        tasks.append(first)
        await asyncio.wait_for(first_locked.wait(), timeout=5)
        second = asyncio.create_task(suspend() if vote_first else vote())
        tasks.append(second)
        await asyncio.wait_for(second_entered.wait(), timeout=5)
        await asyncio.sleep(0.3)
        assert not second.done(), 'Competing transaction bypassed the voter row lock'
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=10)
        if vote_first:
            assert isinstance(results[0], dict) and results[0]['status'] == 'COMMITTED'
            assert results[1] == 'suspended'
        else:
            assert results[0] == 'suspended'
            assert isinstance(results[1], VoterNotEligibleError)
    finally:
        release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    async with factory() as session:
        assert (await session.get(Voter, ids['voter'])).status == 'suspended'
        for model in (VotingRecord, BallotSelection, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(model)) == int(vote_first)


@pytest.mark.asyncio
@pytest.mark.parametrize("round_index", range(20))
async def test_candidate_limit_under_30_concurrent_registrations(postgres_sessions, round_index):
    from types import SimpleNamespace

    from app.schemas.domain import CandidateCreate
    from app.services.candidate_service import CandidateService
    from app.utils.exceptions import MaxCandidatesReachedError

    factory, _, _ = postgres_sessions
    district = uuid.uuid4()
    actor_id=uuid.uuid4()
    async with factory() as session:
        session.add(User(id=actor_id,username='candidate-fixture-'+actor_id.hex,role='Admin',is_active=True))
        session.add(Constituency(id=district, name='Candidate limit fixture', region='Synthetic'))
        await session.commit()

    async def register(index):
        async with factory() as session:
            service = CandidateService(session, CandidateRepository(session), ConstituencyRepository(session))
            payload = CandidateCreate(national_id=f'SYN-{index:03d}', full_name=f'Synthetic {index}',
                                      party='Synthetic', constituency_id=district)
            return await service.register_candidate(payload, actor=SimpleNamespace(role='ADMIN',id=actor_id))

    outcomes = await asyncio.wait_for(asyncio.gather(*(register(i) for i in range(30)), return_exceptions=True), timeout=45)
    assert sum(isinstance(result, Candidate) for result in outcomes) == 20
    assert sum(isinstance(result, MaxCandidatesReachedError) for result in outcomes) == 10
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Candidate).where(Candidate.constituency_id == district)) == 20

@pytest.mark.asyncio
async def test_same_key_independent_between_voters(postgres_sessions):
    factory, _, _ = postgres_sessions
    first = await _make_dataset(factory, "Scoped first")
    second = await _make_dataset(factory, "Scoped second", election_id=first["election"])
    results = await asyncio.wait_for(asyncio.gather(
        _submit(factory, first, "shared-opaque-key"),
        _submit(factory, second, "shared-opaque-key"),
    ), timeout=20)
    assert len({r["transaction_id"] for r in results}) == 2
    assert all(not r["replayed"] for r in results)
    for ids, accepted in zip((first, second), results):
        replay = await _submit(factory, ids, "shared-opaque-key")
        assert replay["replayed"] and replay["transaction_id"] == accepted["transaction_id"]
    async with factory() as session:
        for model in (VotingRecord, BallotSelection, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(model)) == 2


@pytest.mark.asyncio
async def test_lost_response_after_commit_replays_original(postgres_sessions):
    factory, _, _ = postgres_sessions
    ids = await _make_dataset(factory)
    async with factory() as session:
        original_commit = session.commit

        async def committed_but_response_lost():
            await original_commit()
            raise ConnectionError("Synthetic lost response after commit")

        session.commit = committed_but_response_lost
        with pytest.raises(ConnectionError, match="Synthetic lost response"):
            await _voting_service(session).submit_vote(
                voter_id=ids["voter"], candidate_id=ids["candidate_a"], booth_id=ids["booth"],
                election_id=ids["election"], idempotency_key="lost-response-key",
            )
    replay = await _submit(factory, ids, "lost-response-key")
    assert replay["replayed"]
    async with factory() as session:
        record = (await session.execute(select(VotingRecord))).scalar_one()
        assert replay["transaction_id"] == str(record.id)
        for model in (VotingRecord, BallotSelection, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("round_index", range(20))
async def test_fifty_concurrent_voter_suspension_pairs(postgres_sessions, monkeypatch, round_index):
    """Fifty independent synthetic request pairs, released together, per repetition.

    Connection pool limits DB concurrency; all 100 coroutines contend concurrently.
    Observe actual row-lock acquisition, not wall-clock response order.
    """
    from collections import defaultdict
    from app.services.voter_service import VoterService
    from app.utils.exceptions import VoterNotEligibleError

    factory, _, _ = postgres_sessions
    datasets = []
    for i in range(50):
        datasets.append(await _make_dataset(factory, f"Stress {round_index}-{i}",
                                           election_id=datasets[0]["election"] if datasets else None))
    ids_set = {d["voter"] for d in datasets}
    ordering = defaultdict(list)
    original_ballot = VoterRepository.get_by_id_for_ballot
    original_update = VoterRepository.get_by_id_for_update

    async def ballot_lock(repository, voter_id):
        voter = await original_ballot(repository, voter_id)
        if voter_id in ids_set:
            ordering[voter_id].append(("vote", voter.status))
        return voter

    async def update_lock(repository, voter_id):
        voter = await original_update(repository, voter_id)
        if voter_id in ids_set:
            ordering[voter_id].append(("suspend", voter.status))
        return voter

    monkeypatch.setattr(VoterRepository, "get_by_id_for_ballot", ballot_lock)
    monkeypatch.setattr(VoterRepository, "get_by_id_for_update", update_lock)
    release = asyncio.Event()
    ready = asyncio.Barrier(101)

    async def vote(ids):
        await ready.wait()
        await release.wait()
        return await _submit(factory, ids, f"stress-{round_index}-{ids['voter']}")

    async def suspend(ids):
        await ready.wait()
        await release.wait()
        async with factory() as session:
            actor = await session.get(User, ids["user"])
            service = VoterService(session, VoterRepository(session), ConstituencyRepository(session))
            return (await service.update_voter_status(ids["voter"], "suspended", actor)).status

    tasks = []
    try:
        # Alternate task submission order to avoid privileging a single scheduling pattern.
        for i, ids in enumerate(datasets):
            if (i + round_index) % 2:
                suspended = asyncio.create_task(suspend(ids))
                accepted = asyncio.create_task(vote(ids))
            else:
                accepted = asyncio.create_task(vote(ids))
                suspended = asyncio.create_task(suspend(ids))
            tasks.extend((accepted, suspended))
        await asyncio.wait_for(ready.wait(), timeout=15)
        release.set()
        outcomes = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=90)
    finally:
        release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    committed = set()
    for i, ids in enumerate(datasets):
        vote_result, suspension_result = outcomes[2*i:2*i+2]
        assert suspension_result == "suspended", repr(suspension_result)
        observed = ordering[ids["voter"]]
        if len(observed) != 2:
            # Do not hide the exception that occurred before voter lock acquisition.
            # SQLSTATE 55P03 denotes lock-not-available; 40P01 denotes deadlock.
            pending = [vote_result]
            seen = set()
            exception_types = []
            sqlstates = []
            while pending:
                exc = pending.pop()
                if not isinstance(exc, BaseException) or id(exc) in seen:
                    continue
                seen.add(id(exc))
                exception_types.append(type(exc).__name__)
                for attr in ("sqlstate", "pgcode"):
                    state = getattr(exc, attr, None)
                    if state and str(state) not in sqlstates:
                        sqlstates.append(str(state))
                pending.extend(getattr(exc, attr, None) for attr in ("orig", "__cause__", "__context__"))
            pytest.fail(f"Missing voter-lock observation: round={round_index}, pair={i}, "
                        f"observed={observed}, vote_result_type={type(vote_result).__name__}, "
                        f"exception_types={exception_types}, sqlstates={sqlstates}")
        assert len(observed) == 2, observed
        if observed[0][0] == "vote":
            assert observed == [("vote", "active"), ("suspend", "active")]
            assert isinstance(vote_result, dict) and vote_result["status"] == "COMMITTED", repr(vote_result)
            committed.add(ids["voter"])
        else:
            assert observed == [("suspend", "active"), ("vote", "suspended")]
            assert isinstance(vote_result, VoterNotEligibleError), repr(vote_result)

    async with factory() as session:
        records = (await session.execute(select(VotingRecord))).scalars().all()
        assert {r.voter_id for r in records} == committed
        assert len(records) == len(committed)
        record_ids = {r.id for r in records}
        selections = (await session.execute(select(BallotSelection))).scalars().all()
        events = (await session.execute(select(OutboxEvent))).scalars().all()
        assert {s.voting_record_id for s in selections} == record_ids
        assert {e.aggregate_id for e in events} == record_ids
        assert len(selections) == len(events) == len(record_ids)
        voters = (await session.execute(select(Voter))).scalars().all()
        assert len(voters) == 50 and all(v.status == "suspended" for v in voters)
        # The 50 successful suspensions must all have real M09 audit evidence.
        audit_rows = (await session.execute(select(AuditLog).order_by(AuditLog.sequence_number))).scalars().all()
        assert len(audit_rows) == 50
        assert {row.target_id for row in audit_rows} == ids_set
        assert all(row.event_type == 'VOTER_STATUS_CHANGED' and row.outcome == 'success'
                   and row.hash_version == 2 and row.details == '{}' for row in audit_rows)
        assert (await AuditLogRepository(session).verify_chain_async())['valid']

@pytest.mark.asyncio
async def test_database_clock_lease_expiry_and_stale_attempt(postgres_sessions):
    from app.repositories.outbox_event_repository import database_now

    factory, _, _ = postgres_sessions
    async with factory() as session:
        event = OutboxEvent(aggregate_id=uuid.uuid4(), event_type="test.db.clock", payload="{}")
        session.add(event)
        await session.commit()
        event_id = event.id
        repo = OutboxEventRepository(session)
        now = await database_now(session)
        claims = await repo.claim_pending(lease_seconds=1)
        assert len(claims) == 1 and claims[0].attempts == 1
        assert claims[0].locked_until >= now
        await session.commit()
    async with factory() as session:
        assert not await OutboxEventRepository(session).claim_pending()
        await session.commit()
    await asyncio.sleep(1.5)
    async with factory() as session:
        repo = OutboxEventRepository(session)
        claims = await repo.claim_pending()
        assert len(claims) == 1 and claims[0].id == event_id and claims[0].attempts == 2
        await session.commit()
        assert await repo.acknowledge_claim(event_id, 0, 1) == "STALE"
        assert not await repo.mark_retry(event_id, 0, 1)
        assert await repo.acknowledge_claim(event_id, 0, 2) == "PROCESSED"
        await session.commit()
