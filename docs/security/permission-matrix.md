# Declared API permission matrix (synthetic demonstration)

Generated from `tests/authz_matrix.yaml`; the executable matrix checks every OpenAPI operation for anonymous and all five role × two scope outcomes. Unscoped routes repeat the same contract. Public credential operations use valid synthetic inputs independent of bearer role. Result visibility scope means certified versus provisional. Framework docs, dashboard Basic authentication and runtime DB identities are separately checked by existing security suites.

| Operation | Authorized roles | Scope | Outside denied | Expected authorized HTTP |
|---|---|---|---|---:|
| `GET /health` | Public | none | — | 200 |
| `POST /auth/login` | Public | none | — | 200 |
| `POST /auth/activate` | Public | none | — | 201 |
| `POST /auth/refresh` | Public | none | — | 200 |
| `POST /auth/logout` | Public | none | — | 204 |
| `POST /auth/logout-all` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | none | — | 204 |
| `POST /users/me/password` | Election_Officer, Polling_Officer, Candidate | self | — | 204 |
| `GET /users` | Admin | none | — | 200 |
| `POST /users` | Admin | none | — | 201 |
| `PATCH /users/{user_id}` | Admin | none | — | 200 |
| `POST /users/{user_id}/password-reset` | Admin | none | — | 200 |
| `GET /outbox` | Admin | none | — | 200 |
| `GET /outbox/summary` | Admin | none | — | 200 |
| `POST /outbox/requeue-failed` | Admin | none | — | 200 |
| `POST /outbox/{event_id}/requeue` | Admin | none | — | 200 |
| `POST /constituencies/` | Admin | none | — | 201 |
| `POST /elections` | Admin, Election_Officer | none | — | 201 |
| `POST /elections/{election_id}/status` | Admin, Election_Officer | none | — | 200 |
| `POST /candidates/` | Admin, Election_Officer | none | — | 201 |
| `GET /results/overall` | Admin, Election_Officer | none | — | 410 |
| `GET /results/constituency/{constituency_id}` | Admin, Election_Officer | none | — | 410 |
| `GET /audit/verify` | Admin, Election_Officer | none | — | 200 |
| `GET /audit/checkpoints/{sequence}/proof` | Admin, Election_Officer | none | — | 200 |
| `POST /voters/{voter_id}/activation-approvals` | Admin, Election_Officer | none | — | 201 |
| `POST /booths/` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 201 |
| `GET /booths/{booth_id}` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 200 |
| `POST /booths/{booth_id}/status` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 200 |
| `POST /voters/` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 201 |
| `PATCH /voters/{voter_id}/status` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 200 |
| `POST /voters/{voter_id}/identity-verifications` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 201 |
| `GET /voters/{voter_id}` | Admin, Election_Officer, Polling_Officer, Voter | polling officer constituency or voter self | Polling_Officer, Voter | 200 |
| `GET /elections/{election_id}` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | none | — | 200 |
| `GET /constituencies/{constituency_id}` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | none | — | 200 |
| `GET /candidates/{candidate_id}` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | none | — | 200 |
| `POST /vote/cast` | Voter | bound voter | Voter | 200 |
| `POST /elections/{election_id}/candidates` | Admin, Election_Officer | none | — | 201 |
| `DELETE /elections/{election_id}/candidates/{candidate_id}` | Admin, Election_Officer | none | — | 200 |
| `GET /elections/{election_id}/candidates` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | polling officer constituency | Polling_Officer | 200 |
| `GET /elections/{election_id}/results` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | certified vs provisional | Polling_Officer, Candidate, Voter | 200 |
| `GET /elections/{election_id}/results/final` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | certified snapshot only | — | 200 |
| `GET /elections` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | none | — | 200 |
| `GET /booths` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 200 |
| `GET /voters` | Admin, Election_Officer, Polling_Officer | polling officer constituency | Polling_Officer | 200 |
| `GET /candidates` | Admin, Election_Officer, Polling_Officer, Candidate, Voter | polling officer constituency | Polling_Officer | 200 |
