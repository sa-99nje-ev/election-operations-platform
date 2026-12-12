import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

POSTGRES_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="Set TEST_POSTGRES_URL to run real PostgreSQL migration tests",
)


def test_full_alembic_upgrade_in_isolated_postgres_schema(monkeypatch):
    schema_name = f"migration_test_{uuid.uuid4().hex}"
    async_url = make_url(POSTGRES_URL)
    sync_url = async_url.set(drivername="postgresql+psycopg")
    admin_engine = create_engine(sync_url)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))

    try:
        monkeypatch.setenv("DATABASE_URL", POSTGRES_URL)
        monkeypatch.setenv("MIGRATION_TEST_SCHEMA", schema_name)
        config = Config("alembic.ini")
        command.upgrade(config, "6c0d7b2a9f1d")

        with admin_engine.begin() as connection:
            connection.execute(text(f'SET search_path TO "{schema_name}"'))
            for index in range(2):
                connection.execute(
                    text(
                        "INSERT INTO audit_logs "
                        "(id, event_type, outcome, ip_address, created_at) "
                        "VALUES (:id, :event_type, 'success', '127.0.0.1', :created_at)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "event_type": f"LEGACY_{index}",
                        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=index),
                    },
                )
            aggregate_id = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO outbox_events "
                    "(id, aggregate_type, aggregate_id, event_type, payload, status, "
                    "created_at, processed_at, attempts) "
                    "VALUES (:id, 'voting_record', :aggregate_id, 'vote.accepted', "
                    ":payload, 'PROCESSED', now(), now(), 3)"
                ),
                {
                    "id": uuid.uuid4(),
                    "aggregate_id": aggregate_id,
                    "payload": '{"voter_id":"private-voter","candidate_id":"private-candidate"}',
                },
            )

        command.upgrade(config, "head")

        with admin_engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema_name}"'))
            table_names = set(inspect(connection).get_table_names())
            user_columns = {column["name"] for column in inspect(connection).get_columns("users")}
            revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            audit_rows = connection.execute(
                text("SELECT sequence_number, previous_hash, entry_hash FROM audit_logs ORDER BY sequence_number")
            ).all()
            outbox_row = connection.execute(
                text(
                    "SELECT payload, status, attempts, processed_at "
                    "FROM outbox_events WHERE event_type = 'vote.accepted'"
                )
            ).one()

        assert {
            "elections",
            "voting_records",
            "ballot_selections",
            "outbox_events",
            "audit_logs",
            "audit_chain_state",
            "audit_checkpoints",
        }.issubset(table_names)
        assert revision == "c9d06f1e2a83"
        assert "constituency_id" in user_columns
        assert [row.sequence_number for row in audit_rows] == [1, 2]
        assert audit_rows[0].previous_hash is None
        assert audit_rows[1].previous_hash == audit_rows[0].entry_hash
        assert audit_rows[0].entry_hash != audit_rows[1].entry_hash
        assert "private-voter" not in outbox_row.payload
        assert "private-candidate" not in outbox_row.payload
        assert outbox_row.status == "PENDING"
        assert outbox_row.attempts == 0
        assert outbox_row.processed_at is None
    finally:
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        admin_engine.dispose()


def test_duplicate_account_links_block_migration_without_data_loss(monkeypatch):
    schema_name = f"duplicate_link_test_{uuid.uuid4().hex}"
    sync_url = make_url(POSTGRES_URL).set(drivername="postgresql+psycopg")
    engine = create_engine(sync_url)
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
    try:
        monkeypatch.setenv("DATABASE_URL", POSTGRES_URL)
        monkeypatch.setenv("MIGRATION_TEST_SCHEMA", schema_name)
        config = Config("alembic.ini")
        command.upgrade(config, "fb9a3e4c1d72")
        user_id, district_id = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(text(f'SET search_path TO "{schema_name}"'))
            connection.execute(
                text("INSERT INTO users (id, username, role, is_active) VALUES (:id, 'synthetic', 'VOTER', true)"),
                {"id": user_id},
            )
            connection.execute(
                text("INSERT INTO constituencies (id, name, region) VALUES (:id, 'synthetic', 'test')"),
                {"id": district_id},
            )
            for index in range(2):
                connection.execute(
                    text(
                        "INSERT INTO voters (id, national_id, full_name, dob, constituency_id, user_id, status) "
                        "VALUES (:id, :national_id, 'Synthetic', '1990-01-01', :district, :user_id, 'active')"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "national_id": f"synthetic-{index}",
                        "district": district_id,
                        "user_id": user_id,
                    },
                )
        with pytest.raises(RuntimeError, match="existing duplicate links require review"):
            command.upgrade(config, "head")
        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema_name}"'))
            assert connection.execute(text("SELECT count(*) FROM voters")).scalar_one() == 2
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "fb9a3e4c1d72"
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        engine.dispose()


def test_voter_lock_marker_upgrade_downgrade_roundtrip(monkeypatch):
    schema_name = f'voter_lock_test_{uuid.uuid4().hex}'
    engine = create_engine(make_url(POSTGRES_URL).set(drivername='postgresql+psycopg'))
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
    try:
        monkeypatch.setenv('DATABASE_URL', POSTGRES_URL)
        monkeypatch.setenv('MIGRATION_DATABASE_URL', POSTGRES_URL)
        monkeypatch.setenv('MIGRATION_TEST_SCHEMA', schema_name)
        config = Config('alembic.ini')
        command.upgrade(config, '7ac418d92e61')
        for revision, present in [('a2c01b4d6e90', True), ('7ac418d92e61', False), ('a2c01b4d6e90', True)]:
            if present:
                command.upgrade(config, revision)
            else:
                command.downgrade(config, revision)
            with engine.connect() as connection:
                connection.execute(text(f'SET search_path TO "{schema_name}"'))
                names = {c['name'] for c in inspect(connection).get_columns('voters')}
                assert ('ballot_lock_marker' in names) is present
                checks = {c['name'] for c in inspect(connection).get_check_constraints('voters')}
                assert ('ck_voters_ballot_lock_marker_zero' in checks) is present
                assert connection.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == revision
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        engine.dispose()

from contextlib import contextmanager  # noqa: E402


@contextmanager
def phase2b_schema(monkeypatch):
    schema = f'phase2b_{uuid.uuid4().hex}'
    engine = create_engine(make_url(POSTGRES_URL).set(drivername='postgresql+psycopg'))
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        monkeypatch.setenv('DATABASE_URL', POSTGRES_URL)
        monkeypatch.setenv('MIGRATION_DATABASE_URL', POSTGRES_URL)
        monkeypatch.setenv('MIGRATION_TEST_SCHEMA', schema)
        config = Config('alembic.ini')
        command.upgrade(config, 'a2c01b4d6e90')
        yield engine, schema, config
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def _phase2b_seed(engine, schema, null_election=False, second=False, canonical=False):
    ids = {k: uuid.uuid4() for k in ('district', 'voter', 'candidate', 'booth', 'election', 'user', 'vote')}
    with engine.begin() as conn:
        conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        conn.execute(text("INSERT INTO users (id, username, role, is_active) VALUES (:user, :username, :role, true)"),
                     dict(ids, username='u-'+ids['user'].hex, role='Voter' if canonical else 'VOTER'))
        conn.execute(text("INSERT INTO constituencies (id,name,region) VALUES (:district,:name,'Test')"), dict(ids, name=str(ids['district'])))
        conn.execute(text("INSERT INTO voters (id,national_id,full_name,dob,constituency_id,status) VALUES (:voter,:nid,'Synthetic','1990-01-01',:district,'active')"), dict(ids,nid=str(ids['voter'])))
        conn.execute(text("INSERT INTO candidates (id,national_id,full_name,party,constituency_id) VALUES (:candidate,:nid,'Synthetic','Test',:district)"), dict(ids,nid=str(ids['candidate'])))
        conn.execute(text("INSERT INTO polling_booths (id,booth_code,location,capacity,constituency_id,status) VALUES (:booth,:code,'Test',100,:district,'OPEN')"), dict(ids,code=ids['booth'].hex[:16]))
        conn.execute(text("INSERT INTO elections (id,name,status) VALUES (:election,:name,'OPEN')"), dict(ids,name=str(ids['election'])))
        if conn.scalar(text("SELECT to_regclass('election_candidates')")) is not None:
            conn.execute(text("INSERT INTO election_candidates(election_id,candidate_id,constituency_id,status) VALUES (:election,:candidate,:district,'REGISTERED')"),ids)
        conn.execute(text("INSERT INTO voting_records (id,voter_id,candidate_id,booth_id,polling_booth_id,election_id,idempotency_key,status) VALUES (:vote,:voter,:candidate,:booth,:booth,:election,'migration-shared-key','COMMITTED')"), dict(ids,election=None if null_election else ids['election']))
    return ids


def test_phase2b_migration_roundtrip_and_storage_constraints(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    with phase2b_schema(monkeypatch) as (engine, schema, config):
        ids = _phase2b_seed(engine, schema)
        command.upgrade(config, 'head')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text("SELECT role FROM users WHERE id=:user"), ids) == 'Voter'
            columns = {c['name']: c for c in inspect(conn).get_columns('voting_records')}
            assert not columns['election_id']['nullable'] and not columns['booth_id']['nullable']
            assert conn.scalar(text("SELECT count(*) FROM voting_records")) == 1
            names = {c['name'] for c in inspect(conn).get_unique_constraints('voting_records')}
            assert 'uq_voting_records_voter_idempotency' in names and 'uq_voting_records_idempotency_key' not in names
        for statement in (
            'UPDATE voting_records SET election_id=NULL',
            'UPDATE voting_records SET booth_id=NULL',
            'UPDATE voting_records SET polling_booth_id=NULL',
            "UPDATE voting_records SET status='UNKNOWN'",
            "UPDATE voters SET status='UNKNOWN'",
            "UPDATE users SET role='UNKNOWN'",
            "UPDATE polling_booths SET status='UNKNOWN'",
            "UPDATE elections SET status='UNKNOWN'",
            'UPDATE polling_booths SET capacity=0',
        ):
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                conn.execute(text(statement))
        command.downgrade(config, 'a2c01b4d6e90')
        command.upgrade(config, 'head')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT count(*) FROM voting_records')) == 1
            assert conn.scalar(text('SELECT version_num FROM alembic_version')) == 'c9d06f1e2a83'


def test_phase2b_invalid_legacy_data_blocks_upgrade(monkeypatch):
    with phase2b_schema(monkeypatch) as (engine, schema, config):
        _phase2b_seed(engine, schema, null_election=True)
        with pytest.raises(RuntimeError, match='Invariant preflight failed'):
            command.upgrade(config, 'head')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT count(*) FROM voting_records WHERE election_id IS NULL')) == 1
            assert conn.scalar(text('SELECT count(*) FROM voting_records')) == 1


def test_phase2b_downgrade_blocks_cross_voter_key_collisions(monkeypatch):
    with phase2b_schema(monkeypatch) as (engine, schema, config):
        _phase2b_seed(engine, schema)
        command.upgrade(config, 'head')
        _phase2b_seed(engine, schema, canonical=True)
        command.downgrade(config, 'b2c05d4e6f10')
        with pytest.raises(RuntimeError, match='Global retry-key downgrade blocked'):
            command.downgrade(config, 'a2c01b4d6e90')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT count(*) FROM voting_records')) == 2
            assert conn.scalar(text('SELECT version_num FROM alembic_version')) == 'b2c05d4e6f10'

def test_m04_generation_constraints_and_roundtrip(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    with phase2b_schema(monkeypatch) as (engine, schema, config):
        command.upgrade(config, 'c3d06e5f7a21')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("INSERT INTO outbox_events (id, aggregate_type, aggregate_id, event_type, payload, status, attempts) VALUES (:id, 'voting_record', :aggregate, 'test.m04', '{}', 'RETRY', 2)"),
                         {'id': uuid.uuid4(), 'aggregate': uuid.uuid4()})
        command.upgrade(config, 'head')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT delivery_generation FROM outbox_events')) == 1
            assert conn.scalar(text('SELECT attempts FROM outbox_events')) == 2
        for sql in ("UPDATE outbox_events SET delivery_generation=-1", "UPDATE outbox_events SET status='INVALID'"):
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                conn.execute(text(sql))
        command.downgrade(config, 'c3d06e5f7a21')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            assert conn.scalar(text('SELECT status FROM outbox_events')) == 'PENDING'
            assert 'delivery_generation' not in {c['name'] for c in inspect(conn).get_columns('outbox_events')}
        command.upgrade(config, 'head')
        with engine.begin() as conn:
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("UPDATE outbox_events SET last_dispatch_outcome='ENQUEUED'"))
        with pytest.raises(RuntimeError, match='Outbox fencing downgrade blocked'):
            command.downgrade(config, 'c3d06e5f7a21')
