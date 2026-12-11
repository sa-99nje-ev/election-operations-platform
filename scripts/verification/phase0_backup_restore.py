"""Back up the running election database and prove that the archive restores in isolation."""
import hashlib
import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]


def docker(*args):
    return subprocess.run(["docker", *args], cwd=ROOT, text=True, capture_output=True, check=True).stdout.strip()


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase2b-preflight", action="store_true")
    args = parser.parse_args()
    tag = uuid.uuid4().hex[:12]
    dest = ROOT.parent / "election-platform-backups" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + tag)
    dest.mkdir(parents=True, exist_ok=False)
    source = docker("compose", "ps", "-q", "postgres")
    if not source or "\n" in source:
        raise RuntimeError("Expected exactly one running Compose PostgreSQL container")
    image = docker("inspect", "--format", "{{.Image}}", source)
    if not image.startswith("sha256:"):
        raise RuntimeError("Could not identify source PostgreSQL image")
    sql = 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"'
    database = docker("exec", source, "sh", "-c", sql, "sh", "SELECT current_database()")
    if database != "election_db":
        raise RuntimeError("Source database is not election_db")
    head = docker("exec", source, "sh", "-c", sql, "sh", "SELECT version_num FROM public.alembic_version")
    remote = "/tmp/eop-backup-" + tag
    restore = "eop-restore-" + tag
    user = "restore_" + tag
    started = False
    try:
        print("Creating database archive and password-free role definitions", flush=True)
        docker("exec", source, "sh", "-c", 'set -eu; umask 077; mkdir "$1"; pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "$1/election.dump"; pg_dumpall -U "$POSTGRES_USER" --roles-only --no-role-passwords -f "$1/roles.sql"', "sh", remote)
        for name in ("election.dump", "roles.sql"):
            docker("cp", f"{source}:{remote}/{name}", str(dest / name))
            if (dest / name).stat().st_size == 0:
                raise RuntimeError("Empty backup artifact")
        print(f"Backup saved outside repository: {dest}", flush=True)
        docker("run", "--rm", "-d", "--name", restore, "--network", "none", "-e", f"POSTGRES_USER={user}", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image)
        started = True
        for _ in range(120):
            result = subprocess.run(["docker", "exec", restore, "pg_isready", "-h", "127.0.0.1", "-U", user, "-d", "postgres", "-q"], capture_output=True)
            if result.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Isolated restore server did not become ready")
        for name in ("roles.sql", "election.dump"):
            docker("cp", str(dest / name), f"{restore}:/tmp/{name}")
        docker("exec", restore, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", "postgres", "-f", "/tmp/roles.sql")
        docker("exec", restore, "pg_restore", "--exit-on-error", "--create", "-U", user, "-d", "postgres", "/tmp/election.dump")
        def query(statement):
            return docker("exec", restore, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-At", "-U", user, "-d", database, "-c", statement)
        if args.phase2b_preflight:
            statement = (ROOT / "scripts/postgres/preflight_invariants.sql").read_text(encoding="utf-8")
            for label, output in (("restored", query(statement)), ("source", docker("exec", source, "sh", "-c", sql, "sh", statement))):
                results = {name: int(count) for name, count in (line.split("|") for line in output.splitlines())}
                print(f"{label} invariant counts: {json.dumps(results, sort_keys=True)}", flush=True)
                if len(results) != 9 or any(results.values()):
                    raise RuntimeError(f"{label} invariant preflight failed. Preserve data; review counts.")
        restored_head = query("SELECT version_num FROM public.alembic_version")
        if restored_head != head:
            raise RuntimeError("Restored migration head differs from source")
        counts = {table: int(query(f"SELECT count(*) FROM public.{table}")) for table in ("voting_records", "ballot_selections", "outbox_events", "audit_logs")}
        report = {"source_database": database, "source_container": source, "source_image": image,
                  "migration_head": restored_head, "restored_counts": counts,
                  "sha256": {name: sha256_file(dest / name) for name in ("election.dump", "roles.sql")},
                  "role_passwords_exported": False, "restore": "PASS"}
        (dest / "restore-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
        print("BACKUP AND RESTORE DRILL PASSED", flush=True)
    finally:
        if started:
            docker("stop", restore)
        # Remove only this run's temporary files from the identified source container.
        try:
            docker("exec", source, "rm", "-f", f"{remote}/election.dump", f"{remote}/roles.sql")
            docker("exec", source, "rmdir", remote)
        except subprocess.CalledProcessError:
            print("Warning: source backup temporary directory may remain; no broad cleanup attempted.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        # Do not print captured SQL output or command environment.
        raise SystemExit(f"Backup/restore Docker operation failed (exit {exc.returncode}); backup files retained if created.") from None
