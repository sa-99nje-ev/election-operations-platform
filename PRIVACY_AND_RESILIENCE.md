# Privacy and resilience verification

## Ballot secrecy and access boundaries

The current schema does **not** provide ballot anonymity or unlinkability. `voting_records`
contains both `voter_id` and `candidate_id`; `ballot_selections` also contains the candidate
and references the participation row directly. An operator with ordinary read access to
these tables can associate a voter with a choice without defeating any cryptography.

- **Data separation:** A second ballot-selection table exists, but its direct foreign key
  to the participation record is a join, not a secrecy boundary.
- **Access-control separation:** PostgreSQL identities now separate administration, ballot
  acceptance, outbox processing, dashboard reporting, and migrations. The ballot role can read
  participation rows that directly contain both voter and candidate identifiers, and can write
  selections; the administration role cannot read `voting_records.voter_id` or ballot-selection
  candidate values. The dashboard can read its existing voter directory but cannot read
  `voting_records.voter_id` or `ballot_selections`. This is not unlinkability or protection from
  a privileged ballot-acceptance or migration operator.
- **Pseudonymization:** The stored `selection_hash` is a deterministic SHA-256 digest of
  identifiers and the idempotency key. Those inputs are available in the database and
  the digest is not a pseudonymization or encryption mechanism.
- **Unlinkability:** Not implemented. No anonymity claim is made.

The vote-acceptance application log no longer records voter, candidate, or booth IDs.
Vote-acceptance outbox payloads are reduced to a vote-record reference; the migration
redacts old vote-event payload fields. That reference still joins back to the same
participation row and ballot choice. Vote audit helper entries omit actor and target IDs,
but pre-existing audit entries may retain those identifiers. Request IDs, idempotency
keys, timestamps, booth metadata, database access logs, and propagated trace context can
still contribute to correlation. Trace propagation stores standard W3C trace context,
not ballot fields or event IDs.

## Outbox and delivery guarantees

Ballot, selection, and outbox row writes share one PostgreSQL transaction. Dispatch claims
are protected by PostgreSQL row locks with `SKIP LOCKED`; expiring leases allow abandoned
claims to be retried across API instances. Jobs are submitted to ARQ with a deterministic
ID scoped to each claim attempt, and the worker acknowledges an event under a database row
lock. Delivery is at least once; the database acknowledgement is idempotent. No tally is
incremented by this event consumer. A future side-effecting consumer must use its own
durable idempotency key in the same transaction as its projection.

Dispatch failures retry with bounded exponential backoff and eventually reach terminal
`FAILED`. Failed rows are not silently discarded; an explicit service operation can
requeue them. No operator endpoint or alerting workflow currently exposes that operation.
If Redis is unavailable, committed outbox rows remain durable and the API retries its
connection. Redis is not authoritative.

## Audit integrity

Audit entries are ordered by a database-serialized sequence and chained using
deterministically serialized SHA-256 hashes. `verify_chain()` detects altered entries,
sequence gaps, changed predecessor links, and deletion relative to the stored chain
checkpoint.

Version 1 Merkle checkpoints cover a contiguous hash-chain prefix ordered by sequence.
Canonical JSON uses sorted keys, compact separators, and ASCII output. Leaf hashes are
`SHA256("election-audit-merkle-v1:leaf\\0" || canonical({sequence, entry_hash}))`;
internal hashes are
`SHA256("election-audit-merkle-v1:node\\0" || left_hash || right_hash)`. Odd-width
levels duplicate the final hash. Inclusion proofs can be generated and verified using
the recorded version, leaf count, sequence, and root. Checkpoints export only sequence
metadata and entry hashes, not audit event fields or ballot choices.

Checkpoint signing and anchoring use explicit interfaces. The local development adapter
uses Ed25519 and an append-only local receipt file, but the key and file are under the
same host/operator control and do **not** make the checkpoint independent. A production
integration may sign manifests with AWS KMS and anchor signed receipts in S3 Object Lock;
no AWS resources or retention settings are provisioned here. The checkpoint row,
signature, and public key are also stored in PostgreSQL. A database administrator who
controls the database and local signing/anchor host can rewrite them; without separately
controlled signing keys and anchors, this is not an independent trust boundary.

## Trust and operational assumptions

- PostgreSQL transactions, constraints, and row locks are the authority for ballot
  acceptance and delivery state.
- Administration, ballot-acceptance, worker, and dashboard services use distinct database
  credentials; migrations use a separate non-superuser schema owner, and the bootstrap
  superuser is for initialization only. The ballot-acceptance principal can link voter identity
  and candidate choice through `voting_records`.
- ARQ/Redis may lose or duplicate queued jobs; database leases and idempotent worker
  acknowledgement are relied on for recovery.
- OTLP export is opt-in. No console span exporter is enabled by default. Application
  spans avoid ballot identifiers and tokens; SQL instrumentation records statement
  metadata without bind parameter capture.
- PostgreSQL and Redis TLS, database encryption at rest, key management, operator RBAC,
  independent audit anchoring, and a cryptographic ballot-unlinkability design remain
  deployment/security work and are not asserted by this implementation.

## Election security boundary phase

The API now uses an explicit permission matrix rather than role seniority:

| Role | Allowed administrative operations |
|---|---|
| `ADMIN` | All configured election-management permissions, audit verification, and failed-outbox requeue |
| `ELECTION_OFFICER` | Election lifecycle/configuration, voter and candidate administration, results, and audit verification |
| `POLLING_OFFICER` | Booth operations and voter registration/status operations in the assigned constituency |
| `CANDIDATE` | Authenticated candidate/election reads |
| `VOTER` | Authenticated election/candidate reads and access to their own voter record/vote submission |

Authorization is checked by FastAPI dependencies and again by the relevant service mutation
methods. Polling officers are assigned an optional `users.constituency_id`; scoped operations
deny access when the assignment is absent or does not match the resource. Tokens resolve their
subject as a user ID, must be access tokens, and are rejected when expired or when the database
account is inactive. This is application-level authorization, not a database privilege boundary.

Compose now defines bootstrap, administration, ballot-acceptance, worker, dashboard, and
migration identities. The bootstrap identity is used only when PostgreSQL initializes an empty
data directory. The migration identity is a non-superuser owner of the migration schema. The
administration role manages elections, results, audit records, and outbox dispatch; it can read
candidate aggregate columns but not `voting_records.voter_id` or ballot-selection choices. A
separate ballot connection pool accepts votes and retains the existing single transaction for
participation, selection, and outbox persistence. A constant, check-constrained lock-marker
column permits the ballot role to acquire the existing election/booth row locks without granting
it permission to change lifecycle state. The worker can read and update only required outbox
columns. Runtime grants are a separate, opt-in post-migration step
(`APPLY_RUNTIME_PRIVILEGES=YES`) and must only be exercised against an isolated database until
the deployment has been independently reviewed.

The ballot-acceptance principal can still associate voter identity and choice through
`voting_records`; it is a trusted sensitive service identity, not an anonymity boundary. The
selection-storage role is a non-login role inherited only by ballot acceptance, and the audit
reader role is a non-login capability inherited by administration. No independent audit-verifier
service credential is exposed by the current application. PostgreSQL object owners and
superusers bypass RLS. RLS remains disabled: the proposed free custom-GUC policy is not a
security boundary against a credential holder that can set the GUC.

## Ballot-linkage review and design options

### Linkage paths in the current implementation

- `voting_records` stores both `voter_id` and `candidate_id`.
- `ballot_selections.voting_record_id` joins the choice directly to that participation row.
- Idempotency keys identify retries and the selection digest is deterministic over identifiers
  and that key; neither is a secrecy mechanism.
- Outbox payloads now contain a vote-record reference, which is itself joinable to both sides.
- New vote audit entries omit actor/target IDs, while historical audit rows may still contain
  them. Timestamps, request identifiers, booth identifiers, and database logs can correlate
  events even when explicit IDs are absent.
- Application tracing propagates standard trace context; trace IDs can correlate request,
  dispatch, and worker spans. Ballot fields and explicit event IDs are not added as span
  attributes, but trace timing remains metadata.

### Option 1: least-disruptive data minimization, still linkable

Keep the accepted-vote/participation record and ballot selection but move them behind separate
database roles and separate service transactions. Keep the identity-to-participation mapping
only in the participation store; store a randomly generated ballot reference in the selection
store and remove candidate identifiers from participation rows and routine outbox/audit/log
payloads. Restrict joins to an explicitly authorized administrative workflow, minimize
idempotency-key retention, and audit access to linkage operations. This limits routine
application and operator access, but a principal with both grants (or database-owner access)
can still associate voter and choice. It is access-control separation and data minimization,
not unlinkability.

### Option 2: genuinely unlinkable issuance and ballot casting

Use separately administered eligibility/authentication and ballot-box services. Eligibility
checks identity and constituency, then issues a one-use anonymous credential using a
published, independently reviewed blind-signature or anonymous-credential protocol. The
ballot service validates credentials without receiving identity, rejects re-use using a
protocol-defined nullifier, and stores the ballot without a participation-row foreign key.
Credential issuance and ballot casting require separate operators, credentials, logs, network
boundaries, and retention policies. Request IDs, IP addresses, device data, booth identity,
timestamps, and trace propagation must be removed, coarsened, batched, or independently
protected to prevent metadata correlation.

This design depends on the reviewed protocol and implementation, independent key custody,
strict single-use enforcement, and end-to-end testing against replay and side channels. It
requires a new election workflow and cannot retroactively unlink existing ballots: current
records, outbox references, backups, logs, and audit history preserve linkages. Existing data
must remain governed as linkable historical data; no destructive transform is proposed.
Cryptographic protocol selection and independent election/security review are prerequisites.

## Database identity boundary review

Compose now configures distinct bootstrap, API, worker, dashboard, and migration identities.
The initial bootstrap SQL executes only when PostgreSQL initializes an empty data directory.
The migration identity is a non-superuser login that owns the public schema and migrated
objects. The bootstrap identity remains a PostgreSQL superuser and is not used by runtime
services. Runtime privileges are applied after Alembic only when the migration profile is
explicitly run with `APPLY_RUNTIME_PRIVILEGES=YES`; no grants are applied to the configured
existing database as part of this work.

| Identity / role | Implemented access |
|---|---|
| Bootstrap login | Initialization only; PostgreSQL superuser |
| `election_migrator` | Non-superuser schema/object owner; migration DDL and grant management |
| `election_api` / `election_api_role` | Election administration, results, audit operations, and outbox dispatch; cannot read voter ID or selection choice columns |
| `election_ballot` / `election_ballot_role` | Eligibility reads and atomic vote acceptance; can read linked participation rows and insert a selection |
| `election_selection_role` | Non-login INSERT capability plus generated selection timestamp read; inherited only by ballot acceptance |
| `election_audit_role` | Non-login audit SELECT capability; inherited by administration |
| `election_worker` / `election_worker_role` | SELECT `id/status/attempts` and UPDATE status/lease/error columns on `outbox_events` only |
| `election_dashboard` / `election_dashboard_role` | Voter-directory fields and column-limited report reads; no `voting_records.voter_id` or ballot-selection access |

This is a deployment template, not a credential rotation or a grant applied to an existing
database. The initialization scripts run only on a fresh PostgreSQL data directory. Role
passwords are environment supplied and must be URL-safe because Compose places them in
connection URLs. Role-boundary tests require a separately provisioned, migrated test database.

The ballot-acceptance identity still has SELECT on `voting_records`, whose schema contains
voter and candidate identifiers together. No independent audit-verifier service credential
is exposed by the current application architecture; audit-read capability is a non-login role
inherited by administration. The selection-storage capability is likewise a non-login role
inherited only by ballot acceptance. The dashboard can read voter-directory details and
candidate-level vote aggregates separately, but cannot directly join them using
`voting_records.voter_id`; timestamps and other metadata may still support inference. RLS is
not enabled: a free custom GUC can be set by the credential holder and would not establish a
meaningful authorization boundary. Any future RLS design must account for owner bypass,
`FORCE ROW LEVEL SECURITY`, connection pooling, and validated transaction-local context.
