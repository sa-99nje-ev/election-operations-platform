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
        assert revision == "a2c01b4d6e90"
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
