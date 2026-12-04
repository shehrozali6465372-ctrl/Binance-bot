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

## Blocker #2 — production migration / backup / rollback authorization package (5 December 2026)

**Disposition: PLAN PREPARED FOR OWNER APPROVAL — NOT AUTHORIZED FOR PRODUCTION EXECUTION.** This section is limited to Blocker #2. It does not close or alter any other blocker.

### A. Pinned target and release scope

- Approved target identity (Blocker #1): Neon project `Binance-bot-publisher-production` (`withered-cherry-74978567`), branch `production` (`br-dry-sun-azrjwevu`), database `binance_publisher_production`, proxy host `c-3.ap-southeast-1.aws.neon.tech`.
- Candidate repository release at plan preparation: branch `work/main-reconciliation-2026-12-03`, commit `dffa2ad6d39b380f205c1a0645d9d9e6763458be`. This is a planning snapshot, not a production release authorization. Recompute the release SHA and both migration-directory manifests after PR review/merge; never reuse this SHA if source changes.
- Migration scope to reconcile: 15 on-chain SQL files and 10 publication SQL files (25 source migrations total at this snapshot). The two directories share `layer1_schema_migrations`; each directory is applied as its own runner transaction with its advisory lock. Do not fabricate or replay the historical orphan migration `0002_onchain_worker_leases.sql`.

### B. Backup prerequisites and evidence boundary

- Intended backup destination: private Backblaze B2 bucket `binance-w2e-db-backups-2026`; encrypted `age` custom-format `pg_dump`; 14-day daily-object retention. Backup workflow is currently committed only on the draft continuation PR branch and is not active; no production backup object has been uploaded or restore-tested as of this plan.
- Backup connection must use the dedicated read-only `binance_backup_reader`, direct Neon endpoint, `sslmode=verify-full`, and `channel_binding=require`. Never use the application or migration-owner DSN.
- Scheduled backup workflow may become active only after its PR is reviewed/merged and a controlled default-branch dispatch succeeds. Acceptance requires object existence, read-scoped download, decryption with the offline age identity, restore to a disposable PostgreSQL database, schema/data integrity checks, and recorded duration. A green workflow alone is not DR acceptance.
- Neon PITR retention and an exact named restore point have not been independently verified in this work item. The previously observed six-hour branch history setting is not accepted as a backup/restore guarantee. Before any production migration, record the actual Neon PITR window, selected restore timestamp/identifier, and the operator able to execute the restore.
- Keep the age private identity offline and separately custodied; only the public recipient belongs in the backup workflow. Do not expose secret values in logs or documentation.

### C. Mandatory pre-production rehearsal gates

1. Freeze the exact candidate release SHA after review/merge; generate SHA-256 manifests for both migration directories and archive them with the change record.
2. Re-read the production ledger read-only and classify every source-only migration, orphan ledger row, and checksum mismatch. No unexplained mismatch, duplicate, or fabricated historical SQL is permitted.
3. Create a disposable Neon branch from the approved production point-in-time snapshot. Do not use the older unrelated disposable branch as a substitute for a production-derived clone.
4. Run the exact migration runner against that clone, with production-equivalent database version and approved migration identity. Apply on-chain and publication directories separately. Capture start/end times, advisory-lock acquisition, transaction results, SQLSTATEs, and final ledger/checksum report.
5. Verify all expected tables, indexes, constraints, foreign keys, sequences, append-only protections, and runtime/migrator role grants. Run the repository PostgreSQL integration suite against the clone. Rehearse application reads and publication/media receipt invariants without making external uploads or posts.
6. Measure lock duration, disk headroom, migration runtime, and connection impact. The production window and numeric `lock_timeout` / `statement_timeout` must be set from clone measurements and owner/operator approval; do not invent values in advance.
7. Restore a separate disposable database from the selected backup/PITR point. Verify schema, representative row counts, migration ledger, publication receipts, encrypted media-ticket invariants, and on-chain checkpoints. Record measured restore time and data-loss boundary.

### D. Production execution sequence — requires separate explicit go authorization

1. Confirm the named migration operator, independent restore operator, maintenance window, writer-quiescence method, communication channel, and rollback decision authority.
2. Confirm a fresh successful encrypted backup object and independently verified restore path; record the exact PITR restore point and ensure it predates the migration window.
3. Disable/quiesce all relevant writers and scheduled recovery; verify no in-flight publication/media-recovery operations. Do not enable recovery as part of this migration.
4. Re-run target guard, TLS checks, role audit, migration-ledger audit, schema/row-count preflight, and disk/connection/long-transaction checks immediately before execution.
5. Apply only the owner-approved forward migrations using the dedicated migration identity, strict TLS, configured timeouts, and one transaction per migration directory. Stop immediately on an unexpected ledger row, checksum mismatch, lock timeout, SQL error, or unexpected object shape.
6. Capture the exact resulting ledger, checksums, schema/role postflight, test results, timings, and operator sign-off before resuming any writer.
7. Resume only individually approved services after postflight passes. Keep live provider activation, media recovery, and Square publication disabled unless their own independent acceptance and activation approvals are complete.

### E. Rollback and recovery decision rules

- No checked-in down migrations exist; automatic SQL rollback after a committed migration is not promised.
- If a migration fails before commit, confirm the transaction rolled back and the ledger is unchanged. Preserve logs and stop; do not delete ledger rows or edit checksums.
- If any migration commits and postflight fails, stop writers and keep the system quiesced. The named incident/restore operator and owner must choose between a rehearsed forward-fix and PITR restore based on the recorded failure mode. Do not improvise manual reversal in production.
- PITR restore must target a separately rehearsed restore point and a verified restore procedure. Record the expected data-loss boundary and reconcile any external side effects independently; database restore cannot undo an external Binance/Square post or object-storage write.
- Resume traffic only after restore/forward-fix integrity checks and explicit owner release decision.

### F. Explicit owner decision requested

The owner is asked to approve or reject this **plan only**, including the backup/restore prerequisites, migration sequence, stop conditions, and rollback decision rules. Approval of this document would not itself authorize connecting to production, running migrations, changing roles/grants, enabling schedules, deploying, activating providers, or publishing. Those actions require a separate execution go decision after all rehearsal and operational evidence is attached.

**Current status:** Blocker #2 remains **OPEN / AWAITING OWNER APPROVAL AND BACKUP/RESTORE EVIDENCE**. No production SQL, backup upload, migration, role/grant change, deployment, or activation was performed while preparing this plan.

### Owner approval record — plan only (5 December 2026)

**Owner decision: APPROVED.** The owner explicitly approved the Blocker #2 production migration / backup / rollback plan described in this document, including its backup and restore prerequisites, disposable-clone rehearsal, migration sequence, stop conditions, and recovery decision rules.

**Approval boundary:** This is approval of the plan only. It is not permission to connect to or mutate the production database, apply migrations, change roles/grants/settings, activate the backup schedule, deploy, enable recovery, activate providers, upload media, or publish. A separate execution go decision is required after the backup/restore and rehearsal evidence is complete.

**Blocker #2 status:** The plan-approval sub-gate is **PASS**. Blocker #2 as a whole remains **OPEN / NOT CLOSED**, pending a successful encrypted backup, independently verified disposable restore drill, production-derived clone migration rehearsal, and attached acceptance evidence. No other blocker was modified or re-evaluated.

**Safety confirmation:** No production SQL, backup upload, migration, role/grant change, deployment, or activation was performed to record this approval.
