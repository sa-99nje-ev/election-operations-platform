# Local synthetic operations — identity administration (ID-05)

This is a synthetic demonstration, not a real election deployment. Keep ingress loopback-only, preserve existing volumes, and use verified backups. For original setup and transport see `docs/runbooks/transport-privacy-secret-hygiene.md` and the repository README.

## Installation / cutover

1. Run `uv run --no-sync python scripts/verification/isolated_test_stack.py` from the repository root. Require at least 266 tests, zero skips or failures. The tests run on disposable PostgreSQL and Redis. Do not use the persistent database for pytest.
2. Build the API and migration images, take and restore-test a fresh backup, stop proxy/API/worker/dispatcher/dashboard, apply `docker compose --profile migration run --rm --no-deps -e APPLY_RUNTIME_PRIVILEGES=YES migration`. This applies M08 (`e5f08a7b9c43`) and the reviewed grants. If a case-folded username collision exists, migration stops without merging or deleting users. Review and resolve the collision manually. Do not start the new API until migration/grants succeed. Never downgrade security state or delete volumes as a recovery shortcut.
3. Start the application services (API and other services may use previously built images if compatible); start proxy last. Run `uv run --no-sync python scripts/verification/verify_sec0406.py` and the authenticated reporting/list checks. M08 is additive, but the old API does not enforce token version or forced password change. Do not start it after enabling user administration.
4. Fresh local deployment: after migrations and grants, build the migration image and run `docker compose --profile migration run --rm --no-deps migration python -m scripts.bootstrap_admin --username admin`. Existing admins block default bootstrap. Do not rerun merely because the service was upgraded. Use `--additional` only with explicit operator intent. See Phase 4A runbook for password input. Legacy seeding removed.

## Admin operations

Use trusted TLS at `https://localhost:8443/api`. Authenticate at POST /auth/login. Never transmit tokens or passwords in chat, command-line arguments, logs, or Git. GET /users requires Admin and returns a bounded page of public account metadata; pass next_after_id as after_id. It does not return password hashes, tokens, or identity documents. POST /users creates Election_Officer (global), Polling_Officer or Candidate (valid constituency required). Username 3–50 ASCII letters/digits/._-, stored lower case; login is exact case-insensitive matching. Password 16–128 characters, Argon2id; the supplied password is temporary. Voters are provisioned only in ID-01 and Admins only by the migration operator. A candidate account is not candidacy registration. PATCH /users/{id} changes active state/scope for those three roles only. Linked candidate scope cannot be reassigned by this route. POST /users/{id}/password-reset accepts {"password":"<temporary>"}, staff only. Never reset Admin or voter through these routes. Admin recovery uses the explicit operator workflow (legacy rotation applies only to existing admin_user).

A newly created or reset staff account logs in with its temporary password; its JWT can access only POST /users/me/password among authenticated routes. That route requires {"current_password":"<temporary>","new_password":"<different strong password>"}. It returns 204, revokes the previous token, and the user must log in again. The same route supports staff-initiated password changes. Reassignment, disable/enable, password reset/change increment the token version and invalidate stored refresh rows in the same transaction as audit. Old versionless access JWTs are accepted only at token_version=0 for compatibility until ID-02. In-flight requests already authorized before a change are not retroactively cancelled. No usable refresh endpoint exists yet.

User mutations use transactional audit events USER_CREATED, USER_UPDATED, USER_PASSWORD_RESET and USER_PASSWORD_CHANGED (no plaintext or hashes). Audit tamper-resistance is still AUD-01. Global API role column grants and a PostgreSQL trigger prevent API creation of Admin/Voter and mutation of Admin rows, including before first bootstrap. The trigger is not a substitute for request authorization and must be revisited for ID-01 voter binding and ID-02 administrator token version updates. Account lockout, rate limiting, refresh rotation and exhaustive authorization matrix remain later Phase 4 tasks. Do not expose this service publicly.

## Migration safety

M08 adds token_version, failed_login_count, locked_until, password_changed_at, must_change_password, refresh family/rotation metadata and case-insensitive username uniqueness. Old data is preserved; refresh family IDs are backfilled. Downgrade refuses if new identity security state has been used; use independently verified backup recovery with operator review. Historical Phase 3 evidence is pinned to its original source/schema. The new regression run covers compatibility of the current code at M08.

## ID-01 follow-on (M07)

The current source supersedes the historical M08-only rollout above. Use [Phase 4C](runbooks/phase4c-voter-activation.md) for the current activation trust model, restricted privileges, migration head and regression gate (274 tests). No real voter records or persistent synthetic ballots are required for verification.

## Phase 4D authentication security

See [combined identity security runbook](runbooks/phase4d-auth-security.md) for the current schema, token lifecycle, shared PostgreSQL abuse limits and route matrix scope. The earlier M07/M08 rollout notes are historical. Require 284 tests and zero skips/failures before combined deployment.

See [combined Phase 5 runbook](runbooks/phase5-combined.md). Before deploying, initialize the dedicated limiter ACL, complete the isolated suite, verify backup restore, and apply both new migrations.

See [Phase 6 audit runbook](runbooks/phase6-audit.md) for role provisioning, key custody, signed evidence, offline verification and retention.
