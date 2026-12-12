# SEC-04/05/06 — Local transport, response privacy and secret hygiene

Scope: synthetic/local demonstration only. No real-world voting deployment approval.

## SEC-04
- HTTPS entry point: `https://localhost:8443/`; API prefix `/api`.
- Caddy terminates TLS with its local CA. Port 8443 is bound to loopback; no direct API/dashboard/Redis ports. No cleartext HTTP listener. The PostgreSQL administration port stays loopback-only for the existing host tooling.
- Caddy runs UID 10001 with persistent CA material and config volumes; application, worker, dashboard and migration images run UID 10001. PostgreSQL, Redis and Jaeger retain their vendor image identities; do not force arbitrary UID changes onto their persistent volumes.
- The ingress subnet and proxy address are adjustable together. Gunicorn trusts forwarded client address/protocol only from the configured Caddy IP. Dashboard trusts one proxy protocol header on the isolated ingress route. Internal Docker traffic is not TLS-encrypted.
- API request bodies limited to 65536 bytes in proxy and ASGI middleware. API docs use a separate CSP for Swagger/Redoc resources. Dashboard CSP includes Dash's inline script hashes and explicitly permits its existing CDN CSS/fonts. No general inline scripts allowed for Dash; `unsafe-eval` retained for compatibility.
- Run `scripts/verification/verify_sec0406.py` after deployment. It exports only the local public CA certificate and verifies TLS with certificate validation enabled. For browser trust, inspect the exported certificate fingerprint and import it to the current-user trusted root store only if it matches your local proxy. Never bypass browser certificate warnings; never export or share the CA private key. Removing this trust when retiring the demo is recommended.
- Caddy base tag defaults to a fixed version; set `EOP_CADDY_BASE` to a reviewed image digest for stronger reproducibility. Image vulnerability scanning/pinning for every vendor base is a later DevOps task.

## SEC-05
Candidate detail uses CandidatePublic for non-administrative roles; CandidateAdmin for candidate-registration permissions. Voter self-reads mask the identifier without mutating the stored value. Existing scoped officer access remains. No schema migration.

## SEC-06
`seed_admin.py` was retired and removed; use the explicit ID-05 bootstrap in `docs/operations.md`. A distinct explicit operator-only rotation command supports an existing `admin_user`, using the migration runtime, a hidden password prompt and one transaction. This does not create accounts or change database-role credentials. With M08, operator password rotation increments the token version; previous access JWTs are invalidated. Refresh lifecycle is still pending. Rotate any historically real credentials separately; removing a literal from HEAD does not remove it from Git history. Do not weaken gitleaks or rewrite history automatically.

## Cutover and rollback
1. Run isolated regression; require all tests, zero skipped. Run backup/restore before deployment. Confirm the database volume matches Compose's resolved persistent volume before any PostgreSQL container replacement. Never use `down -v`, `volume prune`, or `FLUSHALL`.
2. Build application, dashboard and proxy images. Validate the Caddy configuration. Recreate application services and proxy, not Redis/PostgreSQL unless a stale public PostgreSQL binding must be corrected.
3. Run the runtime verification script. Authenticate to the dashboard only after browser trust is correctly established. Old HTTP client URLs no longer work; change clients to HTTPS `/api` and configure the local CA.
4. If verification fails, keep the affected new services stopped. Revert the source commit or restore the reviewed previous Compose configuration, rebuild and restart only the relevant application services. No persistent DB schema migration in this milestone. Password rotation is intentionally not rolled back to a known credential.
