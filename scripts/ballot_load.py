"""Isolated PostgreSQL 17 ballot load test. Set ELECTION_LOAD_TEST=true."""
from app.models.election_candidate import ElectionCandidate

import argparse
import asyncio
import collections
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def command(args, env, **kwargs):
    return subprocess.run(args, env=env, cwd=ROOT, check=True, **kwargs)


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    x = (len(values) - 1) * p
    i = int(x)
    return round(1000 * (values[i] + (values[min(i + 1, len(values) - 1)] - values[i]) * (x - i)), 2)


async def workloads(admin_url, cluster, port, marker, args):
    import httpx
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.main import app
    from app.database import engine, ballot_engine
    from app.core.security import get_password_hash
    from app.models.user import User
    from app.models.voter import Voter
    from app.models.candidate import Candidate
    from app.models.constituency import Constituency
    from app.models.election import Election
    from app.models.polling_booth import PollingBooth

    admin = create_async_engine(admin_url, pool_size=2, max_overflow=0)
    factory = async_sessionmaker(admin, expire_on_commit=False)

    async def isolation():
        async with admin.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT current_database(), current_setting('data_directory'), "
                        "current_setting('port'), marker FROM load_run_marker"
                    )
                )
            ).one()
        if (
            row[0] != "election_isolated_load"
            or Path(row[1]).resolve() != cluster.resolve()
            or int(row[2]) != port
            or row[3] != marker
        ):
            raise RuntimeError("Isolation check failed")

    async def seed(count, label):
        await isolation()
        ids = {n: uuid.uuid4() for n in ("district", "candidate", "booth", "election", "owner")}
        password = secrets.token_urlsafe(24)
        hashed = get_password_hash(password)
        identities = []
        async with factory() as session:
            session.add(
                User(
                    id=ids["owner"],
                    username="owner_" + uuid.uuid4().hex,
                    password_hash=hashed,
                    hashed_password=hashed,
                    role="ADMIN",
                    is_active=True,
                )
            )
            await session.flush()
            session.add(Constituency(id=ids["district"], name="synthetic_" + uuid.uuid4().hex, region="synthetic"))
            await session.flush()
            session.add_all(
                [
                    Election(id=ids["election"], name="synthetic_" + label + "_" + marker, status="OPEN"),
                    Candidate(
                        id=ids["candidate"],
                        national_id="c_" + uuid.uuid4().hex,
                        full_name="Synthetic Candidate",
                        party="Synthetic",
                        constituency_id=ids["district"],
                        user_id=ids["owner"],
                    ),
                    PollingBooth(
                        id=ids["booth"],
                        booth_code="B" + uuid.uuid4().hex[:12],
                        location="Synthetic",
                        capacity=count + 10,
                        constituency_id=ids["district"],
                        status="OPEN",
                    ),
                ]
            )
            for _ in range(count):
                user_id, voter_id = uuid.uuid4(), uuid.uuid4()
                username = "u_" + user_id.hex
                session.add(
                    User(
                        id=user_id,
                        username=username,
                        password_hash=hashed,
                        hashed_password=hashed,
                        role="VOTER",
                        is_active=True,
                    )
                )
                identities.append((username, voter_id, user_id))
            await session.flush()
            for _, voter_id, user_id in identities:
                session.add(
                    Voter(
                        id=voter_id,
                        national_id="v_" + voter_id.hex,
                        full_name="Synthetic Voter",
                        dob=date(1990, 1, 1),
                        constituency_id=ids["district"],
                        user_id=user_id,
                        status="active",
                    )
                )
            await session.flush()
            session.add(ElectionCandidate(election_id=ids["election"],candidate_id=ids["candidate"],constituency_id=ids["district"],status="REGISTERED"))
            await session.commit()
        return ids, identities, password

    async def verify(election, accepted):
        await isolation()
        async with admin.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT v.id, v.voter_id, v.status, "
                        "(SELECT count(*) FROM ballot_selections s WHERE s.voting_record_id=v.id), "
                        "(SELECT count(*) FROM outbox_events o WHERE o.aggregate_id=v.id AND o.event_type='vote.accepted') "
                        "FROM voting_records v WHERE v.election_id=:e"
                    ),
                    {"e": election},
                )
            ).all()
        if (
            {str(r[0]) for r in rows} != accepted
            or len(rows) != len({r[1] for r in rows})
            or any(r[2] != "COMMITTED" or r[3] != 1 or r[4] != 1 for r in rows)
        ):
            raise RuntimeError(f"Integrity failure: accepted={len(accepted)} persisted={len(rows)}")
        return len(rows)

    async def run(label, count, stages):
        ids, identities, password = await seed(count, label)
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://load.test",
            timeout=args.request_timeout,
            limits=httpx.Limits(max_connections=args.max_concurrency),
        ) as client:
            auth_start = time.perf_counter()
            tokens = []
            for username, voter_id, _ in identities:
                response = await asyncio.wait_for(
                    client.post("/auth/login", data={"username": username, "password": password}),
                    timeout=args.request_timeout,
                )
                if response.status_code != 200:
                    raise RuntimeError(f"Authentication failed: HTTP {response.status_code}")
                tokens.append((voter_id, response.json()["access_token"]))
            auth_seconds = time.perf_counter() - auth_start
            accepted, latencies, failures = set(), [], collections.Counter()
            elapsed_total, attempted, offset = 0.0, 0, 0
            first = None
            for concurrency, size in stages:
                await isolation()
                batch = tokens[offset : offset + size]
                offset += size
                semaphore = asyncio.Semaphore(concurrency)

                async def vote(item):
                    voter_id, token = item
                    payload = {
                        "voter_id": str(voter_id),
                        "candidate_id": str(ids["candidate"]),
                        "booth_id": str(ids["booth"]),
                        "election_id": str(ids["election"]),
                        "idempotency_key": uuid.uuid4().hex,
                    }
                    async with semaphore:
                        start = time.perf_counter()
                        try:
                            response = await asyncio.wait_for(
                                client.post("/vote/cast", json=payload, headers={"Authorization": "Bearer " + token}),
                                timeout=args.request_timeout,
                            )
                            elapsed = time.perf_counter() - start
                            if response.status_code != 200:
                                return payload, token, elapsed, None, f"HTTP_{response.status_code}"
                            data = response.json()
                            if data.get("status") != "COMMITTED" or data.get("replayed"):
                                return payload, token, elapsed, None, "invalid_response"
                            return payload, token, elapsed, data, None
                        except Exception as exc:
                            return payload, token, time.perf_counter() - start, None, type(exc).__name__

                start = time.perf_counter()
                results = await asyncio.wait_for(
                    asyncio.gather(*(vote(item) for item in batch)), timeout=args.stage_timeout
                )
                duration = time.perf_counter() - start
                elapsed_total += duration
                attempted += len(batch)
                for payload, token, elapsed, data, error in results:
                    if error:
                        failures[error] += 1
                    else:
                        latencies.append(elapsed)
                        accepted.add(data["transaction_id"])
                        if first is None:
                            first = (payload, token, data)
                persisted = await verify(ids["election"], accepted)
                stage_times = [r[2] for r in results if r[3]]
                print(
                    json.dumps(
                        {
                            "workload": label,
                            "stage_concurrency": concurrency,
                            "attempted": len(batch),
                            "committed": len(stage_times),
                            "seconds": round(duration, 2),
                            "p95_ms": percentile(stage_times, 0.95),
                            "p99_ms": percentile(stage_times, 0.99),
                            "failures": dict(failures),
                            "persisted": persisted,
                        }
                    ),
                    flush=True,
                )
                if failures or len(accepted) != attempted:
                    raise RuntimeError("Stopped after request failure or integrity mismatch")
            payload, token, original = first
            replay = await asyncio.wait_for(
                client.post("/vote/cast", json=payload, headers={"Authorization": "Bearer " + token}),
                timeout=args.request_timeout,
            )
            if (
                replay.status_code != 200
                or not replay.json().get("replayed")
                or replay.json().get("transaction_id") != original["transaction_id"]
            ):
                raise RuntimeError("Idempotent replay failed")
            persisted = await verify(ids["election"], accepted)
            print(
                json.dumps(
                    {
                        "workload": label,
                        "attempted": attempted,
                        "committed": persisted,
                        "p50_ms": percentile(latencies, 0.5),
                        "p95_ms": percentile(latencies, 0.95),
                        "p99_ms": percentile(latencies, 0.99),
                        "ballots_per_second": round(persisted / elapsed_total, 2),
                        "ballot_seconds": round(elapsed_total, 2),
                        "authentication_seconds": round(auth_seconds, 2),
                        "failures": dict(failures),
                        "replay": "passed",
                        "integrity": "passed",
                    }
                ),
                flush=True,
            )

    try:
        await run("smoke", 2, [(min(2, args.max_concurrency), 2)])
        if not args.smoke_only:
            await run("100", 100, [(min(25, args.max_concurrency), 100)])
            await run(
                "1000",
                1000,
                [
                    (min(c, args.max_concurrency), n)
                    for c, n in [(10, 150), (25, 150), (50, 150), (100, 150), (250, 400)]
                ],
            )
    finally:
        await admin.dispose()
        await engine.dispose()
        if ballot_engine is not engine:
            await ballot_engine.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke-only", action="store_true")
    parser.add_argument("--max-concurrency", type=int, default=250)
    parser.add_argument("--request-timeout", type=float, default=60)
    parser.add_argument("--stage-timeout", type=float, default=600)
    parser.add_argument("--total-timeout", type=float, default=1800)
    args = parser.parse_args()
    if os.getenv("ELECTION_LOAD_TEST") != "true":
        raise RuntimeError("Set ELECTION_LOAD_TEST=true to authorize isolated workloads")
    if not (
        1 <= args.max_concurrency <= 250
        and 0 < args.request_timeout <= 120
        and 0 < args.stage_timeout <= 900
        and 0 < args.total_timeout <= 3600
    ):
        raise RuntimeError("Unsafe workload bounds")
    bins = [shutil.which(n) for n in ("initdb", "pg_ctl", "createdb", "psql")]
    if not all(bins):
        raise RuntimeError("PostgreSQL binaries unavailable")
    initdb, pg_ctl, createdb, psql = bins
    version = subprocess.run([initdb, "--version"], check=True, capture_output=True, text=True).stdout
    if not version.strip().split()[-1].startswith("17."):
        raise RuntimeError("PostgreSQL 17 required")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    root = Path(tempfile.mkdtemp(prefix="election-load-owned-")).resolve()
    cluster = root / "cluster"
    marker, password = uuid.uuid4().hex, secrets.token_urlsafe(24)
    passfile = root / "password"
    passfile.write_text(password, encoding="ascii")
    env = os.environ.copy()
    for key in (
        "DATABASE_URL",
        "BALLOT_DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "MIGRATION_TEST_SCHEMA",
        "PGHOST",
        "PGPORT",
        "PGUSER",
        "PGDATABASE",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGOPTIONS",
    ):
        env.pop(key, None)
    env.update(
        {
            "PGHOST": "127.0.0.1",
            "PGPORT": str(port),
            "PGUSER": "load_admin",
            "PGPASSWORD": password,
            "PGDATABASE": "postgres",
            "PGOPTIONS": "-c statement_timeout=30000 -c lock_timeout=15000",
            "DEBUG": "false",
            "ENVIRONMENT": "testing",
            "SECRET_KEY": secrets.token_urlsafe(32),
            "JWT_SECRET_KEY": secrets.token_urlsafe(32),
        }
    )
    started = False
    start_attempted = False
    try:
        command(
            [
                initdb,
                "-D",
                str(cluster),
                "-U",
                "load_admin",
                "-A",
                "scram-sha-256",
                "--pwfile",
                str(passfile),
                "--encoding=UTF8",
                "--no-instructions",
            ],
            env,
            stdout=subprocess.DEVNULL,
        )
        passfile.unlink()
        start_attempted = True
        command(
            [
                pg_ctl,
                "-D",
                str(cluster),
                "-l",
                str(root / "postgres.log"),
                "-o",
                f"-h 127.0.0.1 -p {port} -c statement_timeout=30000 -c lock_timeout=15000",
                "-w",
                "start",
            ],
            env,
            stdout=subprocess.DEVNULL,
        )
        started = True
        command([createdb, "election_isolated_load"], env)
        env["PGDATABASE"] = "election_isolated_load"
        for role in ("API", "BALLOT", "WORKER", "MIGRATOR", "DASHBOARD"):
            env[f"ELECTION_{role}_DB_USER"] = "load_" + role.lower()
            env[f"ELECTION_{role}_DB_PASSWORD"] = password
        command(
            [
                psql,
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-f",
                str(ROOT / "scripts/postgres/docker-entrypoint/10-bootstrap-roles.sql"),
            ],
            env,
            stdout=subprocess.DEVNULL,
        )
        base = f"127.0.0.1:{port}/election_isolated_load"
        env["DATABASE_URL"] = f"postgresql+asyncpg://load_api:{password}@{base}"
        env["BALLOT_DATABASE_URL"] = f"postgresql+asyncpg://load_ballot:{password}@{base}"
        env["MIGRATION_DATABASE_URL"] = f"postgresql+asyncpg://load_migrator:{password}@{base}"
        command([sys.executable, "-m", "alembic", "upgrade", "head"], env)
        command([sys.executable, str(ROOT / "scripts/postgres/apply_runtime_privileges.py")], env)
        command(
            [
                psql,
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                f"CREATE TABLE load_run_marker (marker text NOT NULL); INSERT INTO load_run_marker VALUES ('{marker}')",
            ],
            env,
            stdout=subprocess.DEVNULL,
        )
        env.pop("MIGRATION_DATABASE_URL", None)
        os.environ.update(env)
        os.environ.pop("MIGRATION_DATABASE_URL", None)
        os.environ.pop("MIGRATION_TEST_SCHEMA", None)
        print(
            json.dumps(
                {
                    "cluster": str(root),
                    "port": port,
                    "marker": marker,
                    "transport": "in-process ASGI; lifespan and Redis dispatcher disabled",
                }
            ),
            flush=True,
        )
        asyncio.run(
            asyncio.wait_for(
                workloads(f"postgresql+asyncpg://load_admin:{password}@{base}", cluster, port, marker, args),
                args.total_timeout,
            )
        )
    finally:
        if start_attempted and not started and not (cluster / "postmaster.pid").exists():
            print(f"Cluster startup uncertain; retained {root}", file=sys.stderr)
            return 1
        if started or (cluster / "postmaster.pid").exists():
            result = subprocess.run([pg_ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"], env=env)
            if result.returncode:
                print(f"Cluster stop failed; retained {root}", file=sys.stderr)
                return 1
        if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith("election-load-owned-"):
            raise RuntimeError(f"Unsafe cleanup target; retained {root}")
        shutil.rmtree(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
