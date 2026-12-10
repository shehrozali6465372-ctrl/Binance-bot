# New Neon production target — read-only account verification

**Verified:** 2026-12-10 UTC  
**Account:** `Binance bot only production`  
**Organization:** `Shehroz` (`org-long-frog-46678902`)  
**Project:** `my-first-project` (`billowing-wildflower-89660878`)  
**Region:** `aws-ap-southeast-1`  
**PostgreSQL:** 18.7 (`server_version_num=180007`)  
**Default branch:** `production` (`br-damp-bird-bi3ouq70`)  
**Database:** `neondb`  
**Initial owner role:** `neondb_owner`

## Directly verified state

- Project and production branch are `ready`; the read-write endpoint is active.
- `public` contains zero tables. The database is a fresh empty target, not a migrated copy of the former account's database.
- Only the default `neondb_owner` role is present in the user-visible role inventory; application, migration and worker roles have not been provisioned.
- Project settings currently allow public connections (`block_public_connections=false`) and have an empty IP allowlist.
- Production branch is not protected.
- Endpoint connection pooling is disabled.
- Endpoint reports `passwordless_access=true`; this is a provider connector setting and is not evidence that application credentials have been provisioned.
- Default compute autoscaling is 0.25–2 CU; branch history retention is 6 hours.
- No SQL writes, schema changes, role changes, project setting changes, migrations or deployments were performed during this inspection.

## Account separation decision

The operator explicitly clarified on 2026-12-10:

- The previous Neon account (`Binance bot`) is for testing/rehearsal only.
- The new account (`Binance bot only production`) is the only intended production account.

Do not apply production migrations or create production application roles on the former account. Its old `cloud_admin`-granted membership issue remains isolated to the test account and must not be treated as a blocker that justifies bypassing controls on the new production target.

## Release gates before this new target can be called production-ready

1. Confirm the project display name and owner-approved production identity; `my-first-project` is the current literal project name.
2. Reconcile PostgreSQL major version 18 with the repository's PostgreSQL 16 CI/rehearsal coverage. No PG18 migration acceptance has yet been run; do not assume compatibility from SQL syntax alone.
3. Create a production bootstrap plan for an empty database. The existing owner-handoff SQL template is for an already-migrated database and is not an initial-bootstrap script.
4. Provision separate least-privilege owner/migrator/migration-login/runtime roles through the approved secure control plane. Do not copy the former account's role grants or provider-granted membership.
5. Protect the production branch and decide a restrictive connection policy after approved runtime egress IPs are known. Do not lock out the only migration/operator path.
6. Enable and verify the appropriate pooled application endpoint; keep strict `sslmode=verify-full` and `channel_binding=require` where required by the repository guards.
7. Run full migration and role/ACL acceptance against an isolated disposable PostgreSQL 18 target before any production schema mutation. Keep backup/PITR, restore/RPO/RTO, operational approvals and publisher safety gates separate.
8. Perform production bootstrap/migrations only after an explicit change-window approval and a fresh preflight. No real publishing until every required release gate is accepted.

**Disposition: new production account identified; target is provisioned but empty and NOT production-ready.**
