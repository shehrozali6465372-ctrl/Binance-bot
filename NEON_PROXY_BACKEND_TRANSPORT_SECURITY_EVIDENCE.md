# Neon PostgreSQL transport-security evidence — Binance W2E

**Assessment date:** 2026-12-10  
**Target:** project `withered-cherry-74978567`, branch `br-dry-sun-azrjwevu`, database `binance_publisher_production`  
**Disposition:** application/client TLS PASS; Neon platform-level TLS 1.2+ vendor attestation found; exact proxy-to-compute hop remains not independently observable and needs provider confirmation.

## 1. What the application enforces

The repository's production database connection guards require `sslmode=verify-full`; the production migration, backup and media-recovery paths also require `channel_binding=require`. The guarded connection paths verify the actual libpq client TLS state (`pgconn.ssl_in_use`) and reject mismatched host/database identities or weaker TLS settings. This protects and verifies the client-to-Neon-proxy boundary.

Relevant implementation:

- `scripts/audit_onchain_postgres_roles.py`
- `layer1/publication_postgres_production.py`
- `scripts/backup_postgres_to_b2.py`
- `scripts/recover_media_upload_tickets.py`

## 2. Provider-published security statements

Neon's Security & Compliance page says it enforces TLS 1.2+ for all data transmitted over public and private networks, and AES-256 encryption for stored data: <https://neon.com/security> (accessed 2026-12-10).

Neon's HIPAA architecture guide separately says all network communications to the database require TLS 1.2 or higher: <https://neon.com/guides/hipaa-compliant-applications> (last updated 2026-11-24). This is cited only as a general platform statement; this project is not claimed to be HIPAA-enabled or HIPAA-compliant.

These statements are vendor attestations. They are not a customer-accessible packet capture or project-specific per-hop telemetry.

## 3. Proxy termination and the meaning of `pg_stat_ssl`

Neon's secure-connection guide, last updated 2026-12-09, states that its proxy terminates SSL/TLS for both direct and pooled connections. PostgreSQL on the compute sees the proxy as its client; therefore server-side `pg_stat_ssl` can report `ssl=false`. Neon explicitly says this does not mean the external client connection was unencrypted. It recommends checking from the client (`\conninfo`) and using `sslmode=verify-full`: <https://neon.com/docs/connect/connect-securely>.

A fresh read-only query against the production database on 2026-12-10 returned `pg_stat_ssl.ssl=false` for `pg_backend_pid()`. This is consistent with the documented proxy-termination model. It is not evidence of client plaintext, and it does not establish the encryption state of the proxy-to-compute hop.

## 4. Required provider confirmation

Ask Neon Support / Trust Center to confirm for the proxy-to-compute network boundary:

1. Is traffic between the Neon proxy and the PostgreSQL compute encrypted in transit?
2. If yes, what minimum TLS version/protocol is enforced?
3. Does the public statement that TLS 1.2+ applies to all public and private network traffic explicitly cover this internal hop?
4. Is this assurance covered by the current security/compliance reports applicable to this project and plan?

If Neon confirms the control, attach the written response and mark the vendor-attestation acceptance complete. If Neon does not expose per-hop details, record it as a vendor-managed control and obtain the project owner's explicit risk acceptance. Do not claim direct per-hop verification based on client `ssl_in_use`, and do not treat backend `pg_stat_ssl.ssl=false` as a failed client TLS handshake.

## 5. Safety status

No production database settings, role grants, migrations, secrets, Render services, or deployments were changed during this assessment. Keep `sslmode=verify-full` and `channel_binding=require`; never weaken them to make a TLS check pass.


## 6. New production account — verification boundary (2026-12-10)

The former project described above (`withered-cherry-74978567`) is now designated testing/rehearsal only. The operator designated the new `Binance bot only production` account as the sole production account. Its project is `my-first-project` (`billowing-wildflower-89660878`), branch `production` (`br-damp-bird-bi3ouq70`), database `neondb`, PostgreSQL 18.7.

Read-only catalog verification confirmed the new database is empty (zero public tables) and the default role is `neondb_owner`. No client TLS handshake using the repository's guarded libpq path has yet been run against this new endpoint. Therefore the earlier application/client TLS PASS is evidence for the former project and code contract, not a live endpoint acceptance result for the new production target.

Neon's general TLS 1.2+ platform statement remains vendor-published evidence, but project-specific proxy-to-compute hop confirmation is still outstanding. Do not transfer the former project's `pg_stat_ssl.ssl=false` observation to this new project. The new project's transport/security acceptance remains OPEN until a guarded client `sslmode=verify-full` / `channel_binding=require` connection is verified and the provider-hop assurance is documented or explicitly risk-accepted.
