# Verification addendum — 2026-12-08

**Production status: NO-GO; no production schema or privilege mutation performed.**

Target: Neon project `withered-cherry-74978567`, production branch `br-dry-sun-azrjwevu`, database `binance_publisher_production`, PostgreSQL 16, region `aws-ap-southeast-1`.

## Read-only production baseline

- 38 public tables and 6 sequences.
- 5 migration-ledger rows; 20 source migrations pending (on-chain `0002–0015`, publication `0005–0010`).
- 12 of the 41 expected application tables are absent.
- 35 existing tables are owned by `binance_publisher_owner`; 3 are already owned by `binance_publisher_migrator`.
- The application role has broad DML grants and the owner role has default table grants for SELECT/INSERT/UPDATE/DELETE.
- `binance_publisher_migrator` has public-schema CREATE. `binance_publisher_migration_login` can SET the migrator. The application role cannot CREATE in the schema and is not a migrator member.

## Rehearsed migration order

The first-time migration order must respect the current ownership split:

1. Apply on-chain migrations `0002–0015` as `binance_publisher_owner` (no migration-role switch). These migrations alter pre-existing owner-owned on-chain tables.
2. Apply publication migrations `0005–0010` as `binance_publisher_migration_login` with `SET LOCAL ROLE binance_publisher_migrator`. These migrations alter validation tables already owned by the migrator and create publication tables.
3. As `binance_publisher_owner`, execute `scripts/production/role_ownership_handoff.sql` in one transaction. It transfers 44 owner-owned tables (35 pre-existing plus 9 new on-chain tables). It intentionally leaves the 6 already migrator-owned tables (3 pre-existing plus 3 publication tables) untouched.
4. Run `scripts/audit_onchain_postgres_roles.py` with the migration-owner, migration-login, and application-role names. Require a full PASS.
5. Future migrations use the dedicated migration login with `migration_role=binance_publisher_migrator`.

The role handoff temporarily grants the owner's SET option, switches to the migrator for default-ACL cleanup and runtime grants, then resets role and revokes that temporary SET option. The application receives only the grants defined by the audit contract.

## Disposable production-derived rehearsal — PASS

Branch: `pb5-role-handoff-script-test-2026-12-08` (`br-twilight-paper-azve67cj`).

- The two migration directories were applied in separate transactions using the migration advisory lock and the role split above.
- The 25-entry ledger contains 25 distinct versions. The five pre-existing source checksums were independently rechecked; the 20 pending entries were computed from the exact source files.
- The one-time role handoff SQL executed successfully.
- Post-handoff: 50/50 tables owned by migrator; 9/9 sequences owned by migrator; application grants 0 missing and 0 extra; no application default table grants; no PUBLIC table/sequence grants.
- Application role cannot assume migrator or CREATE in public; migration login can SET migrator; owner's temporary SET option is false after cleanup.
- The disposable compute endpoint was suspended after verification.

**Execution limitation:** This was a Neon SQL-transaction rehearsal matching the repository's per-directory transaction and advisory-lock semantics. The Python migration runner itself was not invoked against this branch. Its CI tests passed, but a production run must still use the reviewed runner and verify each resulting ledger checksum. The disposable publication-migration transaction used the Neon connector's owner session with a temporary SET option to exercise the effective migrator role; the dedicated migration-login role's SET capability was independently verified. The actual database connection authenticated as `binance_publisher_migration_login` was not exercised in this rehearsal and must be used for the production publication migration run.

## Production gate

The production branch remains at 5 ledger rows with 20 migrations pending. No production DDL, ownership transfer, ACL change, deployment, or publisher activation has been performed. RPO ≤1 hour and RTO ≤4 hours remain the recovery targets; measured restore evidence is still required. Production execution requires an explicit approved change window and GO.

---

## Original plan and historical snapshot

# PostgreSQL Production Migration Plan — Draft / No-Go

**Scope:** `layer1/migrations/postgresql/` and `layer1/migrations/publication_postgresql/`  
**Status:** Static preflight documented; production target, backup/PITR, migration owner, runtime role, maintenance window and execution approval remain OPEN.  
**Safety boundary:** This document is a plan, not authorization to connect to or mutate production.

## 1. Migration topology and ordering

- There are two independently ordered migration directories: on-chain PostgreSQL and publication PostgreSQL.
- Both use the shared `layer1_schema_migrations(version, checksum, applied_at)` ledger.
- The runner sorts each directory's `NNNN_*.sql` files lexicographically, takes a transaction-scoped advisory lock, and applies all pending files in that directory in one transaction. Existing version rows are accepted only when the stored SHA-256 matches the checked-in file.
- Run the read-only migration-ledger audit across both directories before any apply. Do not edit an already-applied migration to make the checksum pass; use a new forward migration.

## 2. Current disposable-branch evidence (not production evidence)

Read-only audit target: Neon project `Binance-bot-production`, non-default branch `module9-pg-lease-fencing-disposable`, database `binance_onchain_test`.

- Historical audit snapshot: 19 source migrations (9 on-chain, 10 publication) and 19 ledger rows at the time of that read-only inspection. This is not the current source count.
- Current checked-in source migrations (2 December 2026): 25 total (15 on-chain, 10 publication). Migrations 0013–0015 are new additive forward migrations; they are not yet production-applied.
- Exact source/ledger matches: 18; checksum mismatches: 0.
- Source migration missing from ledger: `0008_project_domain_association_events.sql`.
- Orphan ledger entry with no checked-in source file: `0002_onchain_worker_leases.sql` (historical checksum remains in ledger; do not reconstruct or rewrite it from guesswork).
- Read-only schema inspection on 2 December 2026 confirmed the corresponding legacy table `layer1_onchain_worker_leases` exists on the archived disposable branch with `network_id`, `provider`, `scope`, `worker_id`, `fencing_token`, `expires_at`, `updated_at`, a `(network_id, provider, scope)` primary key and the historical checks/index. It has no `owner_token` column.
- New forward migration `0013_onchain_worker_leases.sql` now adopts that exact legacy shape with `CREATE TABLE IF NOT EXISTS`, adds `owner_token`, invalidates legacy active owners while preserving their fencing generation, adds the owner-token invariant and creates the expiry index idempotently. It does not reconstruct or rewrite the orphaned historical `0002_onchain_worker_leases.sql` source. Production schema remains unverified.
- Publication migrations `0001_publication_storage.sql` and `0002`–`0010` are present in the ledger with matching source checksums. On-chain `0009_solana_quarantine_keyset_index.sql` is present; on-chain `0008` is not.
- This branch is not a production clone. These results must not be represented as production schema acceptance.

## 3. Migration-specific risk review

| Migration | Change | Preflight / lock consideration |
|---|---|---|
| Publication `0001` | Creates event, research, draft, publication, posts, analytics, metrics and runs tables; adds analytics columns | Verify existing table definitions and index names before apply. Regular `CREATE INDEX` and `ALTER TABLE` can acquire locks. |
| Publication `0005` | Adds validation sequences, sequence columns/defaults, ownership, unique and chronology indexes | Historical rows intentionally remain `NULL`; sequence defaults affect new rows. Index creation is not `CONCURRENTLY`. |
| Publication `0006`–`0008` | Adds media upload receipts, acceptance receipts and durable upload intents | Confirm table absence/presence and foreign-key dependencies; verify no conflicting manually created objects. |
| Publication `0009` | Replaces media-intent state check and adds encrypted-ticket envelope / PUT acknowledgement columns and constraints | Constraint validation scans existing rows and may lock the table. Confirm all existing rows satisfy the new checks. |
| Publication `0010` | Adds terminal `FAILED` state, `failure_code`, `failed_at`, and failure-state constraint; updates PUT-ack check | Confirm legacy rows have null failure fields and no malformed encrypted-ticket envelope. Check table size and lock window. |
| On-chain `0005` | Replaces Solana journal check and creates quarantine table/index | Validate existing journal rows against the replacement check before the maintenance window. |
| On-chain `0006` | Drops and re-adds the ingestion-page foreign key | Re-adding the FK validates existing rows and may scan/lock the table. Preflight orphan rows first. |
| On-chain `0007` | Creates project-domain association registry and index | Verify source/ledger checksum and existing object names. |
| On-chain `0008` | Creates append-only association event table/index and revokes UPDATE/DELETE from PUBLIC | Currently source-only on the disposable branch. Requires separate explicit migration approval and postflight role verification. |
| On-chain `0009` | Drops old pending-quarantine index and creates keyset index | Index replacement is not `CONCURRENTLY`; assess table size, write load, disk headroom and lock duration. |
| On-chain `0013` | Adopts/creates scoped worker leases, adds random owner token, invalidates legacy owner rows while preserving fencing generation, adds owner-token check and expiry index | On a legacy target, verify exact table shape and constraints first. The checked-in migration is idempotent for the observed legacy table shape; confirm lock and row-update impact on the production-derived clone. |
| On-chain `0014` | Creates shared account-wide Alchemy throughput-CU token bucket table with method-cost configuration fingerprint | New table only; verify application role SELECT/INSERT/UPDATE grants and test concurrent reservations on the production-derived clone. |
| On-chain `0015` | Creates shared operator-configured provider request-rate bucket table (currently XRPL egress) | New table only; verify application role SELECT/INSERT/UPDATE grants and test cross-process contention. The safe requests/second and burst remain owner-provided. |

## 4. Required preflight before production execution

1. Owner approves the exact production project, branch, database name, host and schema. The candidate `binance_publisher_production` must not be silently replaced with `binance_bot_production`.
2. Record the exact release SHA and the two migration-directory checksums; run `scripts/audit_postgres_migration_ledger.py` read-only and require no unexplained missing/orphan/checksum findings.
3. Confirm production migration-owner and application-runtime role identities; run `scripts/audit_onchain_postgres_roles.py` read-only with those exact role names. The application role must not own tables, be a member of the migration owner, create in the schema, or hold superuser/CREATEDB/CREATEROLE/BYPASSRLS.
4. Verify current database size, largest target tables/indexes, row counts, relevant constraints, FK orphans, sequence ownership, available disk, connection count and long-running transactions.
5. Confirm Neon PITR retention and select a named restore point. Create a production-derived disposable branch from that point and rehearse the complete migration set there.
6. Perform a restore drill from the selected restore point and verify application-level reads, publication receipts, media intent/receipt invariants, event lifecycle and on-chain checkpoints.
7. Measure lock duration and migration runtime on the production-derived clone. Confirm maintenance window, `lock_timeout`, `statement_timeout`, application quiescence and rollback/forward-fix operator.
8. Verify the proxy-to-PostgreSQL backend TLS boundary independently; client-to-proxy `verify-full` is not proof of backend encryption.
9. Capture a before-state snapshot: migration ledger/checksums, schema inventory, table/sequence owners and grants, key encrypted-ticket inventory, and relevant row counts.

## 5. Execution sequence (only after approvals)

1. Announce maintenance window; stop publication/recovery writers and confirm no in-flight publication or media recovery work.
2. Confirm backup/PITR point and restore operator; keep the recovery Cron disabled.
3. Connect only to the owner-approved production target using the approved migration identity and strict TLS verification.
4. Re-run read-only target guard and migration-ledger audit immediately before execution.
5. Apply the on-chain migration directory and publication migration directory as separately recorded transactions under the runner's advisory lock, in the approved order. Do not execute the missing/orphaned historical migration by guessing its SQL.
6. Capture the exact applied migration list, checksums, transaction result and lock/runtime evidence.
7. Run postflight migration-ledger, role/privilege, constraint, index, sequence, TLS and application acceptance checks.
8. Resume only the approved application services. Keep recovery disabled until its separate operational gates and activation approval are complete.

## 6. Rollback / forward-fix policy

- There are no checked-in down migrations. Do not promise an automatic rollback.
- Before execution, the migration operator must document whether recovery is a PITR restore, a forward-fix migration, or a separately rehearsed manual reversal for each change.
- If a migration fails inside the runner transaction, confirm transaction rollback and unchanged ledger before retrying.
- If a migration commits but postflight fails, stop writers and use the approved forward-fix or PITR restore procedure. Never delete ledger rows or edit checksums to force a retry.
- The legacy orphan ledger entry `0002_onchain_worker_leases.sql` must be resolved using its archived source or an explicit owner-approved historical-baseline record; do not fabricate its contents.

## 7. Go/no-go gates

**NO-GO until all are evidenced:** exact production target approval; migration and runtime role separation; complete privilege matrix; clean migration ledger reconciliation or accepted historical baseline; PITR/restore drill; lock/downtime plan; rollback/forward-fix plan; migration operator; independent backend-TLS evidence; postflight integration acceptance.

The existing disposable PostgreSQL acceptance (16 publication/media tests under `sslmode=verify-full` and `channel_binding=require`) is useful evidence but does not close production approval, production migration, live media upload or Square publication gates.


## Production target read-only audit — 2 December 2026 (NO-GO)

The following is direct read-only evidence from the Neon connected account, not the disposable branch:

- Project: `Binance-bot-publisher-production` (`withered-cherry-74978567`), default branch `production` (`br-dry-sun-azrjwevu`), database `binance_publisher_production`, PostgreSQL 16. The DB's shared `layer1_schema_migrations` ledger uses `version`, `checksum`, `applied_at`.
- The production ledger contains `0001_onchain_storage.sql` but does not contain the current on-chain forward migration set `0002`–`0015`. Other entries are publication/Layer 1 migrations (`0001_publication_storage.sql`, `0002_claim_verification_runs.sql`, `0003_layer1_run_lease.sql`, `0004_layer1_discovery_store.sql`). The Module 9 runtime's read-only migration verifier will fail closed because current checked-in on-chain migration files are not present in the production ledger.
- Read-only `information_schema.tables` inventory found only six on-chain tables: `layer1_onchain_asset_mappings`, `layer1_onchain_ingestion_blocks`, `layer1_onchain_ingestion_checkpoints`, `layer1_onchain_observations`, `layer1_onchain_solana_slot_journal`, `layer1_onchain_transfer_events`. Missing required current Module 9 objects include ingestion pages, page acceptance/lifecycle, quarantine, project-domain associations/events, scoped worker leases, Alchemy CU buckets and provider request-rate buckets.
- Roles observed: `binance_publisher_app` is non-superuser and cannot create databases/roles or bypass RLS; `binance_publisher_owner` has elevated owner capabilities. The current `binance_publisher_app` has DELETE grants on all six existing on-chain tables and UPDATE grants on the append-only mappings/observations, conflicting with the checked-in least-privilege matrix. The new lease/quota/rate tables do not exist, so their grants cannot pass the runtime role audit.
- This is an actual production blocker, not a reason to patch production in place. No production migration, grant, role, schema, data or environment change was performed. The production database must remain NO-GO until a production-derived disposable clone is brought to the exact migration/role contract, restore-tested, and separately approved for production migration.

## 8. Publication production profile — 7 December 2026

The disposable publication profile includes `0007_publication_acceptance_receipts.sql`, whose header explicitly limits it to isolated disposable acceptance. Production must not execute that file. The production application nevertheless requires the same minimal canonical acceptance-receipt table for crash recovery. A separate production profile now exists at `layer1/migrations/publication_postgresql_production/`:

- It retains exact byte-for-byte source copies of publication migrations `0001`–`0006` and `0008`–`0010` so the shared migration ledger can verify historical checksums.
- It omits disposable-only `0007` and supplies `0011_production_acceptance_receipts.sql`, the production forward migration for the same minimal typed receipt schema. It stores only the canonical fields used by receipt integrity/recovery, not raw provider responses, credentials, or request headers.
- It includes `0005_validation_chronology.sql`, which is also absent from the current production ledger and is required for current validation chronology behavior.
- It includes `0012_publication_media_runtime_grants.sql`, which first revokes inherited/default direct privileges from `binance_publisher_app` on the new media/receipt tables and validation sequences, then grants exactly the runtime matrix: intents SELECT/INSERT/UPDATE; receipts and acceptance receipts SELECT/INSERT; validation sequences USAGE/SELECT. Runtime receives no DELETE, UPDATE on immutable receipts, or sequence UPDATE.
- It includes `0013_publication_migration_ledger_runtime_readonly.sql`, which revokes all direct runtime privileges on the migration ledger and grants SELECT only.
- `layer1.publication_postgres_production` provides read-only exact-database verification and an apply path that requires `binance_publisher_production`, a NOLOGIN `binance_publisher_migrator` role, a separate non-elevated login, and explicit membership allowing `SET ROLE`.
- `scripts/apply_production_publication_migrations.py` defaults to plan-only. Mutation requires `--apply`, a change reference, a backup/restore-drill reference, exact production environment allowlists, and the dedicated role. The database/role checks remain authoritative; references alone do not establish that backup or restore gates passed.
- The scheduled media recovery job now verifies against the production profile. It will fail closed until all production-profile migrations are present with exact checksums.

This profile is code-reviewed and unit-tested only. It has not yet been rehearsed on a fresh production-derived clone, and production still lacks the dedicated migrator role. No production DDL was executed. Production remains NO-GO pending fresh-clone rehearsal, backup/PITR restore drill, lock/downtime review, role/grant acceptance, and exact operational approval.


### Fresh production-derived clone rehearsal — 7 December 2026

- Initial rehearsal branch `blocker3-prod-profile-rehearsal-2026-12-07` (`br-hidden-wildflower-az1lxf71`) was created directly from the approved production branch `br-dry-sun-azrjwevu`. A final clean rehearsal branch was then created from the same production parent after tightening runtime grants: `blocker3-prod-profile-final-rehearsal-2026-12-07` (`br-fragrant-darkness-az7nfldw`). Production branch was not modified.
- Confirmed the clone began from the production baseline: five ledger rows, with none of the six production-profile forward migrations applied.
- On the final clean clone, applied the exact production-profile SQL statements for `0005`, `0006`, `0008`, `0009`, `0010`, `0011`, `0012`, and `0013` in one transaction under the same publication migration advisory lock. The final `0013` ledger-privilege migration was run as the rehearsed migration login -> migrator role chain. This was a disposable-clone SQL rehearsal; it did not exercise the local psycopg runner against Neon.
- Final clone ledger has 13 rows. All eight production-profile forward migrations are recorded; disposable-only `0007_publication_acceptance_receipts.sql` is absent. All eight stored SHA-256 values match the checked-in production-profile SQL files.
- All three required media/acceptance tables exist. The media receipt, media intent, and acceptance receipt tables have 8/8, 11/11, and 11/11 validated constraints respectively. All 10 indexes on those three tables report `indisvalid=true` and `indisready=true`.
- Runtime ACL verification on the final clone: `binance_publisher_app` has SELECT/INSERT/UPDATE (no DELETE) on media intents; SELECT/INSERT only (no UPDATE/DELETE) on media receipts and acceptance receipts; USAGE/SELECT (no UPDATE) on both validation sequences; and SELECT only on `layer1_schema_migrations`. This verifies the direct-grant reset and the role matrix for these new objects.
- Both validation tables have the `validation_sequence` column; media intent has the encrypted-ticket, PUT acknowledgement, and terminal failure columns.
- Production read-only inspection found zero estimated live rows in the existing publication attempts, authorization, quota, text-validation and visual-validation tables at the time of inspection. The new media tables do not yet exist on production.
- This closes the fresh-clone SQL/schema and new-object runtime-ACL rehearsal for the curated publication profile. It does not close production role ownership/grants for existing objects, restore drill, maintenance-window, lock-timeout, or runtime acceptance gates. The dedicated production migrator role is still absent. Production remains NO-GO and unchanged.


### Dedicated migration-role rehearsal — 7 December 2026 (disposable clone only)

- Added `scripts/provision_production_migration_roles.sql.template` for owner-controlled provisioning. It creates a NOLOGIN, non-elevated migrator; transfers ownership of the two validation tables and migration ledger; grants only schema USAGE/CREATE and REFERENCES on the three referenced publication tables; creates a separate NOINHERIT login; and revokes the temporary legacy-owner membership before commit. The login password is deliberately not present in the template and must be set separately in the approved secret manager/secure console.
- Rehearsed this exact role pattern on the final disposable clone only. `binance_publisher_migrator` is NOLOGIN with no SUPERUSER/CREATEDB/CREATEROLE/BYPASSRLS; it has schema USAGE/CREATE, owns `content_draft_validation_results`, `visual_validation_results`, and `layer1_schema_migrations`, and has REFERENCES on `publication_authorizations`, `publication_quota_reservations`, and `publication_attempts`. It is not a member of the elevated legacy owner role.
- `binance_publisher_migration_login` is LOGIN + NOINHERIT with no elevated cluster attributes and is a member of the migrator role. The clone session successfully SET ROLE'd through the login to the migrator and performed a transactional ALTER TABLE probe. Temporary owner-to-login membership used for the test was revoked before commit.
- Production roles were not created or changed; no production password or connection string was generated. The role template is ready for owner execution only after explicit approval and secret-manager setup.
- Production apply preflight now verifies exact role ownership, schema privileges, foreign-key REFERENCES privileges, NOLOGIN migrator state, non-elevated login state, and absence of membership in the elevated legacy owner role. It fails closed if any check is missing.

### Production-only Neon bootstrap — 10 December 2026 (partial; NO-GO)

Target account: `Binance bot only production`; Neon project `Binance-bot-production-only` (`billowing-wildflower-89660878`), PostgreSQL 18.7, `aws-ap-southeast-1`.

Safe additive bootstrap performed on the primary `production` branch (`br-damp-bird-bi3ouq70`):

- Created the application database `binance_publisher_production`, owned by `neondb_owner`.
- Created `binance_publisher_migrator` as NOLOGIN/non-elevated with `USAGE, CREATE` on `public`.
- Created `binance_publisher_migration_login` as LOGIN/NOINHERIT/non-elevated and granted SET-only membership in the migrator.
- Created `binance_publisher_app` as LOGIN/NOINHERIT/non-elevated with database CONNECT and schema USAGE only; no table grants were issued on the primary branch.
- SQL catalog verification: all three application roles are non-superuser, NOCREATEDB, NOCREATEROLE and NOBYPASSRLS; migrator is NOLOGIN; migration login can SET the migrator; application role is not a migrator member. The legacy `binance_publisher_owner` role is absent on this fresh project.
- A new branch `production-bootstrap-rehearsal-2026-12-10` (`br-gentle-union-biv0xe42`) was created from the updated primary branch. It is a clean, empty-schema clone for the fresh-bootstrap rehearsal; no migrations were applied to the primary branch.

Separate PostgreSQL 18 rehearsal evidence on branch `bootstrap-pg18-rehearsal-2026-12-10` (`br-round-feather-biwljo07`):

- 28/28 checked-in migration files (15 on-chain + 13 curated production-publication) have exact SHA-256 matches in the shared migration ledger.
- 50/50 public tables and 9/9 sequences are owned by `binance_publisher_migrator`.
- The application role's direct table and sequence privileges match the checked-in runtime grant matrix; the application role is not a member of the migrator, and the migration login has SET-only migrator membership.
- This is rehearsal evidence on a separate branch, not proof that the primary production branch has the schema.

Remaining blockers on the primary production branch:

- `binance_publisher_production` currently has **0 public application tables and 0 sequences**; none of the 28 migrations has been applied there.
- The two LOGIN roles have no passwords configured yet; no production connection URI or runtime secret was provisioned to Render/GitHub.
- The Free plan already had its single manual snapshot (`pre-bootstrap-baseline-2026-12-10`, LSN `0/1B85660`, 08:32 UTC). A restore drill succeeded into isolated branch `snapshot-restore-drill-2026-12-10` (`br-purple-water-bi258ud1`); it correctly restored the pre-bootstrap state, where the application database did not yet exist. A second manual snapshot was rejected (`snapshots limit exceeded`). Automatic snapshot schedule is not configured; project PITR history is 6 hours. The post-bootstrap branch clone `br-gentle-union-biv0xe42` preserves the current empty-database/role-skeleton state separately.
- Neon organization is on the Free plan; branch protection is unavailable on this plan. The production branch remains unprotected.
- The migration runner's preflight assumed the legacy `binance_publisher_owner` role always exists. A TDD regression exposed this fresh-project incompatibility. The preflight now treats that legacy role as optional via a `LEFT JOIN pg_roles`, while retaining both membership-denial checks whenever the role exists. Focused tests: 36 passed. Full repository suite: 2,001 passed, 105 skipped, 0 failures; compileall and `git diff --check` passed.

**Verdict remains NO-GO.** The primary branch has only an empty target database and role skeleton. The one existing pre-bootstrap snapshot has been restore-tested, but it is not a post-bootstrap backup and there is no recurring snapshot schedule. Neon documents Launch as the minimum paid plan that adds protected branches, up to 7 days of history and 100 manual snapshots; Free is capped at 6 hours and one manual snapshot. Upgrade to Launch (or higher) is therefore required before the next production gate. Do not apply schema migrations or connect production services until the required backup/restore evidence, retention/branch-governance controls, role-password custody, TLS identity/host allowlist, migration rehearsal on the new clean clone, and approved change-window gates are satisfied.

### Free-plan cost-control adaptation — 10 December 2026

The owner explicitly requires the production database to remain on Neon Free; no plan upgrade is authorized or assumed.

- Verified current Free organization quota from Neon: 100 CU-hours per project/month, 1 GiB logical branch size, 10 branches/project, 6-hour PITR history. Current project usage at inspection was ~1,556 compute seconds and ~98,657 bytes egress; primary database logical size is ~32 MB, with 0 public application tables before schema bootstrap.
- Capped the primary production compute `ep-aged-breeze-bi2hrvmm` to min=max 0.25 CU and named it `production-free-tier-025cu`. Set project default compute limits to min=max 0.25 CU so newly created branches do not default to 2 CU. This trades peak throughput for longer Free compute allowance; monitor usage and latency before enabling production workload.
- Neon rejected changing the suspend interval on this Free account (`modifying the suspend interval is not permitted on this account`). Current endpoint reports `suspend_timeout_seconds=0`; do not infer a custom timeout from that value.
- Neon rejected automatic snapshot schedule creation (`backup schedule creation is not enabled for this project`). The one pre-bootstrap manual snapshot was restore-tested successfully; a second manual snapshot is blocked by the Free snapshot limit. Do not claim Neon scheduled backups are enabled.
- Existing repository workflow `.github/workflows/daily-database-backup.yml` already provides daily encrypted off-site `pg_dump` to private Backblaze B2 using `age` and `rclone`; existing B2 secrets and backup configuration variables are present. The last observed scheduled run on 2026-12-09 completed successfully against the *old* endpoint. Its current `BACKUP_EXPECTED_HOST` is `ep-soft-violet-azqkllcn.c-3.ap-southeast-1.aws.neon.tech`, not the new production-only endpoint.
- Created a dedicated least-privilege `binance_backup_reader` role on the new production DB using Neon read-only provisioning. It is a LOGIN role with no superuser, CREATEDB, CREATEROLE, or BYPASSRLS. Its password exists but the GitHub DSN has not been switched: the new `BACKUP_POSTGRES_DSN` must be set to this role on `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech`, database `binance_publisher_production`, with `sslmode=verify-full&channel_binding=require`; `BACKUP_EXPECTED_HOST` must match that host. The credential update could not be safely completed in the current remote secret handoff.
- After the schema migrations are applied, explicitly grant `SELECT` on all migrator-owned tables/sequences to `binance_backup_reader` and establish default privileges under the migrator role before treating `pg_dump` as a complete application backup. Current database has no application tables, so the backup role cannot yet be validated against application data.

**Free-plan operating model:** rely on external encrypted daily backups (B2) plus GitHub branch protection/review gates and isolated migration branches; retain the 6-hour PITR as a short rollback aid, not the only backup. Production stays NO-GO until the B2 DSN is repointed and a fresh encrypted backup + restore drill succeeds on the new target, all 28 migrations are applied/verified in a disposable clone, app/runtime roles and grants are complete, and TLS/identity checks pass.

## 2026-12-11 — Fresh production-only Neon bootstrap execution

The isolated production-only Neon project `billowing-wildflower-89660878`, primary branch `br-damp-bird-bi3ouq70`, database `binance_publisher_production` was initially empty. The fresh-bootstrap path was exercised first on the isolated rehearsal branch `br-gentle-union-biv0xe42`, then applied to the production primary branch after the rehearsal completed.

Production database bootstrap result:

- PostgreSQL 18.7; exact database identity confirmed as `binance_publisher_production`.
- Applied 15 on-chain migrations and 13 curated production publication migrations (28 ledger entries). The disposable-only publication migration `0007_publication_acceptance_receipts.sql` is absent.
- 50 public base tables and 9 sequences exist; all 59 objects are owned by `binance_publisher_migrator`.
- `binance_publisher_migration_login` remains non-inheriting and has SET-only membership in the NOLOGIN migrator. The temporary owner SET option used for bootstrap was returned to its original false state; the `cloud_admin`-granted owner membership remains unchanged.
- `binance_publisher_app` has the curated runtime grant matrix: no schema CREATE, no migration-owner membership, no TRUNCATE/REFERENCES/TRIGGER, and only two DELETE table grants. Migration ledger access is SELECT-only.
- `binance_backup_reader` has SELECT on all 50 existing tables and 9 sequences. Migrator default privileges grant SELECT only on future tables and sequences. Future-object grants were exercised on the rehearsal branch with temporary probe objects that were dropped in the same transaction.
- PUBLIC has no table/sequence ACL grants beyond schema USAGE; application runtime role cannot update sequences.
- GitHub PR #62 fresh-bootstrap changes are on commit `ddc94fe41f47495611b9606193ec38586247f9bb`; hosted executable checks passed (7 pass, 1 intentionally skipped run-agent job).

This establishes the production database schema/role bootstrap, not complete application production readiness. Still outstanding: authenticated app-role connection from the deployed Render service, end-to-end application acceptance, B2 encrypted-dump restore drill using the authorized offline AGE identity, and final recovery/RPO/RTO/change-control acceptance. No production application publishing is authorized by this database bootstrap alone.

### 2026-12-11 — CMS worker database and Render connection

The separate Binance CMS announcement-worker schema was also bootstrapped on the same production database, using the worker's checked-in `SCHEMA_SQL` and the exact `001_initial_schema`, `002_ingestion_receipts`, and `003_receipt_observations` migration checksums. The resulting objects are owned by `binance_publisher_migrator`:

- `binance_announcement_events`
- `binance_announcement_worker_state`
- `binance_announcement_receipt_observations`
- `binance_announcement_schema_migrations`
- `binance_announcement_events_id_seq`

Dedicated non-elevated `binance_announcement_worker` and `binance_announcement_importer_prod` roles were provisioned. Worker grants are narrow: INSERT plus selected identity-column reads on events, append-only receipt inserts plus conflict-key reads, and worker-state SELECT/INSERT/UPDATE. It cannot read event title/body or receipt JSON, cannot CREATE in public, and has no migrator membership. Importer grants are SELECT-only on the event and receipt ledgers. The earlier `binance_announcement_importer` role was disabled for login; use the new `_prod` role for the production importer connection.

Render account `3rd render 3500`, service `binance-cms-announcement-worker` (`srv-dbrr6ctg1s2s73dbi0cg`) was updated to use the new production `binance_announcement_worker` connection string and deployed commit `47db1ad64ea17e0cddbdf8ec1776b998bc3e3314`. Deploy `dep-dcdik5mq1p3s73e0mgf0` is LIVE. Runtime logs confirm the Binance CMS WebSocket connected and the worker announced read-only ingestion active. Database state is `LISTENING`, with no persistence errors; no announcement has yet arrived during this observation window.

A second encrypted B2 backup was completed after both the main schema and CMS worker schema existed:

- GitHub Actions run `48664746420` — SUCCESS.
- Expected database/host/role matched the production-only Neon target and `binance_backup_reader`.
- B2 `postgres/daily` check: 0 differences, 1 matching file.
- Object: `binance_publisher_production-20261210T224047Z.dump.age`.

Remaining integration gate: repository secret `ANNOUNCEMENT_DATABASE_URL` is still present with its prior update date (2026-11-14). It must be replaced in GitHub Actions secrets with the production connection string for `binance_announcement_importer_prod`; the connector/CLI path available in this session cannot safely transfer a generated credential into GitHub secret storage. Do not reuse the disabled `binance_announcement_importer` role. Also outstanding: actual B2 decrypt/restore drill with the authorized offline AGE identity, importer end-to-end run, and final RPO/RTO/change-control acceptance. Database schema and Render CMS worker connection are live, but this does not authorize Square publishing.

### 2026-12-11 — Production CMS importer least-privilege correction

A live catalog/privilege audit found that the dedicated production login `binance_announcement_importer_prod` had `LOGIN` enabled but was missing its intended read grants. The checked-in generic `001_runtime_role_grants.sql` targets the non-login role name `binance_announcement_importer`, so the production alias was not covered. This was corrected on the production branch with an owner-scoped transaction and committed as the reproducible script `scripts/production/announcement_importer_prod_runtime_grants.sql`.

The script temporarily enables `SET` for `neondb_owner` on `binance_publisher_migrator` within the transaction, applies the importer allowlist, resets the active role, revokes the temporary membership grant, and commits. The production importer now has `USAGE` on `public` and `SELECT` only on `binance_announcement_events` and `binance_announcement_receipt_observations`; it has no schema CREATE, table INSERT/UPDATE/DELETE, sequence privileges, or migrator membership. The separate CMS worker retains its narrow INSERT/identity-column reads and worker-state upsert permissions.

Regression coverage: `tests/test_announcement_importer_prod_runtime_grants.py` has 3 passing tests for transaction/role boundary, broad-privilege revocation, and the exact two-table SELECT allowlist. This script is production-only and contains no credentials.

### 2026-12-11 — Production source-to-ledger checksum reconciliation

A second read-only audit compared every applied production ledger checksum against the SHA-256 of the exact checked-in migration bytes. All 15 on-chain migrations and all 13 curated publication migrations matched their production ledger checksums (28/28); the disposable-only `0007` publication receipt migration is absent from the production manifest/ledger. The three CMS migration checksums were also recomputed from the exact `MIGRATIONS` SQL exports in `announcement-worker/src/migrate.js` and matched the production CMS ledger (3/3). No migration was re-applied or modified during this reconciliation.

The production database inventory is 54 base tables and 10 sequences, all owned by `binance_publisher_migrator`. Its default ACLs grant `binance_backup_reader` SELECT on future tables and sequences only. The CMS importer's corrected role was re-audited: SELECT only on the two CMS import ledgers, no DML, sequence, CREATE, or migrator membership. Worker and main app runtime grants remain within their intended least-privilege boundaries.

### 2026-12-11 — Production readiness verification and remaining credential/DR gates

The production importer privilege correction and source-to-ledger verification were followed by local regression runs: Python repository suite **2,005 passed, 104 skipped, 0 failed**; the three new production importer grant tests and four fresh-migration runtime grant tests passed; CMS Node suite **69 passed, 1 skipped, 0 failed**. The CMS PostgreSQL integration test was skipped because a disposable `TEST_POSTGRES_DSN` was not configured; the production database was not used as a test fixture. The CMS dependency audit identified `ws@8.22.2` (high severity, GHSA-37g9-w4hg-h9qr); a compatible lockfile-only resolution to `ws@8.23.2` was applied, after which `npm audit --omit=dev` reported zero vulnerabilities. The lockfile change must be deployed to Render only after this PR is reviewed/merged or the CMS service branch is deliberately updated.

Credential gate is unchanged and explicitly unfulfilled: production roles `binance_publisher_app` and `binance_announcement_importer_prod` currently have no password authentication configured (Neon reports `authentication_method=no_login`). Repository secrets `POSTGRES_DSN` (last updated 2026-11-17) and `ANNOUNCEMENT_DATABASE_URL` (last updated 2026-11-14) still exist but their values are not readable through the available GitHub connector; `BINANCE_ANNOUNCEMENT_DATABASE_URL` is absent. No production passwords have been generated for these roles and no action workflow has been enabled. The available GitHub integration is read-only and provides no Actions secret-write operation; credential transfer through the remote shell is not an approved route. The three secrets must be set through GitHub's secure Actions Secrets UI using connection strings generated in Neon for the exact production runtime roles, without posting any credential in chat. Keep `BINANCE_AGENT_ENABLED` and CMS ingestion disabled until those connections and a disposable-database runtime acceptance pass.

Encrypted B2 upload is verified, but decrypt-and-restore is not. The AGE private identity remains offline with its custodian; the actual B2 restore drill and measured RPO/RTO are still outstanding. The Render CMS worker's last observed heartbeat pong was 2026-12-10T23:36:14Z; service deploy remains LIVE, but the latest available log page contains no later heartbeat and the production event table has not recorded a received/persisted announcement. Recheck before relying on continuous ingestion.

**Decision: production schema bootstrap and least-privilege DB configuration are complete; full runtime/DR production eligibility remains NO-GO.** No Square publishing is authorized by this work.

### 2026-12-11 — Branch governance and recovery-control limits confirmed

GitHub `main` branch protection was verified and tightened. It now requires strict up-to-date status checks for all seven production-relevant CI contexts: Isolated PostgreSQL integration acceptance, Mocked Module 9 validation (no live providers), mocked-announcement-tests, mocked-safety-tests, postgres-security-integration, pull-request-safety, and python-layer1-tests. The existing one-approval review requirement, stale-review dismissal, enforce-admins, and conversation-resolution settings remain enabled. PR #62's current head `fba95d598bc521dfaff187907ed5542d36420347` passed all seven checks; the run-agent job remains intentionally skipped. The PR is still Draft/Open and has not been merged.

Neon Free-plan production branch governance remains weaker: attempting to set `br-damp-bird-bi3ouq70` protected was rejected by Neon (`Protected branches aren't available on your current plan`). The project has four branches total (production plus two migration rehearsals and one restored snapshot-drill branch), below its 10-branch cap. The only manual snapshot is still `pre-bootstrap-baseline-2026-12-10`; it predates the schema bootstrap and was restored to the isolated snapshot-drill branch. A second manual snapshot was rejected at the Free-plan limit and the automatic snapshot schedule is empty. PITR history is 6 hours. No snapshot was deleted or overwritten.

The off-site B2 backup currently runs once daily at 03:30 UTC. Its freshness workflow runs at 06:07, 12:07, 18:07 and 23:07 UTC and allows a latest object up to 36 hours old. This is not evidence of a guaranteed 1-hour off-site RPO. Neon PITR may provide a shorter recovery point while the 6-hour history window is available, but measured restore RTO and coverage outside that window are not proven. Do not report the existing daily B2 schedule as satisfying the 1-hour RPO target. Any higher-frequency backup schedule requires an explicit storage/transaction-cost review before enabling.

The CMS dependency fix (`ws@8.23.2`, zero npm audit findings, 69/70 Node tests passing with one PostgreSQL test skipped) was pushed to the Render service's configured feature branch as commit `f028ada01b95fc870dfdd50a2ecf4ff959798cf7`. The branch head is confirmed, but Render's deployment list still shows the previous live deployment at `47db1ad64ea17e0cddbdf8ec1776b998bc3e3314`; the new commit has not yet appeared as a deployment. Do not treat the vulnerability fix as live until a new Render deploy for `f028ada` reaches LIVE and its build/runtime logs pass.

**Production database decision remains NO-GO for runtime/publishing:** schema and role ACLs are bootstrapped and verified; production app/importer logins lack passwords, required GitHub Actions database secrets are stale/missing, B2 decrypt-and-restore with the offline AGE identity is unperformed, RPO/RTO are not evidenced, and the Neon Free plan cannot protect the production branch or schedule automatic snapshots.

### 2026-12-11 — Password-enabled runtime roles provisioned

The two passwordless production runtime roles have now been initialized with server-generated temporary passwords inside a PostgreSQL `DO` block; no password value was returned in query output. Neon role-password reset then issued and stored new random passwords for `binance_publisher_app` and `binance_announcement_importer_prod`. Neon reports `authentication_method=password` for both. A role-scoped SQL session test connected as each exact role to `binance_publisher_production`, and confirmed neither can CREATE in `public` or join `binance_publisher_migrator`. This verifies that the password-backed role authentication path works through the Neon integration, not yet from the external GitHub Actions runners with verified TLS.

The three GitHub Actions DB secrets remain a distinct deployment gate because the available GitHub connector exposes repository/PR operations but no Actions-secret write API, and the secret values are intentionally not exposed through chat or shell output. The operator must set `POSTGRES_DSN` (app role), `ANNOUNCEMENT_DATABASE_URL` (importer role), and `BINANCE_ANNOUNCEMENT_DATABASE_URL` (CMS workflow DB connection) through GitHub's secure Actions Secrets interface using the Neon-generated role connection details. Required runtime feature variables remain unset/disabled until those secrets are in place and external DB/TLS acceptance has passed.

Render service auto-deploy did not create a new event/deployment after the lockfile fix was pushed to its configured branch. The service remains on live commit `47db1ad64ea17e0cddbdf8ec1776b998bc3e3314`; pushed branch head is `f028ada01b95fc870dfdd50a2ecf4ff959798cf7`. Thus the vulnerable dependency update is verified locally and in Git but not yet verified as deployed. Do not report the production Render worker as patched until its deployment commit advances and becomes LIVE.

### 2026-12-11 — Fresh off-site backup and exact runtime-secret role mapping

A new full encrypted backup was manually dispatched after the runtime role password provisioning: GitHub Actions run `48676046701` completed successfully and uploaded `binance_publisher_production-20261210T234952Z.dump.age` to the configured private B2 daily prefix. A follow-up freshness monitor run `48676231615` passed and reported that exact object at `age_hours=0.01`. This verifies the current dump is present and fresh; it does not substitute for an AGE decrypt-and-restore drill or prove the daily schedule meets the 1-hour RPO target.

The runtime secret-to-role mapping is exact and must not be conflated:
- `POSTGRES_DSN` → `binance_publisher_app` (writable publication/agent app role).
- `ANNOUNCEMENT_DATABASE_URL` → `binance_announcement_importer_prod` (read-only importer role; SELECT only on the two CMS event/receipt ledgers).
- `BINANCE_ANNOUNCEMENT_DATABASE_URL` → `binance_announcement_worker` (worker producer role; narrow event/receipt inserts and worker-state privileges; this is the role already connected through Render's `DATABASE_URL`).

Live GitHub secret-name metadata shows `POSTGRES_DSN` last updated 2026-11-17, `ANNOUNCEMENT_DATABASE_URL` last updated 2026-11-14, and no `BINANCE_ANNOUNCEMENT_DATABASE_URL`. Values remain unreadable and were not disclosed. The three runtime role-password-backed Neon connections were established/recovered on the production branch; direct Neon role-scoped queries authenticated as `binance_publisher_app`, `binance_announcement_importer_prod`, and `binance_announcement_worker` against `binance_publisher_production`. Those checks verify database authentication/permissions through Neon integration, not external GitHub-runner TLS. The Render CMS worker's DB secret is already set for `binance_announcement_worker`.

The non-secret repository variable `BINANCE_CMS_RECEIPT_ACTIVE_KEY_ID` had been missing. Its only trusted CMS key ID was `cms-render-2026-v1`; this exact value was added through GitHub's Actions Variables API and read back for verification. `BINANCE_CMS_RECEIPT_TRUSTED_KEY_IDS` already equals `cms-render-2026-v1`, and `BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON` exists (secret value not read). This repairs the non-secret active-key binding but does not enable GitHub CMS ingestion. `BINANCE_CMS_INGESTION_ENABLED` is still unset/false; `BINANCE_AGENT_ENABLED` and `PERSISTENCE_BACKEND` are also not configured to activate agent runs. Keep both GHA pipelines disabled until the three exact database secrets are rotated to production connection details and an external TLS acceptance passes.

PR #62 (`aa94019411c66ddbca959eaf6c1457afb0b716e3`) was moved from Draft to Ready for Review after all seven required CI checks passed. The PR remains OPEN/unmerged with `REVIEW_REQUIRED`; the repository currently lists only the owner account as collaborator and has no CODEOWNERS file, so a separate authorized reviewer must be added/provide the required approval. No self-approval or branch-protection bypass was attempted.

### Connection-string TLS normalization note

Neon-generated role connection strings from the API were inspected without printing credentials: they target `binance_publisher_production`, contain the correct role username/password, and currently default to `sslmode=require&channel_binding=require`. Before putting the app or read-only importer DSN into `POSTGRES_DSN` or `ANNOUNCEMENT_DATABASE_URL`, use `sslmode=verify-full&channel_binding=require`; the publication runtime preflight explicitly requires both. For `BINANCE_ANNOUNCEMENT_DATABASE_URL`, `.github/scripts/prepare-neon-database-url.mjs` accepts a Neon `sslmode=require` URL only for the exact `binance_announcement_worker` role and upgrades it to `verify-full` before the worker starts. Never pass the publisher or importer role to that worker URL binding.
