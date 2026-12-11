# Phase 0 baseline (P0-01–P0-04)

## Starting evidence

- Local reported commit: `c7e21f65421cbe2663bf126d0d3c338da2358e27` (main in sync with origin/main).
- 74 collected test cases, including 22 PostgreSQL integration cases. Collection is not execution.
- Alembic head: `7ac418d92e61`.
- Both Python Dockerfile stages: `python:3.11-alpine3.23`.
- The plan's 72 function count and 74 collected case count may reflect parametrization; the migration head in the plan is stale.
- Existing persistent PostgreSQL and Redis are healthy according to the supplied container status. Their published ports require Phase 1 review.

## Verification procedures

From the repository root:

```powershell
uv run --no-sync python scripts/verification/phase0_backup_restore.py
uv run --no-sync python scripts/verification/isolated_test_stack.py
```

The first command creates an archive outside the repository, restores it in a unique network-isolated container and records archive hashes, schema head and restored row counts. This is a restore drill, not a full application recovery certification. Role passwords are not included; credentials must be provisioned separately during recovery. Backups contain sensitive records; restrict access to the backup directory.

The second command starts a standalone Compose project with PostgreSQL 15 and Redis 7, temporary storage, loopback ports 25432 and 26379, and fresh credentials. It migrates the database, applies the actual restricted role grants, and runs the full suite. It rejects skips and failures. It removes only its own generated Compose project, including on test failure. Evidence lives under `.eop-verification/`, ignored by Git. Windows needs `psql` on PATH for the existing Testcontainers E2E test. No live database connection URLs are reused. The existing E2E test also starts its own PostgreSQL 17 and Redis containers.

Executable pytest sessions require explicit matching test URLs and a random per-run marker in the test database, including CI. Collection-only remains permitted. This is a guard against accidental database targeting, not a security sandbox against malicious test code. Do not intentionally create the marker in a live database. Plain pytest without the disposable runner is deliberately rejected. The older same-cluster verification runner is superseded for regression testing; it cannot satisfy the new guard without changes. Do not use its `--persist-env` option for Phase 0.

## Exit gates (not yet run on the user's machine)

- Restore report says PASS and archive hashes are recorded.
- Fresh disposable stack migrates successfully, and full suite has zero skips/failures.
- Guard negative tests pass.
- Git diff is reviewed and CI succeeds.

Do not interpret the existing performance smoke tests as a real load benchmark. Do not proceed to persistent migrations or network changes before reviewing evidence.
