# Runtime architecture — synthetic demonstration

The HTTPS API commits synthetic participation, selection and a durable outbox event in a single PostgreSQL transaction using a restricted ballot session. The API has no Redis connection and its ordinary runtime database role cannot create outbox events. A dedicated dispatcher uses bounded reconciliation and generation/attempt-fenced claims to publish redacted JSON jobs to Redis. The ARQ worker acknowledges claims using a narrowly scoped database identity. Acknowledgement is its only business operation; future projections could be separate idempotent consumers. Results are not computed by the queue. Redis is not authoritative for committed synthetic participation. Database access separation does not establish ballot secrecy, and this demonstration is not intended for real elections.

## Administrative outbox recovery (QUE-04)

Admin-only list and summary endpoints provide redacted operational metadata. Recovery is a bounded PostgreSQL state transition, not a Redis enqueue in HTTP. A locking CTE selects FAILED events, increments delivery generation and resets attempts; each recovery is atomically audited. See `docs/runbooks/phase3c-outbox-recovery.md`.
