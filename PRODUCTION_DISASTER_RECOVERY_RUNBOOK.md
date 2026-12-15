# Production Disaster-Recovery Runbook

**Status: DRAFT — production cutover NOT AUTHORIZED.** This runbook defines the production-like recovery rehearsal that must precede any real disaster-recovery cutover. It does not authorize a production restore, credential change, service deployment, or traffic switch.

## 1. Current source topology (verified 2026-12-15)

The authoritative source is Neon project `billowing-wildflower-89660878`, branch `production`, database `binance_publisher_production`.

Read-only source inventory:

- 54 public base tables and 10 public sequences; all 64 relations are owned by `binance_publisher_migrator`.
- 28-entry migration ledger; source/restore comparison already passed for schema fingerprint, migration ledger, exact per-table row counts, public-table content fingerprints, all 10 sequence states, large-object count and extension inventory.
- 428 columns, 609 constraints and 111 indexes in the accepted schema fingerprint comparison.
- No public views/materialized views/foreign tables, user routines, RLS-enabled/forced tables, policies, or non-internal triggers were present in the 2026-12-15 read-only catalog check.
- The accepted role boundary is: `binance_publisher_migrator` NOLOGIN/non-elevated; `binance_publisher_migration_login` LOGIN/NOINHERIT/non-elevated with exactly SET-only membership in the migrator; `binance_publisher_app`, CMS worker/importer and `binance_backup_reader` are separate non-elevated runtime identities.
- Neon may retain exactly one owner bootstrap membership: `neondb_owner` → `binance_publisher_migrator`, grantor `cloud_admin`, ADMIN=true, INHERIT=false, SET=false. This is the accepted PostgreSQL 16+ CREATEROLE bootstrap edge. Do not revoke it. The migration-login membership remains ADMIN=false, INHERIT=false, SET=true.

The current backup archive is a PostgreSQL custom-format dump created by `scripts/backup_postgres_to_b2.py` using `pg_dump --format=custom --no-owner --no-acl`. The archive intentionally contains no ownership or ACL restoration metadata. Restore must therefore establish ownership and runtime ACLs explicitly.

## 2. Non-negotiable safety boundary

1. The existing `scripts/restore_postgres_from_b2.py` remains disposable-only. It pins an empty target, requires `binance_backup_restore`, refuses the production host/database, and restores with `--no-owner --no-acl`. Do not weaken or repurpose it.
2. Do not run a restore against the current production database or overwrite an existing database. Every rehearsal uses a newly created, isolated, disposable target pinned by project, branch, host, database and role identity.
3. Do not use `scripts/production/role_ownership_handoff.sql` for the current production topology. It is a legacy 44-table transfer from `binance_publisher_owner`; the current accepted source has all 54 tables and 10 sequences owned by `binance_publisher_migrator` and uses Neon `neondb_owner` as the provider-managed database owner.
4. Do not store DSNs, passwords, AGE identities, B2 keys, or signing keys in this document, source control, command-line arguments, or chat. Use a protected `PGPASSFILE` (0600) and approved secret manager.
5. Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false` throughout rehearsal. No publisher, CMS, provider write, or media recovery action is part of a database restore drill.

## 3. Disposable production-like rehearsal sequence

### A. Pin and validate the recovery point

- Select one verified encrypted B2 archive and record its object name, UTC timestamp, size, checksum, daily-slot marker and AGE recipient fingerprint. Do not expose the private AGE identity.
- Verify the archive's B2 object and marker independently; verify the protected AGE identity derives the configured recipient before decrypting.
- Record the PITR/WAL recovery point separately. The daily B2 archive and Neon PITR are distinct recovery mechanisms and must not be conflated.
- Create a new disposable target from an owner-approved isolated branch/project. Pin its exact host, database name, branch and expected role. Require strict TLS (`sslmode=verify-full`, system CA trust, `channel_binding=require`) and `default_transaction_read_only=on` for all preflight probes.
- Verify the target is empty and the target role has no unexpected memberships before any restore command.

### B. Provision the target role topology

Provision roles before restoring the archive; use separate credentials stored only in the approved secret manager:

| Role | Required state |
|---|---|
| `neondb_owner` | Provider-managed database owner; do not recreate or expose to application runtime. |
| `binance_publisher_migrator` | NOLOGIN; SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS all false; USAGE and CREATE on `public`. |
| `binance_publisher_migration_login` | LOGIN, NOINHERIT, non-elevated; one membership in migrator with ADMIN=false, INHERIT=false, SET=true. |
| `binance_backup_reader` | LOGIN, non-elevated; SELECT-only on restored tables and sequences; no table DML, sequence USAGE/UPDATE, schema CREATE, or migrator membership. |
| `binance_publisher_app` | Separate LOGIN, non-elevated; no migrator membership or schema CREATE; exact application ACL manifest only. |
| `binance_announcement_worker` | Separate LOGIN, non-elevated; only the CMS worker's exact table/column/sequence grants. |
| `binance_announcement_importer_prod` | Separate LOGIN, non-elevated; SELECT-only on `binance_announcement_events` and `binance_announcement_receipt_observations`; no DML, sequence, CREATE or migrator membership. |

`neondb_owner` may retain the exact provider-created ADMIN-only bootstrap membership described in Section 1. It must not inherit or SET ROLE to the migrator. Never create a password-bearing role by committing a literal password. `scripts/provision_fresh_production_migration_roles.sql.template` is a fresh-bootstrap reference for the migrator and migration login only; it does not provision every runtime role or its secret.

### C. Restore the custom archive as the migrator

The production-like method is to connect as the dedicated SET-only migration login and tell `pg_restore` to `SET ROLE` to the NOLOGIN migrator. The exact PostgreSQL 16/18 behavior is covered by `tests/integration/production_like_restore_role_topology.sh`.

1. Verify `pg_restore --list` succeeds before connecting to the target.
2. Supply connection fields through protected environment/PGPASSFILE (not a password-bearing DSN argument):

```bash
export PGHOST='<pinned-disposable-host>'
export PGPORT='5432'
export PGDATABASE='binance_publisher_production'
export PGUSER='binance_publisher_migration_login'
export PGPASSFILE='<protected-pgpass-file>'  # mode 0600
export PGSSLMODE='verify-full'
export PGCHANNELBINDING='require'
export PGSSLROOTCERT='/etc/ssl/certs/ca-certificates.crt'

pg_restore \
  --role=binance_publisher_migrator \
  --no-owner --no-acl \
  --exit-on-error --single-transaction \
  '<verified-decrypted-custom-archive.dump>'
```

The target must be a newly created empty database whose `public` schema grants USAGE/CREATE to the migrator. The migration login must be able to SET (but not inherit) the migrator role. `--no-owner --no-acl` matches the actual backup format; `--role` makes the restored tables/sequences owned by the migrator rather than the login or backup-reader role. Stop if the target identity, TLS, emptiness, role attributes, or SET-only membership is not proven.

### D. Reapply exact runtime ACLs

After the archive restores successfully:

1. As `binance_publisher_migration_login`, apply `scripts/production/fresh_migration_runtime_grants.sql`. It enters `SET LOCAL ROLE binance_publisher_migrator`, applies the reviewed application table/sequence ACL matrix, grants `binance_backup_reader` SELECT on current tables/sequences, and installs future-object SELECT-only default privileges for the backup reader.
2. As the database/schema owner, apply `announcement-worker/migrations/001_runtime_role_grants.sql` in one transaction after the CMS worker/importer roles exist. This establishes the worker's narrow column/sequence access and importer read-only table access.
3. As `neondb_owner`, apply `scripts/production/announcement_importer_prod_runtime_grants.sql` and require its internal exact bootstrap-membership assertion to pass. Its temporary owner SET grant is revoked before commit; the provider's ADMIN-only bootstrap row remains with SET/INHERIT false.
4. Do not run the legacy `role_ownership_handoff.sql`; do not broadly grant all privileges or make the app/worker/importer members of the migrator.

### E. Post-restore acceptance gates

All checks are read-only after the restore and grants are complete:

- Migration ledger: exactly 28 expected entries and exact SHA-256 checksums for both migration directories.
- Inventory: 54 public tables, 10 sequences, 428 columns, 609 constraints, 111 indexes, and matching schema fingerprint.
- Data: exact per-table row counts and public-table content fingerprints match the selected source recovery point.
- Sequences: all 10 `last_value`/`is_called` pairs match the selected source recovery point.
- Extensions/large objects: expected `plpgsql:1.0`; zero large objects.
- Ownership: all 54 tables and 10 sequences owned by `binance_publisher_migrator`.
- Privileges: application grants exactly match `scripts/audit_onchain_postgres_roles.py`; backup reader SELECT-only; CMS worker/importer grants match their reviewed scripts; no unexpected PUBLIC grants or runtime role memberships.
- Role boundary: migrator NOLOGIN/non-elevated; migration login LOGIN/non-elevated and SET-only; app/worker/importer/backup-reader non-elevated and no migrator membership; owner bootstrap membership exact and not SET/INHERIT.
- Schema object inventory: compare views, routines, triggers, policies, RLS flags, types, extensions and large objects to the source. The 2026-12-15 source catalog check found zero public views/routines/policies/RLS-enabled tables/non-internal triggers; any future nonzero inventory requires explicit ownership and ACL mapping before restore.
- Connection acceptance: strict TLS/hostname verification, channel binding, exact database and role identity, read-only behavior, and CMS receipt signer/importer HMAC verification. Use a dedicated DR-test secret scope and a separate manual-only acceptance workflow/runner invocation. Do not reuse or overwrite production secrets: `production-db-connection-acceptance.yml` reads the three production DSNs and therefore tests production, not the disposable DR target.
- Application recovery: restore the service configuration from approved secret management, start only isolated test services, and verify health, read-only paths, CMS event/receipt replay, idempotency and failure recovery. Do not enable production publishers or ingestion.

### F. Measure RPO and RTO

Record UTC start/end timestamps for archive selection, download, AGE validation/decryption, restore, grants, audits, service configuration, and application acceptance. The full recovery interval—not only `pg_restore` runtime—must be <=4 hours. The selected recovery point must be <=1 hour old to meet the RPO target. Current once-daily B2 backups (observed 22.82–26.42-hour gaps) do not meet RPO <=1 hour; a 36-hour freshness monitor PASS is not RPO proof. PITR/WAL recovery must be separately rehearsed and its exact recovery timestamp recorded.

## 4. Evidence already available vs. still required

**Already verified:** encrypted B2 archive restores into a separate disposable PostgreSQL 18 target; source and restored target match for schema, ledger, all 54 table row counts/content fingerprints, all 10 sequence states, zero large objects and extension inventory. PostgreSQL 16 and 18 CI now also proves a backup-reader custom dump can be restored by a SET-only migration login using `pg_restore --role`, with table/sequence ownership assigned to the NOLOGIN migrator and backup-reader SELECT-only grants re-established.

**Not yet verified:** a full production archive restored through this production-like role topology on a newly approved disposable target; full runtime ACL/role recreation on that target; end-to-end application recovery; PITR/WAL recovery; RPO <=1 hour; full RTO <=4 hours; B2 14-day expiry; and accountable alert receipt/acknowledgement. The existing disposable restore must not be altered to simulate this; obtain an explicit owner-approved new disposable target and change window first.

## 5. Production cutover — separate authorization required

A real disaster-recovery cutover is a distinct change, not an automatic consequence of a passing rehearsal. It requires: an owner-approved incident/change record; selected recovery point; successful full rehearsal; measured RPO/RTO; independent verification of the target identity and all role/ACL/data checks; approved service secret and endpoint switch; explicit rollback point; named operator and verifier; and explicit owner GO. Never overwrite the current production database. Keep publishing, CMS ingestion and media recovery disabled until the final application and publication gates are independently approved.
