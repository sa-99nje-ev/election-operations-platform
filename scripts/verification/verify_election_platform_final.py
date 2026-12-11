"""Isolated PostgreSQL + ARQ verification for the Election Operations Platform.

Run from the repository root with `uv run --no-sync python verify_election_platform_final.py --persist-env`.
Reads existing local .env credentials. Never prints them. Does not modify production data.
Creates a uniquely named test database within the Docker PostgreSQL cluster.
"""

import argparse
import asyncio
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine


EXPECTED_HEAD = "d4e07f6a8b32"
ROLES = ("API", "BALLOT", "WORKER", "DASHBOARD", "MIGRATOR", "DISPATCHER")
ROOT = Path.cwd()


def run(cmd, env=None):
    result = subprocess.run(cmd, cwd=ROOT, env=env, check=False)
    if result.returncode:
        raise RuntimeError(f"Command failed (exit {result.returncode}): {cmd[0]} {cmd[1]} ...")



def run_pytest(paths: list[str], env: dict[str, str], minimum_tests: int) -> None:
    """Reject skipped or failed tests, not merely a zero pytest exit status."""
    with tempfile.TemporaryDirectory(prefix="eop_verification_") as tempdir:
        report = Path(tempdir) / "results.xml"
        command = ["uv", "run", "--no-sync", "pytest", "-q", "-rs", f"--junitxml={report}", *paths]
        result = subprocess.run(command, cwd=ROOT, env=env, check=False)
        if result.returncode:
            raise RuntimeError(f"pytest failed with exit code {result.returncode}")
        root = ET.parse(report).getroot()
        cases = root.findall(".//testcase")
        skipped = [case for case in cases if case.find("skipped") is not None]
        failed = [case for case in cases if case.find("failure") is not None or case.find("error") is not None]
        print(f"JUNIT CHECK: {len(cases)} tests, {len(skipped)} skipped, {len(failed)} failed", flush=True)
        if len(cases) < minimum_tests or skipped or failed:
            names = [f"{case.get('classname')}::{case.get('name')}" for case in skipped[:8]]
            raise RuntimeError(f"Verification incomplete: skips={names}, tests={len(cases)}")


def psql(dbname: str, query: str):
    result = subprocess.run(
        [
            "docker", "compose", "exec", "-T", "postgres",
            "sh", "-c", 'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"',
            "sh", dbname,
        ],
        input=query,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=90,
    )
    if result.returncode:
        raise RuntimeError(f"Docker PostgreSQL admin SQL failed: {result.stderr.strip()[:700]}")


def ident(name: str) -> str:
    if not name or "\x00" in name:
        raise ValueError("Invalid PostgreSQL role identifier")
    return '"' + name.replace('"', '""') + '"'


def url_for(role_name: str, password: str, dbname: str, port: int) -> str:
    return URL.create(
        "postgresql+asyncpg",
        username=role_name,
        password=password,
        host="127.0.0.1",
        port=port,
        database=dbname,
    ).render_as_string(hide_password=False)


async def verify_connection(label: str, url: str, expected_user: str, check_revision: bool = False):
    engine = create_async_engine(url, connect_args={"timeout": 6}, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT current_user, current_database()"))).one()
            if row[0] != expected_user:
                raise RuntimeError(f"{label}: connected as unexpected user {row[0]}")
            if check_revision:
                revision = (await conn.execute(text("SELECT version_num FROM public.alembic_version"))).scalar_one()
                if revision != EXPECTED_HEAD:
                    raise RuntimeError(f"{label}: unexpected Alembic revision {revision}")
            print(f"PASS {label}: role={row[0]}, database={row[1]}" + (f", head={EXPECTED_HEAD}" if check_revision else ""), flush=True)
    finally:
        await engine.dispose()


def write_env(values: dict[str, str]):
    path = ROOT / ".env"
    before = path.read_text(encoding="utf-8-sig")
    result = before
    for key, value in values.items():
        pattern = re.compile(rf"(?m)^\s*(?:export\s+)?{re.escape(key)}\s*=.*$")
        matches = list(pattern.finditer(result))
        if len(matches) > 1:
            raise RuntimeError(f".env contains duplicate {key}; not changing configuration")
        assignment = f"{key}={value}"
        if matches:
            result = pattern.sub(lambda _: assignment, result, count=1)
        else:
            result = result.rstrip("\r\n") + "\n" + assignment + "\n"
    if result != before:
        path.write_text(result, encoding="utf-8")
    print("PASS: Local .env configured for the modern Docker PostgreSQL database (credentials hidden).", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--persist-env", action="store_true", help="Update .env URLs after every test passes")
    args = parser.parse_args()

    for filename in ("docker-compose.yml", "alembic.ini", "pytest.ini", ".env"):
        if not (ROOT / filename).is_file():
            raise SystemExit(f"STOP: Run from project root. Missing {filename}")
    if not shutil.which("docker"):
        raise SystemExit("STOP: docker command unavailable")
    if not shutil.which("psql"):
        print("WARNING: Windows psql executable not found: Testcontainers integration may skip.", flush=True)

    cfg = dotenv_values(ROOT / ".env")
    required = ["POSTGRES_BOOTSTRAP_USER", "POSTGRES_BOOTSTRAP_PASSWORD"]
    for role in ROLES:
        required += [f"ELECTION_{role}_DB_USER", f"ELECTION_{role}_DB_PASSWORD"]
    missing = [key for key in required if not cfg.get(key)]
    if missing:
        raise SystemExit("STOP: Missing .env variables: " + ", ".join(missing))
    port = int(os.getenv("POSTGRES_HOST_PORT") or cfg.get("POSTGRES_HOST_PORT") or "15432")
    if port == 5432:
        raise SystemExit("STOP: Port 5432 reaches the legacy Windows PostgreSQL. Use the modern Docker host port.")
    if not (1 <= port <= 65535):
        raise SystemExit("STOP: Invalid PostgreSQL port")

    role_urls = {
        role: url_for(cfg[f"ELECTION_{role}_DB_USER"], cfg[f"ELECTION_{role}_DB_PASSWORD"], "election_db", port)
        for role in ROLES
    }
    bootstrap_url = url_for(cfg["POSTGRES_BOOTSTRAP_USER"], cfg["POSTGRES_BOOTSTRAP_PASSWORD"], "election_db", port)

    print("\n=== PHASE 1: VERIFY MODERN POSTGRESQL ROLES (READ ONLY) ===", flush=True)
    asyncio.run(verify_connection("BOOTSTRAP", bootstrap_url, cfg["POSTGRES_BOOTSTRAP_USER"], check_revision=True))
    for role in ROLES:
        asyncio.run(verify_connection(role, role_urls[role], cfg[f"ELECTION_{role}_DB_USER"], check_revision=role == "MIGRATOR"))
    print("PASS: All seven database identities connect to the modern Docker database.", flush=True)

    test_db = "eop_verify_" + uuid.uuid4().hex[:12]
    print(f"\n=== PHASE 2: CREATE ISOLATED TEST DATABASE {test_db} ===", flush=True)
    psql("postgres", f"CREATE DATABASE {ident(test_db)};")
    print("PASS: Created a fresh disposable database; production election_db is untouched.", flush=True)
    try:
        users = ", ".join(ident(cfg[f"ELECTION_{role}_DB_USER"]) for role in ROLES)
        psql(test_db, f"""
            REVOKE CONNECT ON DATABASE {ident(test_db)} FROM PUBLIC;
            GRANT CONNECT ON DATABASE {ident(test_db)} TO {users};
            ALTER SCHEMA public OWNER TO {ident(cfg['ELECTION_MIGRATOR_DB_USER'])};
            REVOKE ALL ON SCHEMA public FROM PUBLIC;
            GRANT USAGE ON SCHEMA public TO election_api_role, election_ballot_role,
                election_selection_role, election_audit_role, election_worker_role,
                election_dashboard_role, election_dispatcher_role;
        """)
        isolated = {role: url_for(cfg[f"ELECTION_{role}_DB_USER"], cfg[f"ELECTION_{role}_DB_PASSWORD"], test_db, port) for role in ROLES}
        test_bootstrap = url_for(cfg["POSTGRES_BOOTSTRAP_USER"], cfg["POSTGRES_BOOTSTRAP_PASSWORD"], test_db, port)

        migration_env = os.environ.copy()
        migration_env.update({
            "MIGRATION_DATABASE_URL": isolated["MIGRATOR"],
            "DATABASE_URL": isolated["MIGRATOR"],
            "BALLOT_DATABASE_URL": isolated["BALLOT"],
        })
        migration_env.pop("MIGRATION_TEST_SCHEMA", None)

        print("\n=== PHASE 3: MIGRATE ISOLATED DATABASE + APPLY TEST-ONLY GRANTS ===", flush=True)
        run(["uv", "run", "--no-sync", "alembic", "upgrade", "head"], env=migration_env)
        run(["uv", "run", "--no-sync", "python", "scripts/postgres/apply_runtime_privileges.py"], env=migration_env)
        asyncio.run(verify_connection("ISOLATED MIGRATOR", isolated["MIGRATOR"], cfg["ELECTION_MIGRATOR_DB_USER"], True))

        test_env = os.environ.copy()
        test_env.update({
            "TEST_POSTGRES_URL": test_bootstrap,
            "DATABASE_URL": test_bootstrap,
            "MIGRATION_DATABASE_URL": test_bootstrap,
            "BALLOT_DATABASE_URL": isolated["BALLOT"],
            "ENVIRONMENT": "testing",
            "JWT_SECRET_KEY": secrets.token_urlsafe(32),
        })
        test_env.pop("MIGRATION_TEST_SCHEMA", None)
        for role in ROLES:
            test_env[f"TEST_POSTGRES_{role}_ROLE_URL"] = isolated[role]

        print("\n=== PHASE 4: EXECUTE THE 22 POSTGRESQL TESTS ===", flush=True)
        run_pytest([
            "tests/integration/test_postgres_vote_concurrency.py",
            "tests/integration/test_postgres_role_privileges.py",
            "tests/integration/test_postgres_migrations.py",
        ], env=test_env, minimum_tests=22)

        print("\n=== PHASE 5: REDIS/ARQ + ALL TESTS ===", flush=True)
        run_pytest([], env=test_env, minimum_tests=74)

        print("\n=== PHASE 6: HEALTH CHECKS ===", flush=True)
        run(["docker", "compose", "exec", "-T", "redis", "redis-cli", "ping"])
        worker_check = r'''
import asyncio
import os
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import text
from app.database import engine

async def main():
    async with engine.connect() as connection:
        user = await connection.scalar(text("SELECT current_user"))
        await connection.execute(text("SELECT id, status, attempts FROM outbox_events LIMIT 0"))
    pool = await create_pool(RedisSettings(host=os.getenv("REDIS_HOST", "redis"), port=int(os.getenv("REDIS_PORT", "6379"))))
    try:
        assert await pool.ping()
    finally:
        await pool.aclose()
    print("WORKER DATABASE ROLE:", user)
    print("WORKER POSTGRES + REDIS: PASS")

asyncio.run(main())
'''
        run(["docker", "compose", "exec", "-T", "worker", "python", "-c", worker_check])
        run(["docker", "compose", "ps"])

        if args.persist_env:
            write_env({
                "DATABASE_URL": role_urls["API"],
                "BALLOT_DATABASE_URL": role_urls["BALLOT"],
                "MIGRATION_DATABASE_URL": role_urls["MIGRATOR"],
            })
            persistent_env = os.environ.copy()
            persistent_env.update({
                "DATABASE_URL": role_urls["API"],
                "BALLOT_DATABASE_URL": role_urls["BALLOT"],
                "MIGRATION_DATABASE_URL": role_urls["MIGRATOR"],
            })
            print("\n=== PHASE 7: VERIFY ALEMBIC ON MODERN DEVELOPMENT DATABASE ===", flush=True)
            run(["uv", "run", "--no-sync", "alembic", "current", "-v"], env=persistent_env)

        print("\nSUCCESS: Database-role preflight, 22-test integration batch, full suite and Redis check completed.", flush=True)
        print(f"Disposable test database kept for review: {test_db}", flush=True)
        print("No changes were made to election_db data, PostgreSQL volumes or Redis queues.", flush=True)
    except Exception:
        print(f"\nTEST FAILURE: Isolated database retained for inspection: {test_db}", file=sys.stderr, flush=True)
        raise


if __name__ == "__main__":
    main()
