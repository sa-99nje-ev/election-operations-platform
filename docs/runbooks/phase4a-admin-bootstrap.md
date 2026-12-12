# Phase 4A — ID-05 first administrator bootstrap

Scope: local synthetic demonstration; first-admin provisioning only. The rest of ID-05 (Admin-only user administration), M08, ID-01 voter activation, ID-02 token rotation, ID-03 throttling and ID-04 permission matrix remain subsequent work. Legacy seed_admin.py remains disabled. No API database grants or schema changes are introduced. No public account-creation endpoint is enabled.

Run the isolated regression runner and require 256 collected tests, zero failed or skipped. The bootstrap integration test creates its own generated test database on the already-guarded disposable cluster. It tests rollback after audit writing, competing first-admin requests, role containment, Argon2id, explicit additional admin, actual API login and outbox authorization. The generated test database alone is removed on completion.

For local deployment, build the migration image, then run the explicit command from the repository root:

```
docker compose --profile migration build migration
docker compose --profile migration run --rm --no-deps migration python -m scripts.bootstrap_admin --username admin
```

Enter and confirm a new password (16–128 characters) with hidden input. The successful command prints only the account UUID. No passwords are accepted as CLI arguments. Optional BOOTSTRAP_ADMIN_PASSWORD_FILE must refer to a regular private file inside the container, with no group/other permission bits on POSIX; remove that secret file after use. Never store passwords in Git or the command line. Existing administrators, including inactive ones, block default bootstrap. Additional admin creation requires --additional and explicit interactive confirmation, and uses the same migrator-only path.

The operator command targets postgres/election_db on the local Compose migration service and verifies the M04 or M08 revision, non-elevated table ownership, and audit singleton. Account creation and ADMIN_BOOTSTRAPPED (actor NULL, target new account UUID) are atomic. The existing hash-chain repository is used; AUD-01 storage hardening is not implemented here.

After bootstrap, use the real HTTPS /auth/login with the new Admin username and password and run scripts/outbox_report.py with the issued access token. Do not paste secrets into chat. Existing service containers and persistent volumes need not be recreated. Login throttling and refresh lifecycle are outstanding Phase 4 work; do not expose this synthetic service publicly.

ID-05B supersedes the historical Phase 4A scope and count above; see `docs/operations.md` for current M08 cutover and user administration.

M07 (`f6a07b8c9d54`) is also a supported schema for explicit bootstrap. The current isolated verification minimum is 274; see the Phase 4C runbook.
