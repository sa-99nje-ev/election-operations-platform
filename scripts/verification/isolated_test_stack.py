"""Run the mandatory regression suite on a separate, disposable Compose project."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.isolation_guard import ROLES, TOKEN_VAR, mark_database, validate_environment  # noqa: E402


def run(args, env=None, capture=False):
    return subprocess.run(args, cwd=ROOT, env=env, check=True, text=True, capture_output=capture)


def check_junit(path):
    cases = ET.parse(path).getroot().findall(".//testcase")
    report = {"tests": len(cases), "skipped": sum(c.find("skipped") is not None for c in cases),
              "failed": sum(c.find("failure") is not None or c.find("error") is not None for c in cases)}
    print(json.dumps(report), flush=True)
    if report["tests"] < 284 or report["skipped"] or report["failed"]:
        raise RuntimeError("Mandatory regression gate failed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mark-ci", action="store_true")
    parser.add_argument("--check-junit", type=Path)
    args = parser.parse_args()
    if args.check_junit:
        check_junit(args.check_junit)
        return
    if args.mark_ci:
        if os.getenv("GITHUB_ACTIONS") != "true" or validate_environment(os.environ) != ("localhost", 5432, "election_db_test"):
            raise SystemExit("CI marker creation refused outside the dedicated CI service database")
        mark_database(os.environ)
        return
    if not shutil.which("docker") or not shutil.which("psql"):
        raise SystemExit("Docker and the PostgreSQL psql client must be on PATH (container E2E requires both).")
    tag = uuid.uuid4().hex[:12]
    project = "eop-test-" + tag
    database = "eop_" + tag + "_test"
    password = secrets.token_urlsafe(32)
    admin = "eop_admin_test"
    env = os.environ.copy()
    env.update(EOP_TEST_DB=database, EOP_TEST_ADMIN=admin, EOP_TEST_PASSWORD=password,
               ENVIRONMENT="testing", EOP_RUNTIME_ROLE="api", JWT_SECRET_KEY=secrets.token_urlsafe(32),
               REDIS_HOST="127.0.0.1", REDIS_PORT="26379", REDIS_URL="redis://127.0.0.1:26379/0",
               REDIS_DISPATCHER_PASSWORD="", REDIS_WORKER_PASSWORD="")
    env[TOKEN_VAR] = secrets.token_hex(32)
    for name in ("MIGRATION_TEST_SCHEMA", "MIGRATION_DATABASE_URL"):
        env.pop(name, None)
    def dburl(user):
        return URL.create("postgresql+asyncpg", username=user, password=password, host="127.0.0.1",
                          port=25432, database=database).render_as_string(hide_password=False)
    for role in ROLES:
        env[f"TEST_POSTGRES_{role}_ROLE_URL"] = dburl(f"eop_{role.lower()}_test")
    env.update(TEST_POSTGRES_URL=dburl(admin), DATABASE_URL=dburl(admin),
               MIGRATION_DATABASE_URL=dburl(admin), BALLOT_DATABASE_URL=dburl("eop_ballot_test"))
    validate_environment(env)
    with tempfile.TemporaryDirectory(prefix="eop-test-") as tmp:
        blank_env = Path(tmp) / "empty.env"
        blank_env.write_text("", encoding="utf-8")
        compose = ["docker", "compose", "--env-file", str(blank_env), "-p", project,
                   "-f", str(ROOT / "docker-compose.test.yml")]
        evidence = ROOT / ".eop-verification" / tag
        evidence.mkdir(parents=True)
        try:
            print(f"Starting independent disposable project {project}", flush=True)
            run(compose + ["up", "-d", "--wait", "--wait-timeout", "120"], env)
            for service, port, wanted in (("postgres", "5432", "127.0.0.1:25432"), ("redis", "6379", "127.0.0.1:26379")):
                actual = run(compose + ["port", service, port], env, capture=True).stdout.strip()
                if actual != wanted:
                    raise RuntimeError(f"Unexpected disposable {service} port mapping")
            mark_database(env)
            migration = env.copy()
            migration.update(DATABASE_URL=dburl("eop_migrator_test"), MIGRATION_DATABASE_URL=dburl("eop_migrator_test"))
            run([sys.executable, "-m", "alembic", "upgrade", "head"], migration)
            run([sys.executable, "scripts/postgres/apply_runtime_privileges.py"], migration)
            # Explicitly override the live .env migration URL even during schema-isolation tests.
            collection = run([sys.executable, "-m", "pytest", "--collect-only", "-q"], env, capture=True)
            (evidence / "collected.txt").write_text(collection.stdout, encoding="utf-8")
            junit = evidence / "junit.xml"
            run([sys.executable, "-m", "pytest", "-q", "-rs", f"--junitxml={junit}"], env)
            report = check_junit(junit)
            report.update(commit=run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip(),
                          working_tree=run(["git", "status", "--short"], capture=True).stdout.splitlines(),
                          project=project, database=database, source="isolated Docker PostgreSQL 15 + Redis 7")
            (evidence / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(f"PASS: evidence retained at {evidence}", flush=True)
        finally:
            # Only the freshly generated project; never the default or persistent project.
            run(compose + ["down"], env)


if __name__ == "__main__":
    main()
