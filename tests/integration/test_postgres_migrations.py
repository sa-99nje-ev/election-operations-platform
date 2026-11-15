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
        assert revision == "7ac418d92e61"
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
