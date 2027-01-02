# Backup monitoring verification addendum — 2026-12-08

**PB-2 remains OPEN.** PR #43's missed-slot detection is merged, but live post-merge scheduled-run and alert-delivery evidence is not yet available.

## Last verified GitHub Actions evidence (checked 2026-12-07 23:14 UTC)

- Daily backup workflow: latest scheduled run `47837488637` succeeded at 14:04 UTC on Dec 7. It uploaded `binance_publisher_production-20261207T140417Z.dump.age` to B2 bucket `binance-w2e-db-backups-2026`, path `postgres/daily`. The workflow's configured daily slot is 03:30 UTC; the observed run start was 14:04 UTC and the delay is unexplained.
- Freshness monitor: latest scheduled run `47897876148` succeeded at 19:03 UTC on Dec 7 for the 18:07 UTC slot. Log reported `BACKUP_FRESHNESS=PASS`, object age 4.98 hours.
- Freshness monitor slots 06:07 and 12:07 UTC on Dec 7 were missed; 18:07 passed; the 23:07 slot had no run yet at the last check and remained within the two-hour grace window.
- Backup workflow watchdog: no scheduled runs were found; only manual runs existed. Dec 7 15:11 and 21:11 UTC slots had no scheduled run; the 21:11 slot had passed its two-hour grace deadline at the last check.
- Manual watchdog run `47712727996` failed at workflow level but its log recorded `BACKUP_ALERT_EMAIL_SENT count=1`; manual run `47716158387` succeeded. Neither proves scheduled watchdog delivery.

## Code change merged

PR #43 (`Draft: detect missed backup and watchdog schedule slots`) is merged to `main`. It adds explicit expected UTC slots and two-hour grace checks for:
- Daily backup: 03:30 UTC.
- Freshness monitor: 06:07, 12:07, 18:07, 23:07 UTC.
- Watchdog: 03:11, 09:11, 15:11, 21:11 UTC.

The latest run-history query after the merge still showed no post-merge scheduled run for these workflows. The watchdog cannot prove its own scheduled delivery until a scheduled run actually executes; the separate hourly monitoring task remains an external check.

## Recovery and retention gates still open

- B2 lifecycle configuration was read back as 14-day hide plus one additional day before deletion. Actual expiry of an aged backup object has not yet been observed.
- Latest full restore evidence remains the Dec 6 09:16 UTC backup. The Dec 7 14:04 UTC backup object has not been independently restored.
- Production Neon PITR history is 6 hours; the production branch has no automatic snapshot schedule and no listed snapshots.
- Approved recovery targets are RPO ≤1 hour and RTO ≤4 hours. A measured restore drill against the newest backup and PITR/WAL continuity proof remain required.

Do not close PB-2 until scheduled backup/freshness/watchdog runs and scheduled alert delivery are evidenced, the newest backup is restored in isolation, the RPO/RTO drill passes, and the B2 expiry event is observed. No manual workflow dispatch or test email was used for this verification.

---

## Setup guide and historical verification

# Daily PostgreSQL backup to Backblaze B2

## Current implementation status

The scheduled/manual GitHub Actions workflow and fail-closed backup runner are merged to the repository default branch and active. The production read-only role, GitHub secret names, and public configuration variables have been verified. A controlled production backup completed successfully on 2026-12-04 UTC, and the uploaded ciphertext was independently compared against the local encrypted artifact using `rclone check --one-way`.

The runner pins the database name, host, TLS mode and dedicated database role before it starts `pg_dump`; writes a mode-0600 temporary `.pgpass` file so the DSN/password never appear in process arguments; writes a custom-format dump to temporary storage; encrypts it with `age`; uploads only the encrypted object to the private B2 bucket; and permanently removes current daily objects older than 14 days after a successful upload. It also uses the GitHub workflow's serialized concurrency group plus a per-UTC-day B2 completion marker: before `pg_dump`, the runner checks for `backup-complete-YYYYMMDD.txt`; after encrypted upload and `rclone check` both succeed, it writes the marker containing the verified backup filename. A later scheduled or fallback-dispatched run for that UTC date reads the marker and skips a second database export. Marker-list/read errors fail closed before `pg_dump`. The marker shares the `postgres/daily` prefix and is subject to the same 14-day cleanup; it is coordination metadata, not a backup object.

The daily fallback workflow passes its exact `recovery_slot_utc` to the backup runner. When a recovery crosses UTC midnight, the completion marker remains bound to the original missed slot date while the encrypted archive filename retains its actual upload timestamp. This prevents a recovery for yesterday from writing today's marker and causing today's scheduled run to skip. The hourly workflow deliberately does not require a daily recovery slot; it continues to use the current UTC date for its marker.

Do not substitute `POSTGRES_DSN`, `binance_publisher_app`, the migration owner, or a production write-capable account.

## Backblaze bucket and application key

- Bucket: `binance-w2e-db-backups-2026`
- Visibility: Private (verified in console)
- Bucket encryption: Enabled (verified in console)
- Object Lock: Disabled (verified in console)
- Existing application key name: `binance-w2e-backup`
- Existing application key is restricted to this bucket (verified in console), but its capabilities include additional bucket-administration permissions. Owner explicitly chose to keep and use this existing key rather than create a new one. The workflow uses only list/read/write/delete file operations; it does not call bucket-administration APIs.
- Required capabilities used: list files, read files (restore verification), write files and delete files (14-day cleanup).
- Keep the application key secret out of chat, source control and logs.

The dashboard option **“Keep prior versions for 14 days”** governs older versions of the same object; it does not expire uniquely named daily backup objects. The workflow therefore runs `rclone delete --min-age 14d` against the dedicated `postgres/daily` prefix and sets `RCLONE_B2_HARD_DELETE=true`, so current unique backup objects older than 14 days are permanently deleted rather than hidden and retained for another 14 days. The bucket lifecycle setting remains useful for any prior versions created by a same-name overwrite. Verify hard-delete and age filtering against disposable test objects before treating retention as accepted. Never enable Object Lock for this bucket while automatic deletion is required.

## Verified GitHub repository variables

- `BACKUP_EXPECTED_DATABASE` = `binance_publisher_production`
- `BACKUP_EXPECTED_HOST` = exact Neon production database hostname
- `BACKUP_AGE_RECIPIENT` = generated age public recipient
- `B2_BUCKET_NAME` = `binance-w2e-db-backups-2026`

All four values were checked against expected values without printing the public recipient.

## Authenticated backup manifests — new RPO integrity gate (21 December 2026)

The prefix contains one rolling schema-v2 `backup-rpo-manifest.json` index. Each record binds its exact filename and UTC snapshot time to the pinned production database/host, encrypted object byte size, local SHA-1, and B2's immutable per-version file ID. The complete index is authenticated with HMAC-SHA256 using an independent 256-bit key. B2 large-file SHA-1 metadata is uploader-supplied and is not treated as an independently verified content digest. Therefore, immediately after upload the backup writer downloads that one new archive once, computes SHA-1/size from the returned bytes, and confirms the B2 file ID remained unchanged across the read-back. The monitor then compares each candidate's signed file ID, SHA-1 metadata and size against B2 inventory. A replacement upload under the same name receives a new immutable file ID and fails closed without downloading the entire 24-hour archive history on every monitor run. RPO coverage is calculated only from signed snapshot times; B2 `ModTime` and unsigned filenames are not accepted as proof.

**Required new GitHub Actions repository secret:** `BACKUP_MANIFEST_HMAC_KEY`. Generate a unique 32-byte key in a trusted local terminal (for example, `openssl rand -hex 32`) and store the 64-character hex value directly in repository Settings → Secrets and variables → Actions. Do not paste it into chat, source control, workflow logs, artifacts, or the B2 bucket. It must be independent of the B2 application key and AGE identity. The same secret is injected only into the Python backup and freshness processes; it is explicitly excluded from their `rclone`, `psql`, `pg_dump`, and `age` child-process environments.

The hourly and daily backup workflows upload the encrypted archive, independently read it back and hash the downloaded bytes, bind its immutable B2 file ID in the signed index, and remotely compare the archive/index before writing the completion marker. Both workflows share the same GitHub concurrency group, preventing concurrent index updates from overwriting each other. The freshness workflow verifies the index signature and B2 file ID/hash metadata/size before accepting RPO coverage. A missing, invalid, mismatched, unsigned, replaced, renamed, or stale index record fails closed.

**Rollout consequence:** existing archives have no authenticated sidecars. After the new code is enabled, the rolling 24-hour RPO monitor cannot pass until a full authenticated 24-hour history plus a valid pre-window anchor has accumulated. Expect an initial fail-closed warm-up of approximately 25 hours after the first signed backup. Do not waive this warm-up or claim RPO acceptance from legacy filename-only backups.

The legacy rolling-manifest HMAC key remains long-lived and is not automatically rotated. Do not replace it as an ordinary secret refresh: existing manifest records signed by the old key will fail verification. Manifest-key rotation still requires a separately reviewed re-signing/compatibility procedure and a fresh authenticated-history warm-up.

## Per-archive signed receipts and independent B2 reconciliation (22 December 2026)

Each newly uploaded archive now receives an adjacent `<archive-name>.receipt.json` object only after the encrypted archive has been independently downloaded and its local/read-back size, SHA-1 and SHA-256 agree, and the immutable B2 file ID is unchanged across the read-back. The receipt is signed with domain-separated HMAC-SHA256 and binds: exact archive filename, UTC snapshot time, pinned database and host, encrypted byte size, locally computed SHA-256, immutable B2 file/version ID, `VERIFIED` outcome, verification timestamp, retention days, and signing key ID. The receipt is uploaded before the rolling compatibility index and daily completion marker; a failed receipt upload therefore cannot produce a successful completion marker. `rclone check` includes the receipt object.
Read-only B2 operations in the backup writer (inventory/list, marker/index reads, archive read-back and remote comparison) use at most three attempts with capped exponential backoff and jitter for transient network/provider failures; authentication/permission failures are not retried. B2 mutations disable high-level retries (`--retries 1`) to avoid creating duplicate B2 versions after an ambiguous upload response, while retaining ten low-level retries for transfer-level recovery. A failed/ambiguous write fails the job closed; it is not converted into a success marker, and the independent version-aware reconciler detects duplicate/orphaned evidence.

The rolling schema-v2 `backup-rpo-manifest.json` remains in place during migration for legacy archive compatibility. It is no longer intended to be the sole source of archive evidence: a separate read-only reconciliation workflow validates per-archive receipts against version-aware B2 inventory (`--b2-versions`) and flags missing, duplicate, altered/replaced, expired, orphaned and retention-mismatched objects. Manifest-only legacy archives are accepted as legacy evidence only while their signed index record and B2 object/version still match; they are reported separately and are not silently upgraded to receipt-backed status. The reconciliation command only lists and reads B2 objects. It does not write, delete, hide, overwrite, or change retention.
Rclone renders older B2 object versions with a `-v<UTC-upload-timestamp>` suffix before the file extension. The reconciler explicitly detects those version-suffixed archive and receipt objects as anomalies rather than mistaking them for ordinary current objects. Rclone documents that `--b2-versions` is read-only and disallows file writes while enabled; the workflow performs only `lsjson` and `cat` operations in that mode.
The reconciler does not download every archive on every run. It verifies the signed receipt and compares the exact current B2 immutable file/version ID and byte size; the receipt SHA-256 was computed from the local encrypted artifact and a separate full B2 read-back at upload time. This detects object replacement/version drift without repeatedly transferring the full backup set. It is not a claim that every archive is re-hashed end-to-end during each inventory reconciliation.

### Receipt signing and rotation model

- Compatibility mode uses the existing `BACKUP_MANIFEST_HMAC_KEY` as receipt key ID `legacy-manifest-v1`. This avoids an unreviewed secret rotation or an unconfigured key cutover.
- Optional future receipt rotation uses `BACKUP_RECEIPT_HMAC_KEYRING_JSON` (Actions secret: JSON object mapping key IDs to 64-character/32-byte hex keys), `BACKUP_RECEIPT_ACTIVE_KEY_ID` (repository variable), and `BACKUP_RECEIPT_TRUSTED_KEY_IDS` (comma-separated repository variable). During overlap, trusted IDs must include both `legacy-manifest-v1` and the new active key ID. Remove an old receipt key only after its receipts are outside the retention window and a successful independent reconciliation proves no required receipt depends on it.
- The existing manifest key remains separately available for legacy index verification. No key value is logged or exposed. No new receipt keyring secret or variables have been provisioned by this code change.

### Read-only reconciliation credentials — owner action still required

The workflow `.github/workflows/reconcile-b2-backup-receipts.yml` supports both scheduled and manual read-only reconciliation. It is scheduled at 17 and 47 minutes past each hour (10 minutes after the existing 30-minute backup slots) and shares the `binance-production-db-backup` concurrency group so it cannot inspect an archive/receipt pair while the writer is between uploads. Both triggers remain fail-closed behind `BINANCE_BACKUP_ENABLED=true` and the separate repository variable `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`. Receipt reconciliation uses the existing dedicated read/list-only B2 restore credentials `B2_RESTORE_APPLICATION_KEY_ID` and `B2_RESTORE_APPLICATION_KEY`; the workflow must not use the writer-capable `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY` for verification. The restore key is documented as dedicated read/list-only, but its actual bucket restriction and exact capability set have not been independently verified; before enabling reconciliation, verify that its scope supports the workflow's `rclone lsjson --b2-versions` and `rclone cat` operations. The separate manual bucket lifecycle/Object Lock audit may require `readBucketRetentions`; the restore key's capability set for that audit has not been proven, so a dedicated read-only audit key with retention-read capability remains an open requirement. The reconciliation opt-in remains false until the read-only probe, signing-key configuration, and live verification are complete.

Receipt and archive retention is declared as 14 days, with a one-day reconciliation grace for B2 lifecycle processing of hidden versions. This is application-side policy, not proof of actual B2 lifecycle configuration or expiry. The separate read-only bucket configuration audit and observed aged-object expiry remain required before retention can be accepted. Object Lock and bucket lifecycle settings were not changed.

## Verified GitHub repository secrets

- `BACKUP_POSTGRES_DSN` = present; value intentionally not read
- `B2_APPLICATION_KEY_ID` = present; value intentionally not read
- `B2_APPLICATION_KEY` = present; value intentionally not read

The backup DSN must use the production `binance_backup_reader` role, direct/non-pooler Neon endpoint, `sslmode=verify-full`, and `channel_binding=require`. Never use the publisher/runtime DSN.

### AGE private-identity custody policy (owner decision, 13 December 2026)

The prior offline-only storage rule is superseded by this narrowly scoped policy: the matching AGE private identity may be stored only as the GitHub Actions environment secret `BACKUP_AGE_IDENTITY_PROTECTED` in the protected `backup-restore` environment for controlled disaster-recovery use. The secret value must never be read back, printed, echoed, included in artifacts, committed, or exposed in logs; it must not be exposed in logs under any circumstance.

- Permitted use: a dedicated, manual-only restore workflow from the default branch, for decrypting a selected B2 backup and restoring it only into an explicitly disposable, isolated PostgreSQL target.
- Required gate: the workflow must target a protected GitHub Environment named `backup-restore` (or an equivalently named explicitly approved restore environment) with required manual approval by the repository owner and deployment-branch restrictions to the default branch. The workflow must fail closed if that protection is absent. An unprotected environment is not an approval gate. Because this project is operated without a third-party approver, owner self-approval is permitted; this is an explicit single-operator risk and must not be described as independent dual control.
- Secret scope: environment secret `BACKUP_AGE_IDENTITY_PROTECTED` is injected only into the single restore step, never job-wide, and never into the scheduled backup, freshness monitor, watchdog, PR, push, publishing, CMS, media-recovery, or ordinary application workflows. The repository-level secret name `BACKUP_AGE_IDENTITY` is not consumed. The private identity is not in scheduled backup: the routine backup workflow continues to receive only the public `BACKUP_AGE_RECIPIENT`.
- Runtime handling: write the identity to a mode-0600 file in a fresh temporary directory; disable shell tracing; never pass the identity as a command-line argument; do not print command environments; use `trap`/guaranteed cleanup; remove the identity file, ciphertext, plaintext dump, generated SQL and temporary credentials on every exit path. Do not upload plaintext or identity-bearing artifacts.
- Restore target: require an explicit disposable-target DSN and pinned expected host/database/role, enforce TLS hostname verification and channel binding, and reject production database names/hosts and write-capable production roles. No production restore or overwrite is permitted.
- Trigger and permissions: `workflow_dispatch` only; default branch only; minimal `contents: read` permission; no `pull_request`, `push`, `schedule`, reusable caller path, or untrusted input interpolation. Pin third-party actions to immutable commit SHAs.
- Acceptance: before using the secret, verify environment protection via GitHub API, validate the AGE identity against the configured public recipient without revealing either value, and complete a restore drill against a disposable target. Record only non-secret pass/fail evidence and object identifier.

The dedicated `backup-restore` environment was created and independently read back on 14 December 2026. It requires manual approval by the repository owner, permits self-approval as an explicit single-operator compromise, has administrator bypass disabled, and allows deployments only from branch `main`. The previous `Binance bot` environment remains unprotected and is not used.

The existing repository-level secret `BACKUP_AGE_IDENTITY` is not consumed. GitHub does not allow its value to be read back or copied programmatically. Enter the authorized identity directly as environment secret `BACKUP_AGE_IDENTITY_PROTECTED` in `Settings → Environments → backup-restore`; never paste it into chat. Remove the repository-level secret only after the environment secret is safely set.

The workflow requires a dedicated read/list-only B2 key (`B2_RESTORE_APPLICATION_KEY_ID`, `B2_RESTORE_APPLICATION_KEY`), disposable-target DSN (`BACKUP_RESTORE_POSTGRES_DSN`), and target pin variables (`BACKUP_RESTORE_EXPECTED_HOST`, `BACKUP_RESTORE_EXPECTED_DATABASE`, `BACKUP_RESTORE_EXPECTED_ROLE=binance_backup_restore`). Do not reuse the current backup key because it has write/delete capabilities. The manual-only workflow rejects production targets and non-empty databases. A PostgreSQL 18 structural restore was completed on 2026-12-22 into `binance_pg18_restore_acceptance_20261222` using `pg_restore --no-owner --no-acl`; that target is populated and must not be wiped or reused. Application-role ownership/ACL acceptance and measured RTO remain open; any further drill requires a newly provisioned empty target and explicit approval.

## Production database role

`binance_backup_reader` was created on the production database with CONNECT and SELECT on the public schema's 38 tables and 6 sequences. Verification confirmed LOGIN enabled, no SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS, public schema USAGE but no CREATE, no table write/DDL privileges, and no sequence USAGE/UPDATE privileges. Default SELECT grants for future objects were configured for the production object owner. The role authenticated successfully for a read-only metadata query.

The production database currently has one application schema (`public`); no additional application schema required grants at the time of verification.

## Workflow behavior and acceptance gates

- Schedule: daily at 03:30 UTC; manual dispatch is restricted to the repository default branch.
- No `pull_request` or `push` trigger; no secrets are exposed to untrusted PR code.
- GitHub token permission: `contents: read` only.
- No database migrations or application writes are performed.
- The encrypted dump is uploaded to B2; plaintext dump exists only in the runner's temporary directory and is removed before upload.
- A controlled `workflow_dispatch` test was completed after merge; see the live evidence section below.
- A successful job is not enough for DR acceptance. Confirm the object exists, download it with a read-scoped key, decrypt it with the offline identity, restore into a disposable PostgreSQL database, run schema/data integrity checks, and record restore time/RPO evidence.
- Confirm the cleanup behavior on disposable objects before relying on the 14-day policy. Monitor B2 storage/transactions against the free allowance.


## Blocker #2 live backup evidence (2026-12-04 UTC)

- Backup workflow is active on `main`; the job now honors the explicit `BINANCE_BACKUP_ENABLED` repository variable and runs only when it is exactly `true`. Current value was verified as `true` on 2026-12-15.
- Run `47450721015` completed with conclusion `success`: https://github.com/shehrozali6465372-ctrl/Binance-bot/actions/runs/47450721015
- Uploaded encrypted object: `postgres/daily/binance_publisher_production-20261204T235721Z.dump.age`
- Remote comparison output: `0 differences found`; `1 matching files`. This is an actual B2 remote comparison, not only a successful upload command.
- The backup workflow uses only the public age recipient; the age private identity is intentionally not stored in GitHub.
- Historical status at the 4 December evidence checkpoint: restore acceptance was OPEN. This was superseded on 6 December by the independently verified full restore of the latest backup object recorded below.
- Historical status at the 4 December evidence checkpoint: migration clone rehearsal was OPEN. The later disposable-clone rehearsal is recorded in the production migration readiness evidence; no production migrations, schema writes, or application activation were performed by this backup workflow.
## Blocker #2 continuation — restore, retention and latest backup evidence (6 December 2026)

### Latest encrypted backup

- Default-branch workflow run **47632240578** completed successfully after a manual dispatch on 6 December 2026. The default-branch restriction passed; the backup job completed successfully.
- Uploaded object: `postgres/daily/binance_publisher_production-20261206T091650Z.dump.age` (86,968 bytes from independent B2 inventory).
- Workflow log confirms B2 remote comparison: **0 differences found; 1 matching file**.
- The prior scheduled run **47520002127** also completed successfully on 5 December 2026 and uploaded `binance_publisher_production-20261205T123041Z.dump.age`.
- Current B2 daily-prefix inventory contains five timestamped encrypted backup objects (four from 4 December and one from 5 December) plus the new 6 December object; all observed objects are younger than 14 days. A disposable test object was uploaded and deleted successfully with `RCLONE_B2_HARD_DELETE=true`; a subsequent listing confirmed it absent.
- A live `rclone delete --min-age 14d --dry-run` against the daily prefix returned no candidates. Because no object is yet 14 days old, actual expiry of an aged production backup has **not** been observed. Do not mark the 14-day expiry behavior fully accepted yet.
- Backup-runner regression suite: **8 passed**.

### Independent restore acceptance

- Encrypted backup `binance_publisher_production-20261205T123041Z.dump.age` was downloaded, decrypted using the offline age identity, and restored into the explicitly disposable Neon database `binance_backup_restore_20261206` on branch `br-falling-butterfly-az03rryi` in project `orange-glade-36037611`.
- Restore command pipeline completed in **68.37 seconds** (download/decrypt/restore command duration). This is a lab restore-pipeline measurement, not a complete application failover RTO.
- Restored database read-only integrity: **38 tables, 70 indexes, 6 sequences, 5 migration rows, 0 invalid indexes, 0 unvalidated constraints**.
- Independent live-production vs restored-backup schema digests match exactly: **294 columns, 145 constraints, 70 indexes**. The same 12 selected operational table counts also match: two terminal `layer1_runs` rows (`NO_CANDIDATE_OR_BLOCKED`), five migration rows, and zero rows in the selected publication/content tables.
- The 6 December backup object has not itself been separately restored; the completed restore drill is against the 5 December object. The latest object is nevertheless confirmed uploaded and remotely compared byte-for-byte by the workflow.

### PITR and recovery-point qualification

- Production Neon project metadata still reports `history_retention_seconds=21600` (6 hours). This is the configured PITR history window, not a 14-day backup-retention guarantee.
- The manual PITR snapshot label requested 2 December 2026 15:30Z, but the restored branch metadata reports `parent_timestamp=2026-12-02T14:53:16Z`. Schema comparison at the requested 15:30Z target was empty; exact data-time/RPO interpretation remains qualified pending provider confirmation.
- Latest verified backup recovery point is **2026-12-06T09:16:50Z**. A contractual maximum RPO has not been measured or owner-approved. Daily scheduling is configured for 03:30 UTC; the 6 December backup was manually dispatched because no same-day scheduled run was present at the time of verification.

### Disposition

Backup creation, remote-object verification, one independent encrypted restore drill, schema/data spot-checks, and production-derived clone migration/role rehearsal are now evidenced. **Blocker #2 remains OPEN / NO-GO** pending live 14-day age-expiry evidence, exact PITR data-time/RPO confirmation, approved maximum RPO/RTO, latest-backup restore repetition or equivalent acceptance, and the separately authorized production migration change window. No production migration, role/grant modification, deployment, provider activation, recovery activation, or publication was performed.


**Schedule reliability caveat (6 December):** The configured cron is `30 3 * * *` (03:30 UTC), but the 5 December scheduled run was recorded at 12:30:22Z (job began at 12:30:27Z), approximately nine hours after the configured cron time. No 6 December scheduled event was visible by 09:16Z, so the 6 December backup was manually dispatched. A successful manual run proves the backup path, not reliable on-time scheduling. Add schedule-delay/missed-run monitoring and verify the next scheduled invocation before claiming the daily schedule is operationally reliable.


**Latest-object archive validation (6 December 2026):** The 6 December object `binance_publisher_production-20261206T091650Z.dump.age` was independently downloaded from B2, decrypted with the offline identity, identified as a PostgreSQL custom archive (`v1.16-0`), and passed PostgreSQL 18 `pg_restore --list` with 189 TOC entries. The temporary ciphertext, plaintext dump, and TOC file were removed at process exit; cleanup check passed. This validates archive readability, not a second full restore. The earlier PG16 restore compatibility issue was exactly one PG18-only `SET transaction_timeout = 0;` line; removing that one generated-SQL line allowed the PG16 disposable restore to complete. No other SQL was altered.


### Correction to backup-runner test provenance (6 December 2026)

The current continuation environment `/tmp/pinterest-phase10-venv/bin/python` executed `pytest -q tests/test_backup_postgres_to_b2.py`: **8 passed**. This is a real captured test result. Earlier handoff notes saying pytest was not installed referred to an older RDC environment and are superseded by this run.

### Neon-native schedule plan is not an existing configuration

Neon account inventory and `get_snapshot_schedule` were rechecked on 6 December 2026. The production branch schedule is empty; the workflow's 03:30 UTC B2 cron is the only configured daily automation. Do not describe Neon daily snapshots as configured until the project is upgraded and the separate schedule is explicitly set and verified.


### Latest 6 December backup — full independent restore acceptance (6 December 2026)

- The latest B2 object `binance_publisher_production-20261206T091650Z.dump.age` was downloaded from the private `postgres/daily` prefix and decrypted with the offline age identity in a temporary directory. The temporary ciphertext, plaintext archive, generated SQL and pgpass file were removed at process exit.
- Restore target was a **new disposable database** `binance_backup_restore_latest_20261206` on branch `blocker2-latest-backup-restore-2026-12-06`, project `orange-glade-36037611`. The existing 5 December restore database and production database were not overwritten.
- Client connection used `sslmode=verify-full`, system CA root, and `channel_binding=require`. The target was PostgreSQL 16; the source archive was produced by PostgreSQL 18 tooling. The generated SQL contained one PostgreSQL-18-only `SET transaction_timeout = 0;` statement. That single unsupported setting line was removed from the generated restore SQL; no schema or data statements were edited. The full SQL restore then completed successfully with `ON_ERROR_STOP=1`.
- Latest restore integrity: **38 tables, 70 indexes, 6 sequences, 5 migration-ledger rows, 0 invalid/unready indexes, 0 unvalidated constraints**.
- Production vs latest-restore schema fingerprints match exactly: **294 columns**, **145 constraints**, **70 indexes**; all three canonical digests match byte-for-byte.
- Production vs latest-restore selected operational/publication row counts match across 12 tables: two `layer1_runs` rows, five `layer1_schema_migrations` rows, and zero rows in the selected draft, image, publication, post, run and visual-validation tables.
- This is a second full independent restore, now against the **6 December latest backup object**. It validates archive decryptability and database restore/integrity. It does not prove a full application failover RTO, 14-day object expiry, or an owner-approved maximum RPO.
- Neon Free plan was retained. No plan upgrade, production branch setting, production schema, production role, production deployment, or production data was changed. The disposable restore branch/database are retained as evidence pending explicit cleanup authorization.

**Updated Blocker #2 disposition:** Latest-object full restore is now **PASS**. Blocker #2 remains **OPEN / NO-GO** for the still-unproven 14-day aged-object expiry, exact PITR data-time/RPO confirmation, approved RPO/RTO, reliable scheduled-run timing/monitoring, and separately authorized production migration/change window.


### Free-plan backup freshness monitor — implementation and local B2 verification (6 December 2026)

- Added `scripts/check_backup_freshness.py` and unit tests. The checker reads only the B2 object inventory, accepts only timestamped encrypted production backup objects, and fails closed for an empty inventory, malformed matching object timestamp, stale latest object (>36 hours), or modification timestamp more than five minutes in the future.
- Added `.github/workflows/monitor-database-backup-freshness.yml`: daily at **06:00 UTC**, plus manual dispatch restricted to the repository default branch. Permissions are `contents: read`; it uses the existing bucket-scoped B2 credentials and does not connect to PostgreSQL or read production data. A failed check produces a failed GitHub Actions run; notification delivery depends on repository/user GitHub notification settings and is not independently configured here.
- Local live B2 inventory check on 6 December: **PASS**. Latest object was `binance_publisher_production-20261206T091650Z.dump.age`, B2 modification time `2026-12-06T09:17:16Z`, age approximately **1.07 hours** at check time.
- TDD evidence: freshness unit tests **7 passed**; backup creation + freshness focused tests **14 passed**; complete current checkout test suite **46 passed**; `compileall` and `git diff --check` passed.
- The monitor workflow is committed on the continuation branch only. GitHub scheduled workflows run from the repository default branch; this monitor is **not active** until the branch is merged into the default branch. No merge or production activation was performed.
- The 36-hour threshold is a missed-backup detector with tolerance for observed GitHub schedule delays; it is not proof that the 03:30 UTC backup workflow starts exactly on time. It may detect a missed daily backup on the next monitor run rather than immediately.

**Blocker #2 update:** latest backup full restore = PASS; live B2 freshness check = PASS; monitoring implementation/tests = PASS but not yet active on default branch. Blocker #2 remains **OPEN / NO-GO** pending default-branch activation and observed scheduled monitoring, real 14-day aged-object expiry, exact PITR data-time/RPO confirmation, owner-approved RPO/RTO, and production change-window authorization.


### Critical B2 lifecycle configuration audit — 6 December 2026

The bucket lifecycle was queried read-only through the Backblaze B2 Native API `b2_list_buckets` using the existing scoped application key. The actual bucket `binance-w2e-db-backups-2026` is private and reports exactly one lifecycle rule:

```json
{
  "daysFromHidingToDeleting": 14,
  "daysFromUploadingToHiding": null,
  "daysFromStartingToCancelingUnfinishedLargeFiles": null,
  "fileNamePrefix": ""
}
```

Interpretation:
- `daysFromUploadingToHiding=null` means the rule does **not** hide current uploaded backup objects after an age threshold.
- `daysFromHidingToDeleting=14` deletes versions only after they have already been hidden (for example, by replacement or explicit hide).
- The empty prefix applies this hidden-version deletion rule to the **entire bucket**, not just `postgres/daily/`.
- Current backups use unique timestamped filenames, so daily uploads do not replace/hide prior daily objects. Therefore this lifecycle rule does **not** prove or implement automatic 14-day expiry for current timestamped backups.
- The earlier `rclone delete --min-age 14d --dry-run` returned no candidates; that was not proof of a configured expiry policy.

**Retention acceptance: FAIL / OPEN.** Do not represent the current bucket lifecycle as 14-day retention. No lifecycle rule was changed in this audit. A corrected policy must be explicitly designed to scope to `postgres/daily/`, specify whether retention is measured to hide or permanent deletion, account for B2's daily lifecycle processing, and preserve any non-backup objects in the bucket. Bucket lifecycle mutation is withheld pending explicit owner approval because the current empty prefix affects all hidden versions across the bucket.

Official semantics: Backblaze states that `daysFromUploadingToHiding` also hides the most current version, while `daysFromHidingToDeleting` applies only to already hidden versions. See Backblaze's Lifecycle Rules documentation.

**Updated Blocker #2 disposition:** Backup archive creation, latest full restore, schema/data spot checks and live B2 freshness verification remain PASS. The 14-day retention requirement is now explicitly **FAIL / OPEN** because the configured rule does not age-hide unique current backup objects. PITR data-time/RPO, approved RPO/RTO, and production migration/change-window authorization remain OPEN. No production data, Neon settings, or B2 lifecycle settings were modified.


### B2 lifecycle retention rule corrected and API read-back verified (6 December 2026)

- Owner explicitly approved replacing the existing broad empty-prefix rule with a backup-prefix-only rule.
- Before mutation, the bucket was re-read by `b2_list_buckets` with the scoped `bucketId`; account-wide listing returned 401 because the key is bucket-restricted, while bucket-specific lookup succeeded. Bucket identity was confirmed as `binance-w2e-db-backups-2026`, type `allPrivate`, revision 3.
- Using `b2_update_bucket` with `ifRevisionIs=3`, the prior lifecycle rule was replaced with exactly one rule: `fileNamePrefix=postgres/daily/`, `daysFromUploadingToHiding=14`, `daysFromHidingToDeleting=1`. The bucket remains private.
- Update response reported revision 4. A separate fresh authorization and bucket-specific read-back confirmed the exact prefix and day values at revision 4. **API configuration verification: PASS.**
- This rule causes current objects under `postgres/daily/` to become hidden after 14 days; hidden versions become deletion-eligible after one additional day, with actual processing performed by B2's lifecycle service (daily processing means exact permanent deletion time is not guaranteed). The rule no longer applies to other prefixes in this bucket.
- This API read-back proves the rule is configured; it does not yet prove an aged production backup has actually been hidden/deleted. Continue to treat observed age-expiry as OPEN until an object passes the lifecycle threshold and its state is observed. Do not delete or overwrite a real backup to manufacture that evidence.
- No backup objects were manually deleted. No production database, Neon setting, GitHub workflow activation, deployment, or application publication was changed by this B2 lifecycle update.


### Owner-approved recovery objectives (6 December 2026)

- Owner approval recorded for **RPO <= 1 hour** and **RTO <= 4 hours**.
- These are required service objectives, not evidence that the current implementation meets them.
- Neon production project metadata was re-read after approval: history retention is 21,600 seconds (6 hours); the production branch has no automatic snapshot schedule. The 6-hour history window is a provider configuration fact, not a successful point-in-time recovery drill or a guarantee of exact data-time restoration.
- The latest B2 backup object uploaded on 6 December 2026 at 12:56:34Z is `binance_publisher_production-20261206T125634Z.dump.age`. Its upload and B2 remote comparison succeeded. This specific object has not yet had a separately evidenced full disposable restore.
- A separate 6 December object `binance_publisher_production-20261206T091650Z.dump.age` has a documented full disposable restore, with matching schema fingerprints and selected operational table counts. That prior restore does not establish the restore status of the 12:56Z object.
- The 1-hour RPO is not satisfied by the daily B2 backup schedule alone. It requires verified PITR/WAL coverage or another recovery mechanism with a measured maximum recovery-point gap of no more than one hour.
- The 4-hour RTO remains unproven until a timed end-to-end recovery drill includes provisioning/branch selection, restore or PITR, integrity checks, application connection cutover rehearsal, and validation within four hours.
- No production schema, data, branch protection, deployment, provider activation, or publication setting was changed for this approval.
- **Disposition remains OPEN / NO-GO** until both objectives are demonstrated, the exact PITR target semantics are confirmed, 14-day B2 expiry is observed, and the separately authorized production change window is approved.

### Missed daily backup recovery — implementation in review (15 December 2026)

- PR #145 merged the same-day recovery override: routine scheduled/manual runs continue to honor a verified UTC-day completion marker; only an explicit boolean `recovery_run=true` can bypass it and create a new timestamped encrypted archive. The override does not disable encryption, target pinning, TLS verification, remote object verification, or marker update.
- A follow-up watchdog change is being prepared to detect the exact daily `03:30 UTC` slot after its existing two-hour grace, check GitHub Actions run history, and dispatch the daily encrypted backup workflow with the exact slot identity. It must not dispatch when a scheduled run was already observed in the grace window or when a tagged recovery run is already pending/completed.
- **Production side-effect gate:** automatic backup dispatch is disabled by default and requires the repository variable `BACKUP_AUTO_RECOVERY_ENABLED=true`. This variable is intentionally not set by this code change. Enabling it authorizes a read-only production database export and a new encrypted B2 object; obtain explicit owner authorization before setting it. The workflow dispatch is restricted to the default branch and validates the exact `03:30 UTC` slot input.
- This recovery mechanism improves response to a missed daily backup; it does not change the daily schedule, does not create hourly backups, and does not establish RPO <= 1 hour. The daily B2 archive remains insufficient by itself for the approved one-hour RPO. Neon Free PITR/WAL data-time continuity and the isolated rehearsal remain unproven.
- The GitHub Actions watchdog still cannot independently detect its own missed scheduler executions. A separate independent scheduler/monitor and independently delivered alert remain an open requirement; no new paid service or external account is configured here.

A separate manual-only workflow, `.github/workflows/b2-readonly-key-probe.yml`, verifies the actual scope of `B2_RESTORE_APPLICATION_KEY_ID` / `B2_RESTORE_APPLICATION_KEY` through B2 Native API v4 authorization metadata and performs read-only version listing plus receipt/manifest reads. It never writes or deletes B2 objects and does not enable receipt reconciliation. Run it on `main` before setting `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`; review its reported bucket, prefix, and capability list first.
