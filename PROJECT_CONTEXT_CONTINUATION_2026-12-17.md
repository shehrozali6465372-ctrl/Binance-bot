# Project continuation checkpoint — 2026-12-17

This is an append-only continuation note for the Binance Square Write-to-Earn Agent. It supplements `PROJECT_CONTEXT.md`; it does not replace earlier checkpoints. All timestamps below are UTC.

## 1. Code changes merged

### PR #170 — safe Render media-monitor failure diagnostics
- PR: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/170
- Merge commit: `d64ae12f12d665cb1d9af979580950e4ee1bc481`
- Added fixed reason-code mapping for known read-only target guards in `scripts/recover_media_upload_tickets.py`.
- Both monitor exception paths now log the exception type and a bounded reason code only; raw exception text is never logged.
- Added tests for guard mapping and redaction of unknown exception text.
- Local verification: focused tests 12 passed; full repository suite 2,219 passed, 107 skipped, 0 failures; compileall and git diff check passed.
- The code is merged but NOT deployed to Render. The currently verified live Render deployment remains `dep-dchsajc0916s73ed2o5g`, built from old commit `1056b70ae142fdded6cfb7d338efded5527f4d68`. Render auto-deploy is OFF.

### PR #171 — serialize B2 freshness checks with backup exports
- PR: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/171
- Merge commit: `2ceb7fa44e0945315b3614b2967969e2b49e9245`
- Changed `.github/workflows/monitor-database-backup-freshness.yml` to share the existing `binance-production-db-backup` concurrency group with daily and 30-minute backup workflows; `cancel-in-progress: false` remains.
- Added exact concurrency-group regression test in `tests/test_hourly_backup_rpo.py`.
- Local targeted regression suite: 64 passed; compileall and git diff check passed.
- PR CI for exact reviewed head passed all active checks, including PostgreSQL 16/18, Module 9 mocked validation, Python layer1, security, announcement-worker, and safety checks. The run-agent job was skipped by its explicit pull-request condition.
- The purpose is to prevent a read-only B2 freshness check from racing an in-progress encrypted backup upload. It does not guarantee that GitHub's best-effort schedule dispatches every interval.

## 2. Verified backup incident and recovery evidence

### Proven schedule race
- Scheduled 30-minute backup run `50003248059` started at `2026-12-17T07:43:23Z`; its log confirmed encrypted archive upload and B2 verification at approximately `07:44:37Z`: `binance_publisher_production-20261217T074405Z.dump.age`.
- Scheduled freshness check `50003295574` started at `07:43:42Z`, before that upload finished, and failed because the prior archive was 22,402 seconds old (>1 hour).
- This proves a concurrency race between the distinct backup and freshness groups. PR #171 serializes these workflows.

### Manual recovery / current B2 evidence
- Existing authenticated GitHub CLI was used to dispatch the existing 30-minute encrypted backup workflow on `main`; this was not a new workflow or a DB migration.
- Backup run `50044469948` completed successfully. Its job log confirms the encrypted archive `binance_publisher_production-20261217T114121Z.dump.age` was uploaded and verified at about `11:41:51Z`.
- Read-only freshness run `50044705930` completed successfully at about `11:42:38Z`; the 1-hour B2 freshness check passed.
- The database export used the existing read-only backup role. No production database writes or schema changes were performed. The only external write was the encrypted backup object in the private B2 backup prefix.

### Remaining scheduled-RPO uncertainty
- At the time of this checkpoint, the latest observed scheduled 30-minute backup was still the `07:43Z` run; the later `11:41Z` archive was manually dispatched.
- One successful manual backup plus one read-only freshness check proves the current object was fresh at that observation time, not sustained 30-minute cadence or continuous RPO <=1 hour.
- GitHub schedule dispatch was delayed/irregular during this investigation. Keep scheduled-run monitoring active and do not claim continuous RPO acceptance until a sustained sequence of scheduled backup runs and corresponding fresh B2 checks is observed.
- Do not enable automatic hourly backup recovery without the separate owner authorization; `BACKUP_AUTO_RECOVERY_ENABLED` was blank/false during the verified watchdog run.

## 3. Render monitor state

- Existing Cron service: `crn-dc67756c6qcc73bao9gg`, `binance-media-upload-recovery`, every 15 minutes, auto-deploy OFF.
- Latest known deployed revision remains `1056b70ae142fdded6cfb7d338efded5527f4d68`; PR #170 diagnostics are not deployed.
- The earlier run at `2026-12-17T11:20:30Z` failed with a generic `RuntimeError`. The exact failing guard remains unknown because the safe reason-code code has not been deployed and observed.
- The local read-only DB monitor test passed against the allowlisted production database using the read-only role and system CA bundle. This does not prove that Render's runtime/environment passes the same checks.
- Next diagnostic step, only after the separately approved Render deployment/configuration stage: deploy the merged diagnostic code without changing `MEDIA_RECOVERY_ENABLED=false`, trigger/observe one Cron run, and inspect the safe `reason_code` log. Do not activate media recovery.

## 4. Open production blockers — still NO-GO

1. **Render runtime diagnosis:** PR #170 merged, not deployed; exact RuntimeError cause still unknown.
2. **Scheduled backup RPO:** the 30-minute schedule has not yet demonstrated sustained delivery. Manual recovery was successful but is not scheduled-cadence proof.
3. **B2 least-privilege key rotation:** dedicated bucket/prefix-scoped writer and read-only audit keys remain open. Do not revoke or overwrite broad existing keys until replacements are created and verified.
4. **PITR RPO:** <=1-hour PITR recovery-point objective remains unproven with deterministic production markers or sustained measurements.
5. **Alert delivery:** prior SMTP acceptance was recorded, but end-to-end mailbox delivery was not confirmed.
6. **Neon role-membership issue:** the historical `cloud_admin`-granted role membership must be re-verified before marking resolved; no current proof was collected in this continuation.
7. **Production acceptance:** passing isolated PostgreSQL 16/18 CI and a disposable restore do not by themselves certify all production schema/ACL/ownership semantics or production release readiness.

## 5. Non-negotiable safety state

- Production remains **NO-GO**.
- Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`.
- No publishing, CMS ingestion, media recovery activation, production migration, credential rotation, Render deployment, or production DB write is authorized by this checkpoint.
- A code merge or successful backup job is not a production release authorization.
- Preserve existing worktrees and evidence; do not reset, clean, repeat migrations, or duplicate completed work.


## 6. Render diagnostic deployment — 2026-12-17 11:53 UTC

- After the safe reason-code patch was merged in PR #170, Render Cron deploy `dep-dchsq11ksfps73ac7q3g` was triggered manually and reached `live` at approximately `11:52:58Z`. It deployed main commit `fbbb9034bea8d0d201c2e3c87d3c3a60089779ff`.
- A diagnostic-only Cron run `crn-dc67756c6qcc73bao9gg-1797508394` started at `11:53:14Z` and failed at `11:53:34Z`.
- Its sanitized log is: `media monitoring failed closed: error_type=RuntimeError reason_code=database_connection_settings_invalid`.
- Source verification: this reason code maps only to the `RuntimeError("production database connection settings are invalid")` raised when `conninfo_to_dict(POSTGRES_DSN)` throws during parsing. Therefore the current Render `POSTGRES_DSN` value is not parseable as a libpq connection string. The code fails before a network connection, TLS handshake, allowlist comparison, or current-database identity check. Do not diagnose this as a TLS/host/database mismatch.
- The Render entrypoint checks `MEDIA_RECOVERY_ENABLED` before it starts either child script; the child scripts did run, so the fail-closed entrypoint accepted the setting as disabled (`false`, `0`, or `no`). No media recovery/provider polling was activated.
- Independent backup watchdog at the same run: hourly backup PASS (recent manual backup exists); daily backup slot ALERT (`03:30 UTC`); freshness scheduled slot ALERT (`06:07 UTC`); backup-health alert slot ALERT (`03:11 UTC`); total 3 unhealthy workflows. These are slot/freshness alerts separate from the DSN parse failure.
- **Human action required:** in the Render Dashboard for Cron service `crn-dc67756c6qcc73bao9gg`, correct only the existing `POSTGRES_DSN` environment value by copying the exact one-line content from the already locally verified file `/tmp/render-media-monitor.dsn`. Do not paste the secret into chat. Preserve URI/keyword syntax exactly, avoid wrapping quotes or newline characters, and ensure its host/database match `POSTGRES_ALLOWED_HOST` and `POSTGRES_ALLOWED_DATABASE`; the connection string must retain `sslmode=verify-full` and `channel_binding=require`, with no `hostaddr` or `service` override.
- After the owner updates `POSTGRES_DSN`, re-run the existing Cron monitor. Expected next checks are conninfo parse, host/database allowlist, TLS/channel-binding enforcement, database identity, and aggregate-only query. Do not enable media recovery.

## 7. Current exact status after diagnostic deploy

- Render deploy `dep-dchsq11ksfps73ac7q3g`: LIVE on main commit `fbbb9034bea8d0d201c2e3c87d3c3a60089779ff`.
- Render monitor: still failing closed on `database_connection_settings_invalid`; production database access did not occur.
- GitHub main is `fbbb9034bea8d0d201c2e3c87d3c3a60089779ff`; PRs #170, #171, and #172 are merged.
- Post-merge required CI checks for PR #172 were still completing at the point of this note; latest observed PostgreSQL 16/18 and mocked safety checks were in progress. Verify before relying on them.
- Production remains **NO-GO**. Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`.


## 8. Render DSN whitespace normalization result — 2026-12-17 12:01 UTC

- PR #174 merged: `d7e3340495050cd8e5215738a1e6f5b76f255b86`. It normalizes only leading/trailing whitespace around `POSTGRES_DSN` before both `conninfo_to_dict` and psycopg `connect`; all target, TLS, channel-binding and read-only guards remain unchanged.
- Render deploy `dep-dchstq8u01pc73c6n0u0` reached LIVE on that exact commit at approximately `12:01:21Z`.
- Fresh Cron run `crn-dc67756c6qcc73bao9gg-1797508896` started `12:01:36Z` and failed `12:01:56Z`. Sanitized error remains `reason_code=database_connection_settings_invalid`.
- Therefore trimming surrounding whitespace was insufficient. The DSN value still contains some syntax/encoding/configuration issue that psycopg/libpq cannot parse. The exact offending substring is unknown because Render secret values are intentionally not retrievable.
- This still fails before any network connection/TLS handshake/allowlist/database-identity check. No production DB connection or write was made.
- The live run confirms `MEDIA_RECOVERY_ENABLED` is accepted in the disabled state. No media-ticket/provider recovery operation was activated.
- **Required owner action:** Render Dashboard → existing Cron service `crn-dc67756c6qcc73bao9gg` → Environment → edit only `POSTGRES_DSN`. Replace with the exact known-good one-line connection string from the locally verified file `/tmp/render-media-monitor.dsn`; preserve URI or keyword syntax exactly, remove any wrapper quotes/extra lines, and confirm host/database match the existing allowlist. Keep `sslmode=verify-full`, `channel_binding=require`, and do not add `hostaddr` or `service`. Never paste the secret into chat. Save and trigger the normal service deploy (or notify the operator so the existing Cron can be retested).
- After the value update, re-run the existing monitor and require these checks to progress: conninfo parse → exact host/database allowlist → TLS active → current_database identity → aggregate read-only query. Stop on any failed check.
- Independent watchdog on the same run: hourly backup PASS (recent manual backup); daily backup ALERT (03:30 UTC slot); freshness ALERT (06:07 UTC scheduled slot); health-alert workflow ALERT (03:11 UTC slot); three unhealthy workflows.
- Production remains **NO-GO**. Keep all publishing, CMS ingestion and media recovery flags disabled.


## 9. Backup reliability architecture decision — 2026-12-22

This section records the reliability direction agreed in the 2026-12-22 continuation discussion. It is an architecture decision and implementation plan, NOT evidence that the system has already been implemented or accepted for production.

### 9.1 Objective and reliability posture
- Objective: evolve the existing backup/disaster-recovery system into a failure-tolerant, independently verifiable system. Do not describe it as crash-proof; design for component failure, retries, failover, detection, and tested recovery.
- Preserve the existing Binance Square Write-to-Earn Agent architecture and all existing work. This decision applies to backup and disaster recovery; it does not authorize redesigning unrelated modules.
- Production remains NO-GO until every applicable production acceptance gate has evidence and the owner explicitly authorizes release.

### 9.2 Target architecture
1. **Primary data source:** Neon PostgreSQL, using the existing restricted read-only backup identity and verified database/host identity.
2. **Independent execution paths:** retain the existing GitHub Actions backup path and add/validate an independent fallback worker/scheduler path. Each path must have bounded retries, timeouts, observable terminal status, and idempotent dispatch. Avoid simultaneous destructive or conflicting operations.
3. **Encrypted off-site storage:** preserve encryption before upload; evaluate a separate private B2 bucket or isolated backup namespace for immutable backup objects. Do not change the existing bucket or enable Object Lock until compatibility, cost, retention, recovery, and irreversible-setting implications are reviewed and separately authorized.
4. **Per-archive evidence:** create an independently authenticated, signed receipt for each archive, binding at minimum archive identity/name, UTC snapshot time, pinned database identity, encrypted byte size, locally computed cryptographic digest, immutable B2 file/version identifier, and verification outcome. Do not make a mutable shared rolling manifest the sole source of truth.
5. **Independent reconciliation:** compare signed receipts against actual B2 object/version inventory; detect missing, duplicate, altered, expired, and orphaned objects. Preserve backward compatibility with the existing authenticated manifest during migration.
6. **Recovery assurance:** perform automated restore drills only against pinned disposable PostgreSQL targets, then validate decryption, database identity, schema, roles/ownership, constraints, indexes, row-level/application invariants, and measured recovery time. Keep production restore paths blocked.
7. **Monitoring and alerting:** monitor backup age, missing schedule slots, failed jobs, receipt/object mismatch, storage retention, restore-drill results, and alert delivery independently of the backup execution path.

### 9.3 Proposed reliability targets (not yet demonstrated)
- RPO: no more than 1 hour.
- RTO: no more than 4 hours.
- Candidate backup interval: 30 minutes, subject to load/cost and sustained scheduled-run evidence.
- Candidate freshness-monitor interval: 5 minutes, subject to rate limits and operational cost.
- These are acceptance targets, not current verified service-level performance. A successful manual backup or one passing freshness check is not proof of sustained RPO compliance.

### 9.4 Required failure handling
- Bounded exponential backoff with jitter for transient network/provider failures.
- Idempotency keys and durable dispatch/lease state to prevent duplicate work.
- Explicit upload states; never publish a success receipt until upload completion, independent read-back, digest/size validation, and B2 version identity verification pass.
- Resume/retry large uploads safely; quarantine incomplete or unverifiable artifacts.
- Fail closed on identity, TLS, encryption, signature, retention, or integrity mismatch.
- Independent watchdog must detect a missing backup even if the primary scheduler/worker is unavailable.
- Retention policy must be internally consistent: object expiry and receipt/manifest retention must not leave valid-looking records for deleted archives or delete the only recoverable copies prematurely.
- Separate least-privilege writer, read-only verifier/auditor, and cleanup credentials. Do not revoke or overwrite existing keys until replacements are provisioned and independently tested.
- Evaluate Object Lock on a new/separate bucket first. Object Lock enablement can be irreversible; retention mode, default retention, legal-hold handling, lifecycle interaction, and recovery permissions require explicit review before any mutation.

### 9.5 Implementation sequence
1. Re-verify live workflow schedules, concurrency groups, run history, scheduler state, and current B2 configuration using read-only operations.
2. Specify receipt schema, signing/key-rotation model, and legacy-manifest compatibility.
3. Add tests first for receipt creation/verification, tampering, missing/duplicate objects, retention mismatch, concurrency, interrupted upload, retry/idempotency, and clock/time-window edge cases.
4. Implement receipt-based evidence and independent reconciliation in an isolated worktree.
5. Add or validate independent failover dispatch and freshness-driven recovery without silently enabling automatic production recovery.
6. Align archive, receipt, manifest, and B2 lifecycle retention.
7. Provision and test least-privilege credentials; preserve current credentials until cutover is proven.
8. Add crash/fault-injection tests for worker termination, network loss, B2 rejection, partial/duplicate upload, corrupted archive, manifest/receipt damage, scheduler outage, and alert-delivery failure.
9. Run restore drills against disposable databases and measure RPO/RTO evidence.
10. Only after all gates pass, prepare a production change plan for explicit owner approval.

### 9.6 Safety boundaries
- This decision does NOT authorize production bucket changes, Object Lock enablement, credential rotation/revocation, production database writes/migrations, Render deployment/configuration changes, enabling automatic backup recovery, production restore, CMS ingestion, media recovery, or publishing.
- Keep existing production safety flags and restore-target guards unchanged.
- Do not claim production readiness, crash-proof behavior, sustained RPO/RTO compliance, or completed implementation until corresponding live evidence exists.
- Continue from the existing repository state; do not reset worktrees, repeat migrations, or duplicate already completed work.

## 10. Current-main production and backup re-verification — 2026-12-22 15:21 UTC

This entry supersedes earlier live-state observations where explicitly noted. It records read-only verification only; it does not authorize production changes or release.

### 10.1 Main branch and CI
- Authoritative `main` at this checkpoint: `0d84116bdea6fba3e45add62c510615fbe11b028`.
- PR #217 (actual database-owner membership audit), #218 (backup-restore environment gate), #220 (large B2 backup signed-manifest verification), #223 (production gate/scheduler context), and #227 (backup reliability architecture decision) are merged. PR #227 merge commit is the current main head.
- Current-main Phase 1 Safety Tests run `51091331990` completed SUCCESS on exact head `0d84116bdea6fba3e45add62c510615fbe11b028`: mocked safety suite, PostgreSQL 16 integration acceptance, PostgreSQL 18 integration acceptance, and aggregate integration acceptance all passed.
- Current-main focused backup tests (`tests.test_backup_manifest`, `tests.test_backup_freshness`, `tests.test_backup_postgres_to_b2`) passed: 63 tests, zero failures.
- Dependency-complete full repository suite on current main passed: 2,359 tests, 109 skipped, zero failures, in 233.125 seconds.

### 10.2 Fresh read-only production database and schema acceptance
- Production DB Connection Acceptance (Read Only) run `51094317396` completed SUCCESS on current main at 2026-12-22 15:21 UTC.
- Endpoint DNS resolved 3 IPv4 addresses; TCP reached 3/3; TLS verified with TLSv1.3 / `TLS_AES_256_GCM_SHA384`, system certificate chain and exact hostname. The three runtime DSNs connected to the pinned production host `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech` and database `binance_publisher_production` with `sslmode=verify-full`, `client_tls_verified=true`, and `read_only_transaction=true`.
- Runtime roles `binance_publisher_app`, `binance_announcement_importer_prod`, and `binance_announcement_worker` each returned `status=PASS`, `violations=[]`, `bypassrls=false`, and `createrole=false`. No production write was issued. Synthetic Node CMS receipt signing and Python importer verification both passed with active key id `cms-render-2026-v1`; no provider call or real announcement was used.
- Production Migration Ledger Audit run `51094332946` completed SUCCESS: 28 source migrations, 28 ledger migrations, no checksum mismatches, no missing applied migrations, no orphaned ledger entries, and no duplicate ledger versions.
- Production Schema Postflight Audit run `51094342720` completed SUCCESS: 49 tables, 19 added columns, 35 indexes, 7 named constraints; no missing tables, columns, sequences, indexes or constraints; no invalid indexes or unvalidated constraints. This remains an object-presence audit only; it does not prove full column/index/constraint definition equivalence, triggers/functions, ownership, or ACL correctness.
- The 15:21 UTC read-only acceptance supersedes the earlier 2026-12-17 DSN-parse failure observations in Sections 6–8: the current production DB acceptance and the current Render read-only monitor both successfully connect and verify identity/TLS. Do not keep the old DSN parse issue listed as an active blocker unless a later live run reproduces it.

### 10.3 Render independent backup recovery and monitor
- Render Cron `crn-dc67756c6qcc73bao9gg` remains on `main`, schedule `*/10 * * * *`, AutoDeploy off, command `python scripts/run_render_backup_monitor.py`.
- Render logs between 12:00 and 15:20 UTC show the independent hourly recovery path dispatching encrypted backup runs when the latest due slot is uncovered (12:00, 12:30, 13:00, 13:30, 14:00, 14:30 and 15:00 UTC), then recording `BACKUP_HOURLY_RECOVERY=RECOVERED` after successful encrypted backup completion. This demonstrates the fallback path is active and covering the latest due hourly slot; it does not demonstrate that native GitHub scheduled triggers are reliable. Historical native scheduler gaps still produce warnings.
- The 14:40 and 15:10 UTC Render monitor cycles successfully connected as `binance_backup_reader`, confirmed the expected production DB identity, and ran read-only monitoring. `MEDIA_RECOVERY_ENABLED` remains false; no media ticket/provider recovery was activated.
- `DAILY_BACKUP_AUTO_RECOVERY_ENABLED` remains disabled by its separate owner flag. The daily scheduled backup run at 10:40 UTC was successful; do not enable daily automatic recovery without separate owner authorization.
- The freshness monitor remains unhealthy. Render dispatched read-only freshness checks at 13:20, 14:10 and 15:10 UTC; each completed with failure because the underlying GitHub freshness workflow failed. The independent watchdog therefore correctly remains FAILED rather than reporting healthy.

### 10.4 Signed-index transition gap — fail closed; do not suppress
- Freshness monitor runs `51067903708`, `51078421441`, and `51091906921` failed because B2 inventory contains legacy encrypted archives without authenticated signed-index records. Observed missing records include `binance_publisher_production-20261221T143050Z.dump.age` and `binance_publisher_production-20261221T133102Z.dump.age`.
- The backup workflow run `51082957824` (14:30:52 UTC) successfully uploaded/verified the post-change archive `binance_publisher_production-20261222T143110Z.dump.age`. Earlier archives remain outside the new signed-index evidence set while still falling inside the freshness monitor's candidate window.
- This is an evidence-transition gap, not a reason to weaken the verifier. Do not suppress missing-index errors or count unindexed archives as authenticated RPO evidence. A direct backfill would require reading the relevant encrypted B2 objects, computing their digests and version identities, and writing authenticated records to the production manifest/index. No such B2 mutation was performed; Section 9.6 explicitly does not authorize production bucket changes.
- Safe path: retain the fail-closed monitor and wait until the rolling candidate window contains only signed-index-covered backups, while preserving verified 30-minute fallback backup continuity; require an actual freshness workflow PASS before claiming the 24-hour RPO window is proven. An immediate backfill requires a separately approved production B2 write plan.

### 10.5 Remaining owner-gated blockers
- **B2 bucket retention/Object Lock audit:** the existing `manual-audit-b2-bucket-config.yml` requires `B2_AUDIT_APPLICATION_KEY_ID` and `B2_AUDIT_APPLICATION_KEY`. The last audit attempt `49675812844` failed because the dedicated audit credentials were not provisioned. The local rclone `b2` remote also returned `401 bad_auth_token`; no local B2 inventory, lifecycle, retention, or Object Lock conclusion is valid. Owner action: create a bucket-scoped read-only B2 key with only `listBuckets` and `readBucketRetentions` capabilities and add those two exact GitHub Actions secrets. Do not reuse the broad writer key. Then rerun the existing read-only audit.
- **Protected disposable restore / AGE identity verification:** PR #218 is merged, but live `backup-restore` Environment metadata still reports `can_admins_bypass=false`, `prevent_self_review=false`, and only the repository owner as the sole required reviewer. Repository variable `BACKUP_RESTORE_EXPECTED_REVIEWER` is absent. Both `manual-verify-age-identity.yml` and `manual-disposable-database-restore.yml` now fail closed unless an independent reviewer is configured. Latest successful AGE identity verification (`50496264031`) and disposable restore rehearsal (`50496976280`) are from 2026-12-19, before the PR #218 gate; no post-gate successful run is recorded.
- Owner action: select a trusted independent GitHub user with repository read access; set repository variable `BACKUP_RESTORE_EXPECTED_REVIEWER` to that exact login; configure the same user as the sole `backup-restore` Environment reviewer; set `prevent_self_review=true`; preserve `can_admins_bypass=false` and the `main`-only deployment branch policy. Do not start the AGE verification or disposable restore workflow until the gate passes. Any restore must remain pinned to the disposable PostgreSQL target; no production restore is authorized.

### 10.6 Safety disposition
- No production SQL write, migration, role/grant change, B2 bucket configuration/retention/Object Lock change, signed-manifest backfill, key rotation/revocation, Render configuration change/deployment, production restore, CMS ingestion, media recovery, or publishing was performed in this verification. The existing Render-triggered hourly recovery path continued its normal encrypted backup uploads; those routine backup objects are not a bucket-configuration change or legacy-manifest backfill.
- Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`.
- Overall production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO** until B2 retention/key audit, signed-index RPO evidence, protected disposable restore/AGE verification, and all other production gates are closed and the owner explicitly authorizes release.

## 11. AI-review quota independence and owner-only backup restore authorization — 2026-12-22

This entry records the approved governance adjustment. It supersedes the independent-reviewer owner action in Section 10.5 for the three manual `backup-restore` workflows. It does not authorize production restore, publishing, or any database mutation.

### 11.1 Verified GitHub review/merge policy
- Live `main` branch protection was read through GitHub API. Required status checks are exactly: `Isolated PostgreSQL integration acceptance`, `Mocked Module 9 validation (no live providers)`, `mocked-safety-tests`, `mocked-announcement-tests`, `postgres-security-integration`, `pull-request-safety`, and `python-layer1-tests`.
- No Codex/AI review check is in the required status-check list. Required PR approval count is `0`; stale reviews are dismissed; admin enforcement is enabled. Therefore Codex review can remain advisory/optional and Codex quota exhaustion must not be made a merge blocker. The seven CI/security/integration checks remain mandatory and unchanged.
- Do not create a third-person reviewer policy or add a collaborator/team. AI review comments may still be used when available, but their absence or quota exhaustion is not a required-check failure.

### 11.2 Backup restore workflow authorization model
- The three manual workflows are `manual-disposable-database-restore.yml`, `manual-verify-age-identity.yml`, and `disposable-db-connection-acceptance.yml`.
- Replace the independent required-reviewer dependency with a repository-owner-only manual dispatch gate. Require `workflow_dispatch`, the exact default branch, and both `github.actor` and `github.triggering_actor` to match `github.repository_owner` case-insensitively. Checking `triggering_actor` is necessary so a non-owner rerun cannot inherit the original owner's authorization.
- Continue to require GitHub Environment `backup-restore` to have `can_admins_bypass=false`, no `required_reviewers` protection rule, and exactly one deployment branch policy for `main`. Environment secrets remain scoped to this environment.
- This is not equivalent to independent second-person approval. It is an explicit owner-operated control, with CI/security checks still mandatory for PR merges. Manual restore remains pinned to the disposable PostgreSQL host/database/role; production restore is not authorized.

### 11.3 Implementation and verification status
- Implementation branch: `fix/backup-restore-owner-only-approval-20261222`, based on main `94d19dec9c8f2cd267e5515e6f7d5c06fd4b876d`.
- Added owner-gate regression tests covering manual-dispatch enforcement, owner identity, rerun actor identity, rejection of required reviewers/admin bypass, and exact `main` deployment branch policy.
- Existing restore workflow tests were updated to assert the owner-only model. Focused suites passed: restore tests 22/22, AGE identity tests 5/5, and new owner-gate tests 4/4. Full repository suite passed: 2,362 tests, 109 skipped, zero failures, in 206.618 seconds. `compileall`, all three workflow YAML parses, and `git diff --check` passed. PR #229 was subsequently merged and the live Environment was updated; see Section 11.4.


### 11.4 Merge, live Environment cutover, and post-merge verification
- PR #229 merged by squash on 2026-12-22. Merge commit / current main at this checkpoint: `6f961ee60d4b3b5dec46d4390a4e4cba15ccf614`.
- All required hosted PR checks passed: isolated PostgreSQL 16 and 18 integration acceptance, aggregate PostgreSQL integration acceptance, mocked Module 9 validation, mocked safety tests, mocked announcement tests, PostgreSQL security integration, pull-request safety, and Python Layer 1 tests. The `run-agent` job was intentionally skipped. No Codex review was required or requested; no third-party reviewer was involved.
- Live GitHub `backup-restore` Environment was updated through the documented GitHub REST environment update endpoint. Its `protection_rules` now contain only `branch_policy`; the `required_reviewers` rule is gone. `can_admins_bypass=false` remained unchanged. Deployment branch policy remains `protected_branches=false`, `custom_branch_policies=true`, with exactly one allowed branch: `main`.
- Manual AGE identity verification run `51102848738` completed SUCCESS on merge commit `6f961ee...`. Both default-branch restriction and the new owner-only dispatch/protected-environment gate passed; the protected AGE identity matched the configured public recipient.
- Read-only disposable DB connection acceptance run `51102836016` completed FAILURE on the same merge commit. Default-branch restriction and the new owner-only dispatch/protected-environment gate passed. The final read-only acceptance step refused to continue because the configured disposable target database already contains user relation objects. No database write, cleanup, restore, or destructive action was performed. Do not clear or overwrite this target. A fresh empty disposable database target or separately approved cleanup/rebuild plan is required before rerunning this acceptance.
- The live authorization cutover is verified, but the disposable DB acceptance is not. The failed acceptance is a target-state blocker, not a reviewer-gate failure. Do not claim the restore rehearsal or database acceptance is complete until a fresh disposable target passes.
- No production database write/migration, production restore, B2 object/retention/manifest mutation, key rotation/revocation, Render configuration/deployment change, CMS ingestion, media recovery, or publishing was performed as part of PR #229 or its post-merge checks. Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`. Overall production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO** until the signed-index/RPO, B2 audit, disposable restore, and all remaining production gates pass and the owner explicitly authorizes release.


### 11.5 Fresh disposable PostgreSQL 18 target and current backup freshness result — 2026-12-22 16:13 UTC

#### Disposable target discovery and safe replacement
- Neon organization `Shehrozali`, project `purple-union-36345549` (`Binance-bot-pg18-compatibility-rehearsal-2026-12-10`), branch `br-restless-cell-bi5z32cb` (`pg18-compatibility-test`), is the dedicated PostgreSQL 18 rehearsal project. It is not the production project.
- The old pinned restore database `binance_pg18_restore_acceptance_20261219` (database id `384341`) contains 55 application tables. It was not dropped, cleared, overwritten, or migrated.
- Created a new database on the same PG18 rehearsal branch: `binance_pg18_restore_acceptance_20261222` (database id `437763`), owner `binance_backup_restore`, at 2026-12-22 16:08:42 UTC. A Neon read-only query as `binance_backup_restore` verified `user_relation_count=0`; `rolsuper`, `rolcreatedb`, `rolcreaterole`, `rolreplication`, and `rolbypassrls` are all false. Read-only role-membership inspection on the existing target also found no membership in the enumerated sensitive roles.
- The non-secret repository variable `BACKUP_RESTORE_EXPECTED_DATABASE` was subsequently updated and verified as `binance_pg18_restore_acceptance_20261222`. The GitHub Environment secret `BACKUP_RESTORE_POSTGRES_DSN` has NOT been updated; its metadata still reports `updated_at=2026-12-19T13:57:12Z`, so it remains the old DSN. A secret update attempt was blocked by the secure tooling safety check; no secret mutation occurred. Owner must update the `backup-restore` environment secret to a direct (non-pooler) connection string for `binance_pg18_restore_acceptance_20261222`, preserving `sslmode=verify-full` and `channel_binding=require`. Never paste the password/DSN into chat. After the owner confirms the secret update, run the read-only disposable DB acceptance workflow before any restore rehearsal.

#### Backup and signed-index evidence
- Latest hourly encrypted backup run `51103319676` completed SUCCESS on main commit `6f961ee...` at 2026-12-22 16:06:12 UTC. It uploaded and verified `binance_publisher_production-20261222T160533Z.dump.age`.
- Manually dispatched read-only rolling freshness monitor run `51105626419` completed FAILURE at 16:13:15 UTC. The hourly recovery step reported `BACKUP_HOURLY_RECOVERY=RECOVERED` and confirmed the successful encrypted backup job covered the latest due slot; no duplicate recovery backup was dispatched by this run.
- Freshness failure remains fail-closed: `B2 backup archive has no authenticated index record: binance_publisher_production-20261221T153112Z.dump.age`. The candidate selector deliberately includes the RPO window plus the one-hour maximum gap and 300-second clock-skew allowance. Do not suppress this error or treat the unindexed archive as authenticated evidence.
- Even after the last legacy unindexed object ages out of the candidate range, the full rolling 24-hour RPO cannot be claimed until the signed-index-backed archive sequence itself contains an authenticated anchor at/before the 24-hour window start and continuous coverage with no gap greater than one hour. Require an actual freshness workflow SUCCESS before claiming RPO compliance.

#### B2 audit credential state
- Current repository Actions secret-name inventory does not include `B2_AUDIT_APPLICATION_KEY_ID` or `B2_AUDIT_APPLICATION_KEY`. Existing broad backup/restore keys are not substitutes; do not reuse them for the audit.
- The manual read-only audit workflow requires a bucket-scoped Backblaze B2 application key with only `listBuckets` and `readBucketRetentions` capabilities. Owner action: create that least-privilege key and add the two exact repository Actions secrets. Do not share their values in chat. Then dispatch `manual-audit-b2-bucket-config.yml` and record the actual result.

#### Safety status
- No production DB writes/migrations, production restore, B2 object/manifest/retention/Object Lock changes, key rotations, Render configuration/deployment, CMS ingestion, media recovery, or publishing were performed. The only Neon mutation in this section was creation of a new empty database in the isolated PG18 rehearsal project.
- Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Do not run the restore rehearsal until the owner updates the dedicated target DSN secret and expected database variable and read-only acceptance passes.

### 11.6 Per-archive signed B2 backup receipts — merged and CI-verified (2026-12-22 17:31 UTC)

#### Implementation and merge
- Implemented the approved Section 9 receipt/reconciliation slice without changing the project architecture or activating publication paths.
- PR #233, `feat: add independently signed B2 backup receipts`, merged by squash to `main` at commit `0a3798e0c78605b6f846b11456126ef611ae6fdb`. PR head was `7f7b6d45cca53ee3fe73912df06d5c6778972221`; base was `b561d77b7adf1ee35162921514568d7e4a982ee1`.
- No third-party/Codex reviewer was requested. The PR had no requested reviewers; owner-only/AI-assisted review governance remained in force.
- Added deterministic, domain-separated HMAC-SHA256 per-archive receipts. Each receipt binds the exact encrypted archive name, UTC snapshot time, pinned database and host, byte size, SHA-256, immutable B2 file/version ID, VERIFIED outcome, verification time, retention days and signing key ID.
- The archive is independently read back from B2 and checked against local SHA-1, SHA-256 and size; the B2 immutable file ID is checked before/after read-back. The receipt is uploaded before the compatibility manifest and completion marker. Receipt upload failure therefore cannot create a successful completion marker.
- The existing signed rolling manifest remains for migration compatibility. Its retention declaration is now 14 days to match the existing `rclone delete --min-age 14d` policy. A separate manual-only read-only workflow inventories B2 with `--b2-versions` and reconciles current archive versions with their signed receipts, detecting missing, duplicate/versioned, altered, orphaned, expired and retention-mismatched evidence.
- Read-only B2 operations have bounded transient retries; B2 mutations disable high-level retries to reduce duplicate-version risk. Reconciliation is read-only and does not change B2 objects, lifecycle, Object Lock or retention.

#### Verification
- Focused backup/receipt suites: **52 passed, 0 failed**.
- Full repository suite, using the existing declared-dependency environment `/tmp/binance-w2e-declared-venv`: **2,390 tests, 0 failures, 0 errors, 109 skipped**. An earlier run under bare system Python was invalid because Pillow and psycopg were absent; it is superseded by the successful declared-dependency run.
- `compileall`, `git diff --check`, and YAML parsing of both backup workflows plus the new manual reconciliation workflow passed.
- All hosted PR checks passed: pull-request safety, mocked safety, mocked announcement, Module 9 safe validation, PostgreSQL security integration, isolated PostgreSQL 16, isolated PostgreSQL 18, aggregate PostgreSQL integration and Python Layer 1 tests. `run-agent` was intentionally skipped by repository policy.
- Main is confirmed at merge commit `0a3798e0c78605b6f846b11456126ef611ae6fdb`. This is source/CI acceptance only; no production receipt has yet been observed from a post-merge backup run.

#### Remaining owner configuration and production gates
- The backup writer currently uses compatibility mode with existing `BACKUP_MANIFEST_HMAC_KEY` as receipt key ID `legacy-manifest-v1`. No new receipt keyring was provisioned. Optional rotation requires `BACKUP_RECEIPT_HMAC_KEYRING_JSON`, `BACKUP_RECEIPT_ACTIVE_KEY_ID` and `BACKUP_RECEIPT_TRUSTED_KEY_IDS`; do not rotate or replace the existing manifest key as an ordinary secret refresh.
- The manual receipt reconciler requires a separate bucket-scoped read-only B2 key and GitHub Actions secrets `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` and `B2_RECEIPT_VERIFY_APPLICATION_KEY`. They were not provisioned by this PR. Do not reuse the backup writer key, restore key or bucket-configuration audit key.
- The separate bucket lifecycle/Object Lock audit still requires `B2_AUDIT_APPLICATION_KEY_ID` and `B2_AUDIT_APPLICATION_KEY`; these are distinct from the receipt-reconciliation credentials and remain owner-gated.
- No production backup was manually dispatched to test the new code, no B2 object/manifest/retention/lock setting was changed, and no secret/variable/environment value was changed. Verify the next naturally scheduled post-merge backup for receipt creation before claiming live receipt acceptance; run the manual read-only reconciliation only after its dedicated read-only credentials are provisioned.
- Existing RPO warm-up, sustained native scheduler reliability, observed B2 age-expiry, B2 lifecycle/Object Lock audit, disposable restore DSN/acceptance, measured RTO, and CMS persistent runtime/network gates remain open. The new receipt code does not close these live operational gates.
- Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, and `MEDIA_RECOVERY_ENABLED=false`. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. No publishing, CMS ingestion, media recovery, protected restore or production database mutation is authorized by this merge.

### 11.7 Scheduled receipt reconciliation — merged and CI-verified (2026-12-22 17:39 UTC)

- PR #235, `feat: schedule gated B2 receipt reconciliation`, merged by squash to `main` at `8281efbc6445c40a8235fab15cba974978dff58e`. PR head: `cd4eb9da5af24313d458fbf4ab247e8a9d732075`; base: `51d3205cbf8c96ce884ac8d0480fd8e225d5e5c6`. No reviewers were requested; no third-party reviewer was involved.
- The workflow was renamed to `.github/workflows/reconcile-b2-backup-receipts.yml` because it now supports scheduled and manual execution. It schedules at `17,47 * * * *`, ten minutes after the existing `7,37 * * * *` backup slots.
- Reconciliation shares the existing `binance-production-db-backup` concurrency group with the backup writer and keeps `cancel-in-progress: false`. This prevents the verifier from observing an archive after its upload but before its receipt upload.
- Both scheduled and manual runs require `BINANCE_BACKUP_ENABLED=true` AND the separate repository variable `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`. The new variable was not set by this PR; it remains unset/false, so the scheduled workflow's job is safely skipped until owner configuration is complete.
- The exact read-only B2 secrets remain required: `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` and `B2_RECEIPT_VERIFY_APPLICATION_KEY`, restricted to bucket `binance-w2e-db-backups-2026` with `listBuckets`, `listFiles`, and `readFiles` capabilities. No secret or variable values were read, created, or changed.
- TDD evidence: the updated workflow-contract test first failed against the manual-only workflow (RED), then passed after schedule, shared concurrency and opt-in gate implementation (GREEN). Focused backup/receipt tests: 52 passed. `compileall`, `git diff --check`, and YAML parse plus explicit cron/concurrency/gate assertions passed.
- All hosted PR checks passed: pull-request safety, mocked safety, mocked announcement, Module 9 safe validation, PostgreSQL security integration, isolated PostgreSQL 16, isolated PostgreSQL 18, aggregate PostgreSQL integration and Python Layer 1. `run-agent` was intentionally skipped by repository policy.
- This merge implements the scheduled reconciliation path in code but does NOT prove a live reconciliation run: the opt-in variable and dedicated B2 read-only secrets are still absent. Do not claim live receipt/object reconciliation until owner configuration is provisioned and a scheduled run completes successfully.
- This update supersedes the phrase “manual-only” in Section 11.6. The workflow is now scheduled/manual but remains disabled by the separate opt-in gate.

### 11.8 First post-merge receipt-enabled backup and live RPO recheck (2026-12-22 18:01 UTC)

#### First live backup using merged receipt code
- Render's 18:00 UTC watchdog verified the latest hourly backup slot was covered by workflow run **51129643059**.
- Run 51129643059: `Hourly encrypted PostgreSQL backup`, event `workflow_dispatch`, created `2026-12-22T17:57:56Z`, completed **success**, main head `6de304883fb1c9ac9a863bf23b1371384d404b96`.
- The archive was `binance_publisher_production-20261222T175822Z.dump.age`. The job log confirms `Encrypted PostgreSQL backup uploaded and verified`.
- Source at this exact main head unconditionally creates the per-archive `.receipt.json` using `parse_receipt_keyring`, uploads the receipt, updates the compatibility manifest, then runs `rclone check` over the archive, receipt and manifest before writing the completion marker. The run succeeded, so the receipt-enabled writer path and combined B2 check completed without error.
- The optional receipt keyring variables were blank in this run, so the compatibility path used the existing `BACKUP_MANIFEST_HMAC_KEY` under key ID `legacy-manifest-v1`. No secret values were exposed or changed.
- This is writer-side evidence, not independent read-only inventory acceptance. The separate read-only B2 verifier secrets and opt-in variable remain absent, so the scheduled reconciliation job has not been observed running.

#### Live RPO failures and next safe recheck
- Freshness run **51126856790**, created `2026-12-22T17:45:03Z`, failed closed on legacy archive `binance_publisher_production-20261221T164827Z.dump.age` because it has no authenticated manifest-index record.
- Freshness run **51129069959**, created `2026-12-22T17:55:14Z`, also failed closed, now on `binance_publisher_production-20261221T173046Z.dump.age`. The later legacy archive was therefore still inside the candidate window; no compatibility bypass or manifest backfill was performed.
- With the verifier's 24-hour window, 1-hour maximum gap and 300-second clock-skew allowance, the 17:30:46Z legacy archive cannot age out of the candidate set until just after **2026-12-22 18:35:46 UTC**. Earliest safe recheck is **18:35:47 UTC**; this is a lower bound, not a promised pass. A later legacy archive or missing signed anchor/coverage gap may move the gate.
- Render monitor run at 18:00 UTC still ended unsuccessful. It logged `BACKUP_HOURLY_RECOVERY=RECOVERED slot=2026-12-22T17:37:00Z` based on successful run 51129643059, but also `BACKUP_FRESHNESS_RECOVERY=FAILED slot=2026-12-22T12:07:00Z`, native scheduler warnings and `RENDER_BACKUP_MONITOR=FAILED`. The hourly data-protection slot is covered; the overall monitor is not healthy.
- Do not treat the first receipt-enabled backup as proof of sustained RPO/RTO. Keep observing scheduled/fallback backup coverage and wait for the legacy evidence window to clear before accepting the 24-hour RPO gate.

#### Verified owner-only blockers
- Read-only GitHub Actions variable inventory confirms `BINANCE_BACKUP_ENABLED=true` and `BACKUP_AUTO_RECOVERY_ENABLED=true`; `BACKUP_RECEIPT_RECONCILIATION_ENABLED` is absent. The new scheduled/manual reconciler is therefore fail-closed and not enabled.
- Read-only GitHub Actions secret-name inventory confirms no `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID`, `B2_RECEIPT_VERIFY_APPLICATION_KEY`, `B2_AUDIT_APPLICATION_KEY_ID` or `B2_AUDIT_APPLICATION_KEY` secrets. No secret values were read.
- The `backup-restore` environment contains `BACKUP_RESTORE_POSTGRES_DSN`, last updated `2026-12-19T13:57:12Z`, before creation of the 22 December disposable restore target `binance_pg18_restore_acceptance_20261222`. Its value was not read. Owner must update it to the approved disposable target DSN before the restore acceptance workflow can be run.
- No production restore, production database mutation, B2 lifecycle/Object Lock mutation, Render deployment, publishing, CMS ingestion or media recovery was performed. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.9 Disposable PostgreSQL 18 restore acceptance — live source/data verification (2026-12-22 18:40 UTC)

#### Restore preflight fix and execution
- PR #238, `fix: allow exact Neon-managed default ACLs in restore preflight`, merged by squash to `main` at `29e819dcf3fb9986224c643d51c9504373bb8842`. The restore preflight now permits only the two exact observed Neon platform-managed `cloud_admin` default ACL rows on `public` (sequence and relation ACLs); unexpected owner/schema/type/grantee/privilege entries remain fail-closed.
- TDD evidence: regression test was RED before the narrow allowlist and GREEN after it. Focused restore/owner-gate tests: 27 passed, 1 skipped. Full repository suite on declared dependencies: 2,391 tests, 0 failures, 109 skipped. `compileall` and `git diff --check` passed. Hosted PostgreSQL 16/18, security, safety and Python checks passed.
- The protected `backup-restore` environment secret `BACKUP_RESTORE_POSTGRES_DSN` was updated to the pinned disposable target using the dedicated `binance_backup_restore` role. The DSN enforces direct-host `sslmode=verify-full` and `channel_binding=require`; no secret value was logged or exposed.
- Manual restore workflow run **51134785562**, on main `29e819dcf3fb9986224c643d51c9504373bb8842`, completed SUCCESS from 18:21:27Z to 18:23:04Z (97 seconds workflow elapsed). It restored encrypted archive `binance_publisher_production-20261222T175822Z.dump.age` from successful backup run **51129643059** into disposable database `binance_pg18_restore_acceptance_20261222`. This is one drill execution duration, not a formal end-to-end RTO measurement.

#### Correct production source and restored-data comparison
- The authoritative source was identified through the authenticated Neon CLI profile on the remote device: project `billowing-wildflower-89660878` (`Binance-bot-production-only`), production branch `br-damp-bird-bi3ouq70`, PostgreSQL 18, database `binance_publisher_production`, endpoint host `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech`. The dedicated `binance_backup_reader` connection succeeded with `sslmode=verify-full`, system CA roots and channel binding required. This endpoint matches the GitHub `BACKUP_EXPECTED_HOST` and Render monitor's read-only production identity. Earlier comparison against a different Neon project was discarded as non-authoritative.
- Compared production source with disposable restore target `purple-union-36345549 / br-restless-cell-bi5z32cb / binance_pg18_restore_acceptance_20261222` using read-only queries. Both contain exactly 175 application objects, 54 public tables and 10 sequences. The sorted public relation-name/kind inventory matches.
- Canonical schema signatures match exactly: 428 columns (`d0b37bddd36d413b199fa83c20873141`), 609 constraints (`6b013dc038751b0c8d44a30b5a9e3d4b`), 111 indexes (`f48be76eb04d7097aa4c3666544254b2`) and 28 migration rows/checksums (`30578095256903af6358a8515bdf041d`). Both have zero user-defined triggers.
- Exact row counts match across all 54 public tables. For every non-empty table, canonical JSON row-content signatures also match: `binance_announcement_events` (5 rows), `binance_announcement_receipt_observations` (5), `binance_announcement_schema_migrations` (3), `binance_announcement_worker_state` (1), and `layer1_schema_migrations` (28). All other public tables are empty on both sides. The five data signatures match source-to-target exactly.
- Post-restore safety check: target role `binance_backup_restore` has `rolsuper/rolcreatedb/rolcreaterole/rolreplication/rolbypassrls=false`, zero unexpected memberships, zero public relations owned by another role, zero invalid indexes, zero unvalidated constraints, zero explicit relation/function ACL rows, and expected `public` schema CREATE privilege. Restore uses `--no-owner --no-acl`; ownership is intentionally assigned to the disposable restore role, not copied from production.
- This is strong live logical-restore acceptance for this selected archive and target. It does not independently verify B2 receipt inventory/object-version identity, B2 lifecycle/Object Lock, point-in-time recovery, sustained RPO, or end-to-end application RTO.

#### Remaining live production gates (unchanged)
- Render checks at 18:20, 18:30 and 18:40 UTC continued to report `RENDER_BACKUP_MONITOR=FAILED`. Hourly backup coverage and daily slot audit were PASS in those samples, but native GitHub scheduled-slot coverage remains incomplete; freshness recovery for slot `2026-12-22T12:07:00Z` remains FAILED. The independent watchdog reports scheduler warnings for hourly and freshness workflows. Manual/Render-dispatched success does not count as native schedule reliability.
- `BACKUP_RECEIPT_RECONCILIATION_ENABLED` remains absent, and `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` / `B2_RECEIPT_VERIFY_APPLICATION_KEY` remain absent. The independent read-only receipt reconciler therefore remains safely gated off.
- `B2_AUDIT_APPLICATION_KEY_ID` / `B2_AUDIT_APPLICATION_KEY` remain absent; bucket retention/Object Lock and lifecycle configuration are still not independently audited.
- The backup run used compatibility receipt key ID `legacy-manifest-v1` because the optional receipt keyring/active/trusted IDs were blank. The writer-side run succeeded, but this is not independent read-only receipt reconciliation.
- Continue the authenticated 24-hour RPO warm-up and native schedule monitoring; do not waive historical unsigned archive failures or weaken freshness checks. Measure a complete recovery exercise including detection, authorization, restore, application checks and service recovery before claiming RTO.
- Production publishing, CMS ingestion and media recovery remain disabled. No production database mutation, production restore, migration, B2 retention/Object Lock change, Render deployment or publishing activation occurred. Overall status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.10 Freshness recheck: additional pre-receipt archive extends warm-up boundary (2026-12-22 18:55 UTC)

- Manual read-only freshness run **51141455359**, dispatched at 18:52:32Z on main `29e819dcf3fb9986224c643d51c9504373bb8842`, completed FAILURE. `scripts/check_backup_freshness.py` failed closed on another legacy archive: `binance_publisher_production-20261221T180123Z.dump.age`, which has no authenticated manifest-index record. This archive is newer than the previously identified 17:30:46Z legacy archive, so it supersedes the earlier earliest-recheck estimate. No legacy index backfill, synthetic receipt, archive deletion or validation bypass was performed.
- The verifier computes `candidate_start = now - 24h - 1h maximum gap - 300s allowed clock skew`. Because the candidate filter is inclusive, the 18:01:23Z 21-Dec archive is excluded only after the candidate boundary moves strictly later than its timestamp. Earliest possible recheck is therefore **2026-12-22 19:06:24 UTC (2026-12-23 00:06:24 Pakistan time)**. This is only an eligibility boundary; another later unindexed archive, missing anchor or authenticated coverage gap may move the gate or cause another failure.
- The recovery-preflight step in run 51141455359 completed successfully but did not dispatch an additional backup; the RPO inventory step remained fail-closed on the legacy archive. The run is not a PASS.
- To maintain current authenticated coverage while the historical window ages out, owner-enabled manual backup run **51142200308** was dispatched at 18:56:00Z and completed SUCCESS at 18:57:18Z. It uploaded and verified `binance_publisher_production-20261222T185637Z.dump.age`. Optional receipt keyring/active/trusted IDs were still blank, so this backup used the legacy compatibility receipt key; independent B2 read-only reconciliation remains unavailable. This new backup does not remove the older unsigned archive or shorten the corrected 19:06:24Z eligibility boundary.
- Render's 18:50 UTC monitor still reported `RENDER_BACKUP_MONITOR=FAILED`. It verified the production source identity read-only as `binance_backup_reader`; hourly slot coverage was PASS for the latest due slot and the daily slot audit was PASS, but the native hourly/freshness/health-alert schedule history remains incomplete and the freshness recovery for slot `2026-12-22T12:07:00Z` remains marked FAILED. A manual backup or recovery dispatch is not evidence that the native scheduler history is healthy.
- Continue scheduled and owner-enabled recovery coverage without accepting unsigned history. Re-run freshness only after the boundary above, and require the full authenticated RPO check to return SUCCESS. Keep production activation disabled.


### 11.11 Full RPO anchor boundary distinguished from legacy-candidate expiry (2026-12-22 19:01 UTC)

- Clarification to Section 11.10: **2026-12-22 19:06:24 UTC** is only the earliest time the identified 2026-12-21 18:01:23Z unsigned archive falls strictly outside `candidate_start`; it is not the earliest full RPO PASS time. A check after that boundary can still fail because no authenticated anchor exists at or before the rolling 24-hour window start.
- The first known post-rollout authenticated backup snapshot is `2026-12-22T11:01:11Z`. The RPO evaluator requires a signed anchor at or before `now - 24h` and no more than one hour before that boundary. Therefore the earliest theoretical full-window qualification is **2026-12-23 11:01:12 UTC (2026-12-23 16:01:12 Pakistan time)**, when the first signed snapshot is one second before the 24-hour window start. This remains conditional on continuous authenticated backups, no gap over one hour, no later unindexed archive, and successful independent inventory verification.
- The 18:56:37Z backup from run 51142200308 extends current signed coverage but does not move the first-anchor boundary. Do not claim RPO PASS before the full-window verifier returns SUCCESS.


### 11.12 Later legacy archive found by 19:14 UTC RPO check; diagnostic improvement (2026-12-22)

- Freshness workflow run **51144510854**, manually dispatched at 19:06:37Z, completed FAILURE at 19:14:25Z. The RPO verifier found another unsigned/unindexed B2 archive: `binance_publisher_production-20261221T183109Z.dump.age`. This is newer than the 18:01:23Z object in Section 11.10 and supersedes the previous candidate-expiry estimate.
- For this identified archive, the inclusive candidate filter excludes it only once `candidate_start = now - 24h - 1h - 300s` is strictly later than 2026-12-21 18:31:09Z. Earliest eligibility is therefore **2026-12-22 19:36:10 UTC (2026-12-23 00:36:10 Pakistan time)**. This is not an RPO PASS time and may move later if other unindexed objects exist.
- The existing verifier stopped at the first unindexed archive and did not reveal whether additional legacy archives remain. A TDD change is in branch `fix/rpo-unindexed-archive-diagnostics-20261223` (commit `6f90b64bda9950ddec4185f1b6468e20ba844e3b`) to enumerate all unindexed candidate archive names in one fail-closed error. It does not accept, backfill, delete, or bypass any archive. Focused freshness tests: 26 passed; new regression test demonstrated RED before implementation and GREEN after. `compileall` and `git diff --check` passed. Full repository `unittest discover` is still running in the remote worktree; initial run exposed environment/dependency import errors in unrelated optional modules, so no full-suite pass is claimed.
- At 19:10Z the independent Render watchdog still returned FAILED: hourly and daily latest-slot coverage were PASS, but native scheduled-slot history for hourly, freshness and health-alert workflows remained incomplete, and freshness recovery for slot `2026-12-22T12:07:00Z` remained FAILED. The scheduled hourly workflow's latest schedule-triggered run in the observed history was 18:11:31Z; later backups were `workflow_dispatch`, not native scheduled events. All four workflows are enabled.
- Per-archive receipt code and scheduled reconciliation workflow are present on main, but `BACKUP_RECEIPT_RECONCILIATION_ENABLED` is absent; dedicated `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` / `B2_RECEIPT_VERIFY_APPLICATION_KEY`, `B2_AUDIT_APPLICATION_KEY_ID` / `B2_AUDIT_APPLICATION_KEY`, and receipt keyring secret are absent from repository secret-name inventory. Reconciliation is correctly gated off. The writer currently uses the legacy manifest HMAC key as compatibility fallback for new per-archive receipts. Do not enable reconciliation until dedicated read-only B2 credentials and explicit trusted receipt-key configuration are established.
- Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. No production publishing, CMS ingestion, media recovery, production database writes, B2 lifecycle changes or Render deployment occurred.


### 11.13 Complete legacy unindexed archive inventory (2026-12-22 19:25 UTC)

- After PR #242 merged as main commit `6300b90b1c7b82737064a91edc7a6056a73c3099`, manual read-only freshness run **51148549089** ran the new all-archive diagnostic against production B2. It completed FAILURE as expected and reported **35** candidate backup archives with no authenticated index record. No archive was backfilled, deleted, modified or accepted.
- The complete reported set spans `binance_publisher_production-20261221T183109Z.dump.age` through `binance_publisher_production-20261222T103139Z.dump.age`. The latest unindexed snapshot is **2026-12-22 10:31:39 UTC**. This is the newest object that controls the legacy candidate-expiry boundary in the observed candidate window.
- With the inclusive candidate filter and `candidate_start = now - 24h - 1h - 300s`, the latest archive is excluded only when the boundary is strictly later than its snapshot. Earliest eligibility for the complete observed 35-object legacy set is **2026-12-23 11:36:40 UTC (2026-12-23 16:36:40 Pakistan time)**. This supersedes the 19:36:10Z boundary in Section 11.12. It is not an RPO PASS; the full 24-hour anchor/continuity check must still return SUCCESS, and any newer unindexed object discovered later moves the boundary.
- The first authenticated backup snapshot remains `2026-12-22T11:01:11Z`, so the 24-hour anchor requirement by itself would become eligible at 2026-12-23 11:01:12Z. The later 11:36:40Z legacy-expiry boundary is controlling.
- The 19:25:37Z recovery preflight in run 51148549089 reported `BACKUP_HOURLY_RECOVERY=RECOVERED` for slot `2026-12-22T18:37:00Z`; no additional hourly backup dispatch occurred in that step. The 19:20 Render monitor had dispatched the read-only freshness check, which failed on the old code before the diagnostic PR merged.
- Local full repository test run using the CI-declared dependencies (`Pillow` and `requirements-onchain-postgres.txt`) completed **2,392 tests, 0 failures, 109 skipped**. The focused backup freshness suite was **26/26 PASS**. Hosted PR #242 checks and post-merge main checks were all PASS, including PostgreSQL 16 and 18 isolated integration acceptance.
- Remaining owner-controlled blockers: independent B2 read-only audit/receipt-verification credentials and explicit receipt keyring/trust configuration are absent; receipt reconciliation remains disabled. Native GitHub scheduled event history remains incomplete despite successful owner-enabled Render/manual recovery coverage. B2 lifecycle/Object Lock still needs a dedicated read-only audit.
- Overall status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Production publishing, CMS ingestion and media recovery remain disabled. No production database mutation, production restore, B2 lifecycle change or Render deployment occurred.


### 11.14 Owner decision: reuse the existing B2 application key pair for audit/reconciliation (2026-12-23)

**Decision — authoritative:** Use the existing GitHub repository secrets `B2_APPLICATION_KEY_ID` and `B2_APPLICATION_KEY` for both B2 receipt reconciliation and the bucket configuration, retention and Object Lock audit. Do not create or require the separate `B2_RECEIPT_VERIFY_*` or `B2_AUDIT_*` secrets for these workflows. This avoids delaying the reliability plan for an unavailable alternative credential.

#### Permission and security scope
- The owner has confirmed that the existing key's permissions are acceptable and have been checked for this work. No secret value was read or exposed by this implementation.
- The key is shared with the backup writer. Existing setup evidence documents file write/delete and additional bucket-administration capabilities. It is therefore **not a credential-level read-only or least-privilege key**.
- The receipt reconciler and bucket audit code paths are designed to issue read/list operations only. Required B2 capabilities for these paths are `listBuckets`, `listFiles`, `readFiles`, and `readBucketRetentions`, scoped to `binance-w2e-db-backups-2026`.
- This decision accepts the existing key's broader capabilities. Do not claim credential isolation or least privilege. Do not change, rotate, revoke, or replace the key as part of this work.

#### Implementation status
- PR #247: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/247
- Branch: `fix/shared-b2-read-key-20261223`; rebased current head `eb4410d70fe57ef61db26fd70b0dd7d681dae32a` after PR #246 merged into main.
- The PR updates `.github/workflows/reconcile-b2-backup-receipts.yml` and `.github/workflows/manual-audit-b2-bucket-config.yml` to inject the existing secrets and updates workflow contract tests.
- The pre-rebase head passed all 9 required hosted checks; `run-agent` was skipped by repository policy. The rebased head `eb4410d70fe57ef61db26fd70b0dd7d681dae32a` has fresh hosted checks running; do not merge until they all reach SUCCESS (except the policy-skipped `run-agent`).
- Focused audit/receipt suite: 31 passed; `compileall` and `git diff --check` passed. A local full-suite attempt on an environment missing `Pillow` and `psycopg` is not a valid full-suite pass (63 import errors); do not represent it as clean.
- PR #247 was marked ready for review after the rebase and remains open/unmerged pending fresh hosted checks. Its workflow changes are not active on `main`. The default-branch-only live B2 audit cannot be run against this PR branch without changing that policy; run it after the PR is merged.

#### Explicitly not changed / remaining gates
- No B2 key was created, rotated, revoked, or modified; no B2 configuration or production object was changed.
- `BACKUP_RECEIPT_RECONCILIATION_ENABLED` remains unset/false. Do not enable scheduled reconciliation until the code is on `main`, the manual read-only bucket audit succeeds, and the reconciliation configuration is reviewed.
- `BACKUP_MANIFEST_HMAC_KEY` remains the supported compatibility signing key for `legacy-manifest-v1` receipts when an explicit receipt keyring is not configured. Do not make `BACKUP_RECEIPT_HMAC_KEYRING_JSON` a mandatory new secret while the legacy compatibility path is supported.
- This decision does not establish successful inventory reconciliation, retention/Object Lock audit, sustained RPO, restore RTO, or production readiness. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Publishing, CMS ingestion, and media recovery remain disabled.


### 11.15 PR #246 merged; shared B2 key workflow rebase checkpoint (2026-12-23)

- PR #246 passed the four current PR workflow suites and was squash-merged after code review at `23d57a12e162172c48af5178e0ae452bf86e8f64`. The post-merge `Phase 1 Safety Tests` run **51211076686** completed SUCCESS on that exact main commit.
- PR #246 adds orphan receipt deduplication and failure-injection tests proving that archive upload rejection, upload timeout, and corrupted B2 read-back do not create a receipt, signed manifest, or completion marker.
- PR #247 was rebased onto the new main and pushed as `eb4410d70fe57ef61db26fd70b0dd7d681dae32a`; it is now ready for review. Fresh hosted checks were queued/in progress at this checkpoint. No B2 key values, B2 configuration, production data, or reconciliation flags were changed.
- The owner-selected B2 key remains broader than read-only at the credential level; the audit/reconciliation workflows use read/list API operations only. Live runner verification remains pending.
- Production readiness remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Publishing, CMS ingestion, and media recovery remain disabled.


### 11.16 Live B2 bucket audit after PR #247 merge: capability blocker verified (2026-12-23)

- PR #247 was squash-merged into `main` at `eb4de5ed0d7b09d910ed041f72f6be1c04e23f40` after all four current PR checks passed. The workflow change now uses the existing `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY` secrets.
- The default-branch manual read-only bucket audit was dispatched as GitHub Actions run **51211657558**. The workflow successfully loaded the configured repository secrets (values remained masked) and reached the B2 API, but failed closed with `B2_BUCKET_CONFIGURATION_AUDIT=UNVERIFIED reason=B2 application key lacks readBucketRetentions capability`. This is direct live evidence that the existing key, as currently effective in GitHub Actions, cannot perform the full lifecycle/retention/Object Lock audit.
- No key values, capabilities, B2 objects, lifecycle settings, Object Lock settings, secrets, or repository variables were changed. Do not retry by changing or widening the key without a separate owner-approved credential change. Do not claim the bucket retention/Object Lock audit passed.
- PR #247's code path is on `main`, but live audit acceptance remains blocked by missing `readBucketRetentions`. Receipt reconciliation remains gated off; do not set `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true` as part of this continuation.
- Overall status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Publishing, CMS ingestion, and media recovery remain disabled.



### 11.17 Render fallback recovery confirmed; freshness and native schedule gates remain failed (2026-12-22 19:40 UTC)

- Render's independent monitor at **19:30:57Z** detected the uncovered hourly slot `2026-12-22T19:07:00Z` and owner-enabled dispatch of hourly backup workflow run **51149748116**. The run completed SUCCESS at 19:33:51Z and verified encrypted archive `binance_publisher_production-20261222T193309Z.dump.age` against the pinned production source identity.
- Render's **19:40:28Z** monitor correlated run 51149748116 as verified and reported `BACKUP_HOURLY_RECOVERY=RECOVERED` for slot `19:07Z`; latest hourly slot watchdog is PASS. This proves the independent Render fallback dispatch path can recover a missed GitHub scheduled backup slot. It does not repair native GitHub schedule history.
- The 19:37Z native scheduled hourly run was not present in the observed GitHub run history at 19:40Z. The watchdog continued to report historical native scheduled-slot warnings for hourly, freshness and health-alert workflows. The monitor's overall result remained `INDEPENDENT_BACKUP_WATCHDOG=FAILED` / `RENDER_BACKUP_MONITOR=FAILED`, with freshness recovery for slot `2026-12-22T12:07:00Z` still FAILED. The 19:25Z RPO check (run 51148549089) remains the latest read-only RPO result and failed on 35 unindexed candidate archives.
- The latest archive from the 19:33Z backup is within the current freshness window, but rolling 24-hour authenticated RPO is still NOT PASS. Earliest theoretical full recheck remains **2026-12-23 11:36:40 UTC (16:36:40 PKT)**, subject to no newer unindexed archive and a successful full-window verifier.
- Backup writer environment still reports `BACKUP_RECEIPT_HMAC_KEYRING_JSON`, `BACKUP_RECEIPT_ACTIVE_KEY_ID` and `BACKUP_RECEIPT_TRUSTED_KEY_IDS` blank; receipt writer uses compatibility key `legacy-manifest-v1`. Independent B2 receipt reconciliation remains gated off pending dedicated read-only B2 verification/audit credentials and explicit trusted key configuration.
- No production database mutation, B2 retention change, Render deployment, CMS ingestion, media recovery or production publishing activation occurred. Status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.18 Follow-up RPO inventory after first legacy object aged out (2026-12-22 19:42 UTC)

- Freshness run **51152085026**, dispatched at 19:41:52Z on main `f11971b465def456f2cd7376f96633064172482d`, completed FAILURE and reported **34** candidate B2 backup archives without authenticated index records. The 2026-12-21 18:31:09Z object from the prior 35-object inventory has now fallen outside the inclusive candidate window; the remaining inventory begins at `binance_publisher_production-20261221T190125Z.dump.age`.
- The latest unindexed object remains `binance_publisher_production-20261222T103139Z.dump.age`; no newer unindexed archive appeared in this follow-up inventory. Therefore the controlling eligibility boundary remains **2026-12-23 11:36:40 UTC (16:36:40 PKT)**. This remains a theoretical earliest recheck, not a pass.
- The 19:33Z signed backup `binance_publisher_production-20261222T193309Z.dump.age` remains the latest verified archive at this check. Current backup freshness is good; rolling 24-hour authenticated coverage remains failed until the legacy window clears and the full verifier passes.


### 11.19 Post-merge live recheck: 33 unindexed archives; Render fallback recurring but monitor failed (2026-12-22 20:51 UTC)

- Read-only GitHub run history after main `f11971b465def456f2cd7376f96633064172482d` confirms hourly backup workflow dispatch run **51162353944** completed SUCCESS at 20:31:30Z. Render later correlated that run as verified hourly coverage. It is not a freshness/RPO acceptance result.
- Freshness run **51158169215**, dispatched at 20:10:37Z on main `f11971b465def456f2cd7376f96633064172482d`, completed FAILURE at 20:11:07Z. The merged all-archive diagnostic enumerated **33** candidate B2 backup archives with no authenticated index record. The inventory now begins at `binance_publisher_production-20261221T192906Z.dump.age`; the newest unindexed object remains `binance_publisher_production-20261222T103139Z.dump.age`. The count reduction from 35 to 33 reflects old objects aging outside the candidate window; no archive was accepted, backfilled, modified, deleted or fake-signed. No newer unindexed object was reported in this latest diagnostic.
- The controlling theoretical eligibility boundary remains **2026-12-23 11:36:40 UTC (16:36:40 PKT)** for the latest known unindexed snapshot. This is not a pass. At/after that boundary, run the full read-only RPO verifier and require SUCCESS; check for a newer unindexed object and continuous authenticated anchor/coverage before accepting.
- Direct Render API event history for cron `binance-media-upload-recovery` (`crn-dc67756c6qcc73bao9gg`, schedule `*/10 * * * *`, branch `main`, auto-deploy OFF) shows non-zero exit status 1 for repeated runs from 18:00Z through 20:50Z on 22-Dec, including 19:30, 20:40 and 20:50. The cron is running, but these invocations are not successful monitor runs.
- Render logs at **19:30:57Z** show `BACKUP_HOURLY_RECOVERY=DISPATCHED` for uncovered slot `19:07Z`, followed by GitHub backup run **51149748116** SUCCESS at 19:33:51Z. Render 19:40:33Z then reported hourly slot recovery verified. This confirms the fallback dispatch/recovery path worked for that slot.
- Render logs at **20:40:33Z** and **20:50:36Z** correlate backup run **51162353944** as verified and show `BACKUP_HOURLY_RECOVERY=RECOVERED` for slot `20:07Z`. Both show `BACKUP_FRESHNESS_RECOVERY=FAILED` for slot `2026-12-22T18:07:00Z`; native hourly, freshness and health-alert schedule history still has missing/failed slots. Both conclude `INDEPENDENT_BACKUP_WATCHDOG=FAILED` and `RENDER_BACKUP_MONITOR=FAILED`. The 20:50 event ends `nonZeroExit=1`.
- Render read-only DB telemetry confirms expected production host/database and role `binance_backup_reader`, `database_read_only=True`, with no pending/failed media upload ticket states. `MEDIA_RECOVERY_ENABLED` is not true; media recovery remains disabled.
- The PR #244 documentation branch is OPEN with all displayed required checks SUCCESS, PostgreSQL 16/18 integration acceptance SUCCESS, and `run-agent` SKIPPED by policy. Its body still describes the old 35-archive count; rebase/update the documentation from this newer live evidence before considering that PR current. No merge performed.
- Local continuation worktree `/tmp/binance-rpo-unindexed-diagnostics-20261223` is clean and remains on `docs/backup-recovery-monitor-20261222`, exactly 2 commits ahead of `origin/main`; `main` was not switched or modified. Separate pre-existing worktrees remain untouched.
- Independent B2 read-only receipt verification/audit credentials, explicit receipt keyring/trust configuration, native GitHub scheduled-slot recovery and B2 lifecycle/Object Lock audit remain unresolved from the last documented main inventory. No secret values were read. No Render deploy/config change, production DB mutation, B2 lifecycle change, archive mutation, publishing, CMS ingestion or media recovery activation was performed. Overall status stays **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.20 Render monitor pagination root cause reproduced and fixed in PR #245; RPO still blocked (2026-12-22 22:44 UTC / 2026-12-23 03:44 PKT)

#### Render `ValueError` root cause and code fix
- Direct read-only Render API pagination against cron `crn-dc67756c6qcc73bao9gg` (`binance-media-upload-recovery`) for the full 24-hour window returned 100 log records per page and `hasMore=true` after page 30. The page-30 cursor still pointed back to `2026-12-22T00:20:34.372672339Z`, leaving older logs inside the requested 24-hour window. The old `MAX_RENDER_LOG_PAGES=30` therefore deterministically exhausted its bound and raised `ValueError: Render log pagination exceeded the safe page limit`.
- This explains the GitHub health alert's generic `Render read-only monitoring request failed: ValueError`. The Render cron's own non-zero exit is a separate failure: its independent backup watchdog correctly fails while freshness/RPO recovery remains failed. Do not conflate the API monitor pagination bug with the watchdog's data-protection failure.
- TDD regression test `RenderLogPaginationHighVolumeRegressionTests.test_default_24_hour_monitor_window_can_read_more_than_30_log_pages` was run RED against the old 30-page cap and reproduced the exact `ValueError`; after the fix it consumes 35 pages and passes. The code scales the page budget to `int(window_hours * 1.5) + 1`, bounded by 256 pages for the supported seven-day maximum, and retains fail-closed cursor/repetition checks.
- The GitHub health-alert diagnostic now exposes only allowlisted static Render `ValueError` messages. Unknown provider/payload text is not echoed; credentials, URLs and raw provider payloads are not included in email/log detail.
- PR **#245**: `https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/245`, branch `fix/render-monitor-valueerror-diagnostics-20261223`, head `8de9bc12e539e0bbafa28c37f1d6323ceea76de1`. It is OPEN and all displayed hosted checks pass: Python Layer 1 full suite **2,396 tests / 0 failures / 109 skipped**, mocked safety, mocked announcement, Module 9 safe validation, PostgreSQL security, isolated PostgreSQL 16 and 18. `run-agent` is intentionally skipped by policy. Local focused backup health + Render monitor + independent watchdog suite: **143 passed**; compileall and diff checks pass. PR #245 is not merged; no Render deployment or production service configuration was changed.

#### Latest live RPO evidence
- Freshness run **51185078129**, event `workflow_dispatch`, created `2026-12-22T22:20:55Z`, completed FAILURE at 22:21:19Z. The all-archive diagnostic now reports **29** candidate B2 archives with no authenticated index record, down from 31 in run 51175517042 and 33 in run 51158169215. The list begins at `binance_publisher_production-20261221T213103Z.dump.age`; latest unindexed object remains `binance_publisher_production-20261222T103139Z.dump.age`.
- No unindexed archive newer than 2026-12-22T10:31:39Z was reported in that inventory. The count decrease reflects old objects aging outside the candidate window; it is not archive repair, receipt backfill or RPO acceptance. No archive was changed, deleted, accepted or fake-signed.
- The controlling theoretical eligibility boundary remains **2026-12-23 11:36:40 UTC (2026-12-23 16:36:40 Pakistan time)**, based on the latest known unindexed archive and the verifier's inclusive `now - 24h - 1h maximum gap - 300s skew` candidate filter. This is not a PASS time. Re-run the complete read-only RPO verifier at/after the boundary, check that no newer unindexed object exists, and require full authenticated anchor/continuity SUCCESS.

#### Receipt configuration and authorization blockers rechecked by name only
- `gh secret list` confirms no `BACKUP_RECEIPT_HMAC_KEYRING_JSON`, `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID`, `B2_RECEIPT_VERIFY_APPLICATION_KEY`, `B2_AUDIT_APPLICATION_KEY_ID` or `B2_AUDIT_APPLICATION_KEY` repository secrets. Existing `BINANCE_CMS_RECEIPT_HMAC_KEYRING_JSON` is for CMS source receipts and is not the B2 backup receipt keyring.
- Repository Actions variable-name inventory has no `BACKUP_RECEIPT_ACTIVE_KEY_ID`, `BACKUP_RECEIPT_TRUSTED_KEY_IDS` or `BACKUP_RECEIPT_RECONCILIATION_ENABLED`. The backup writer therefore remains on compatibility receipt key ID `legacy-manifest-v1` using `BACKUP_MANIFEST_HMAC_KEY`; the independent receipt reconciler remains disabled. Dedicated bucket-scoped read-only B2 receipt and audit keys must remain separate from writer and restore credentials.
- The freshness workflow's manual dispatch can execute `recover_hourly_backup_if_stale.py` when `BACKUP_AUTO_RECOVERY_ENABLED=true`; do not trigger it merely to force an RPO check. Continue observing the existing scheduled/Render fallback path and only run a manual dispatch when its possible recovery action is explicitly intended.
- No secret or variable values were read, created or changed. No production DB mutation, B2 object/lifecycle/Object Lock change, Render deployment/configuration change, publishing, CMS ingestion or media recovery activation occurred.
- Keep `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, `MEDIA_RECOVERY_ENABLED=false`. Overall project status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. PR #245 must be merged before its GitHub monitoring fix reaches `main`; Render cron failure from RPO/watchdog remains independently open.


### 11.21 Render cron recheck after pagination diagnosis: media monitor PASS, watchdog still fails on RPO (2026-12-22 22:40 UTC / 2026-12-23 03:40 PKT)

- Render event history for `binance-media-upload-recovery` (`crn-dc67756c6qcc73bao9gg`) shows cron runs ending `unsuccessful` with `nonZeroExit=1` at 22:00:58Z, 22:10:48Z, 22:20:49Z, 22:30:55Z and 22:40:47Z. The cron is executing on its ten-minute schedule; it is not healthy.
- Render's 22:40:23Z read-only media telemetry is healthy: all media ticket state counts are zero, `pending_count=0`, `failed_count=0`, `expired_lease_count=0`, `unacknowledged_upload_count=0`; database identity is the pinned production host/database and role `binance_backup_reader`, `database_read_only=True`. `MEDIA_RECOVERY_ENABLED` remains disabled.
- The same invocation verifies the latest hourly backup slot `2026-12-22T22:07:00Z` via run **51186926266** (workflow_dispatch, created 22:30:25Z); `BACKUP_HOURLY_RECOVERY=RECOVERED` and daily slot audit is PASS. This is fallback coverage, not native scheduled-slot history.
- The remaining failing gate is `BACKUP_FRESHNESS_RECOVERY=FAILED slot=2026-12-22T18:07:00Z`, which causes `INDEPENDENT_BACKUP_WATCHDOG=FAILED` and `RENDER_BACKUP_MONITOR=FAILED media_monitor=0 backup_watchdog=1`. The monitor's own media child is not the cause. Historical native schedule warnings for hourly, freshness and health-alert workflows remain visible; they are warnings separate from the current RPO failure.
- This confirms that merging PR #245 will fix the GitHub health-check log pagination `ValueError`, but it will not by itself make the Render cron healthy. The Render cron must continue to fail closed until the authenticated freshness/RPO recovery passes; do not mask its exit code or weaken the watchdog.
- No Render service configuration, deployment, environment variable, database state, B2 object or backup was changed in this recheck. Project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.22 PR #245 merged; post-merge validation queued (2026-12-22 23:02 UTC / 2026-12-23 04:02 PKT)

- Following explicit owner approval, PR **#245** (`fix: prevent Render monitor log pagination exhaustion`) was squash-merged into `main` at **2026-12-22T23:02:01Z**. GitHub confirms PR state `closed`, `merged=true`; merge commit is **`6f308cdfe8348f7b141109165c7f38bbd997c774`**. The `main` branch API independently confirms its HEAD is the same merge commit.
- The merge includes the bounded, window-scaled Render log pagination fix and safe allowlisted `ValueError` diagnostics. The PR-head hosted suite had already passed: **2,396 tests, 0 failures, 109 skipped**, with mocked safety/announcement, Module 9, PostgreSQL security and isolated PostgreSQL 16/18 checks passing; `run-agent` remained intentionally skipped by repository policy.
- Post-merge push workflow run **51192926716** (`Phase 1 Safety Tests`, run 1473) was created against the exact `main` merge SHA at 23:02:04Z and was **queued** at the time of this record. Do not claim post-merge checks passed until this run and the required checks on the merge SHA reach terminal SUCCESS.
- PR #244 remains an independent documentation-only PR and is still OPEN; it was not merged by the approval for PR #245. Its latest recorded head is `3404c53020e248ebf6e9ae4e2424f4da35ef5181`, based on the previous main commit `f11971b465def456f2cd7376f96633064172482d`. This branch must be refreshed/rebased against the new main commit and its Section 11.17 wording updated from “PR #245 is not merged” to the verified merge state before it can be considered current. Do not merge PR #244 without separate explicit approval.
- PR #245 merge did not deploy Render or change Render configuration, secrets, schedules, B2 objects/retention, production DB state or publishing controls. Render's independent watchdog/RPO failure remains unresolved. Keep publishing, CMS ingestion and media recovery disabled; overall project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.23 First post-merge Render cron recheck: RPO and scheduler gates still fail (2026-12-22 23:01 UTC / 2026-12-23 04:01 PKT)

- Read-only Render event history confirms the 23:00:13Z cron invocation ended `unsuccessful` with `nonZeroExit=1` at **23:01:04Z**. This run used the already-deployed Render cron build; PR #245 was merged to GitHub `main` but no Render deploy was performed (auto-deploy remains OFF).
- The 23:00:33Z media telemetry remains healthy: all media ticket counts are zero, `pending_count=0`, `failed_count=0`, `expired_lease_count=0`, `unacknowledged_upload_count=0`; database identity is the pinned production host/database and role `binance_backup_reader`, `database_read_only=True`. Media recovery remains disabled.
- Hourly fallback detected the uncovered `2026-12-22T22:37:00Z` slot and dispatched an encrypted backup recovery. Its next due slot was `23:07Z`; this dispatch was still pending/unverified in the 23:00 run. Daily slot audit was healthy for its checked slot.
- The freshness recovery remained **FAILED** for slot `2026-12-22T18:07:00Z`. Native scheduler history remained incomplete: hourly workflow listed 44 missing/failed slots in its 48-slot window; freshness workflow listed missing/failed slots `12:07Z` and `18:07Z`; health-alert workflow showed historical missing/failed scheduled slots. The watchdog reported `unhealthy_workflows=3`, then `RENDER_BACKUP_MONITOR=FAILED media_monitor=0 backup_watchdog=1`.
- The health-alert fallback was dispatched as alert-only. This is not native schedule recovery and does not make the scheduler gate PASS. The 23:00 cron failure is therefore not caused by media telemetry; it remains a fail-closed backup freshness/native-schedule watchdog failure.
- PR #245's merge SHA `6f308cdfe8348f7b141109165c7f38bbd997c774` post-merge `Phase 1 Safety Tests` run **51192926716** completed SUCCESS at 23:03:03Z. This validates the main push workflow only; it does not clear the Render watchdog or RPO gates.
- PR #244 documentation branch was rebased onto the new main SHA and its latest head is **`c1e93b38663692e095dc8ced2643c11cdf6eb05b`**. Its required hosted checks were still running at the time of this record; `run-agent` was skipped by repository policy. PR #244 remains OPEN and is not approved for merge by the PR #245 approval.
- The latest all-archive RPO inventory still has 29 unindexed candidate archives, with latest known unindexed object `binance_publisher_production-20261222T103139Z.dump.age`; the controlling theoretical eligibility boundary remains **2026-12-23 11:36:40 UTC (16:36:40 PKT)**. Do not run the freshness workflow manually merely to force a check because its conditional recovery step can dispatch an hourly backup. At/after the boundary, use a strictly read-only full RPO verification and require authenticated anchor/continuity SUCCESS with no newer unindexed object.
- No Render deploy/configuration change, secret change, production DB mutation, B2 object or retention change, archive backfill/deletion, publishing, CMS ingestion or media recovery activation occurred. Keep all production activation flags disabled; status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 11.24 Section 9 Stage 1 re-verification and receipt regression hardening (2026-12-22 23:30 UTC / 2026-12-23 04:30 PKT)

#### Live workflow and scheduler verification (read-only)
- All four required GitHub Actions workflows are API-confirmed `active`: `daily-database-backup.yml` (03:30 UTC daily), `hourly-database-backup.yml` (07 and 37 minutes each hour), `monitor-database-backup-freshness.yml` (every 15 minutes), and `backup-workflow-health-alert.yml` (17 and 47 minutes each hour). Their concurrency groups are respectively `binance-production-db-backup` (daily/hourly), `binance-production-db-backup-freshness-monitor`, and `binance-backup-workflow-health-alert`; all set `cancel-in-progress: false`.
- Read-only scheduled-event history: latest daily scheduled run **51036529755** at 10:40:15Z SUCCESS; latest completed hourly scheduled run **51132619586** at 18:11:31Z SUCCESS, with newer schedule run **51197972003** created 23:29:14Z still IN_PROGRESS at observation time; latest freshness scheduled run **51175517042** at 21:33:27Z FAILURE; latest health-alert scheduled run **51177361313** at 21:42:36Z SUCCESS. Many intervening hourly/freshness/health-alert slots are absent from native scheduled history. Workflow dispatch and Render fallback success are not counted as native scheduled-slot success.
- Live Render cron `crn-dc67756c6qcc73bao9gg` is still scheduled every 10 minutes with AutoDeploy OFF. Latest observed events at 23:10:46Z and 23:20:46Z ended `unsuccessful` with `nonZeroExit=1`. The 23:20:38Z logs show media telemetry PASS and the pinned production DB identity/read-only role PASS; hourly fallback slot `22:37Z` is RECOVERED; daily slot audit is PASS; freshness recovery remains FAILED for slot `18:07Z`; the watchdog has two unhealthy workflows and returns `RENDER_BACKUP_MONITOR=FAILED`. Native scheduler warnings remain for hourly, freshness and health-alert workflows. Do not mask this failure or deploy Render as part of this plan without separate approval.
- Latest freshness failure run **51185078129** (22:20:55Z, workflow_dispatch) still fails closed because **29** candidate B2 archives have no authenticated index record. The newest known unindexed archive remains `binance_publisher_production-20261222T103139Z.dump.age`. The theoretical candidate-expiry boundary remains 2026-12-23 11:36:40Z / 16:36:40 PKT; this is not an RPO PASS time. A full read-only RPO verification after the boundary must still prove a signed anchor and continuous coverage with no newer unindexed archive.

#### Current non-secret configuration inventory and B2 evidence boundary
- Repository variable values read for safety/configuration only: `BINANCE_AGENT_ENABLED=false`, `BINANCE_CMS_INGESTION_ENABLED=false`, `BINANCE_BACKUP_ENABLED=true`, and `BACKUP_AUTO_RECOVERY_ENABLED=true`. The latter two were already configured; no values were changed in this recheck. `BACKUP_RECEIPT_RECONCILIATION_ENABLED`, `BACKUP_RECEIPT_ACTIVE_KEY_ID`, and `BACKUP_RECEIPT_TRUSTED_KEY_IDS` are absent.
- Repository secret-name inventory confirms the backup receipt keyring secret `BACKUP_RECEIPT_HMAC_KEYRING_JSON`, dedicated read-only receipt verifier secrets `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` / `B2_RECEIPT_VERIFY_APPLICATION_KEY`, and separate bucket audit secrets `B2_AUDIT_APPLICATION_KEY_ID` / `B2_AUDIT_APPLICATION_KEY` are absent. No secret values were read. Do not reuse the broad writer or restore key for verification/audit.
- The existing receipt schema/signing/legacy-manifest compatibility and scheduled reconciliation workflow are already implemented on main. Reconciliation remains safely gated off because its explicit opt-in variable and dedicated read-only B2 credentials are absent. The B2 lifecycle/Object Lock configuration remains UNVERIFIED until the separate read-only audit key is provisioned and the existing audit workflow passes.

#### Receipt reconciliation defect found and corrected in PR #246
- During Section 9 Stage 2/3 source/test review, a signed receipt whose archive was absent from the B2 archive inventory was appended to `orphaned_receipts` twice: once while reconciling the signed document and again while reconciling the receipt-object-name inventory.
- Added a regression test first; it failed against the prior implementation because the same orphan was reported twice. The narrow fix now deduplicates this finding without changing reconciliation policy or accepting the orphan.
- PR **#246** (`fix: deduplicate orphan backup receipt findings`) is open/draft at head `033beff0ac49f3e1d28aa6acd343531124f6e929`, based on main `6f308cdfe8348f7b141109165c7f38bbd997c774`. All required hosted PR checks completed SUCCESS; `run-agent` was intentionally SKIPPED. Local focused backup reliability suite: **233 tests, 0 failures**. Full repository suite on declared dependencies: **2,397 tests, 109 skipped, 0 failures/errors**. `compileall` and `git diff --check` passed. PR #246 has not been merged; no merge approval was inferred from the request to continue the plan.

#### Section 9 stage disposition and safety
- Stage 1 live workflow/concurrency/run-history verification is complete for this checkpoint; current B2 lifecycle configuration cannot be verified without the missing audit key.
- Stages 2–4 (receipt schema, key rotation/legacy compatibility, core tests, and independent reconciliation code) were already implemented on main. PR #246 adds a regression fix to that existing implementation; live reconciliation is not yet enabled or accepted.
- Stage 5 independent fallback dispatch is operating and has verified recent hourly recovery, but native scheduler reliability and freshness/RPO remain FAILED. Stage 6 retention alignment is not accepted until the read-only B2 lifecycle/Object Lock audit succeeds. Stage 7 separate least-privilege verifier/auditor keys and receipt keyring/trust variables remain owner-provisioning blockers. Stage 8 has substantial unit/fault-path coverage but must be reconciled against the full fault-injection acceptance matrix before closure. Stage 9 has one successful disposable PostgreSQL 18 restore rehearsal and source/data comparison documented in Section 11.9; the 97-second workflow duration is not a complete end-to-end RTO measurement. Stage 10 remains gated on all prior evidence and explicit owner approval.
- No production DB writes/migrations, B2 object/manifest/retention/Object Lock changes, secret or variable changes, Render deployment/configuration changes, production restore, CMS ingestion, media recovery, or publishing activation occurred in this re-verification. Keep `BINANCE_AGENT_ENABLED=false` and `BINANCE_CMS_INGESTION_ENABLED=false`; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.25 Latest native hourly schedule success; RPO still fails on 27 legacy unindexed archives (2026-12-22 23:31 UTC / 2026-12-23 04:31 PKT)

- GitHub scheduled run **51197972003** for `hourly-database-backup.yml` was created at 23:29:14Z and completed **SUCCESS** at 23:30:13Z on main `6f308cdfe8348f7b141109165c7f38bbd997c774`. Its actual `Read-only encrypted off-site backup` job and `Create encrypted backup and upload to private B2 bucket` step both completed SUCCESS. This is a verified native scheduled backup slot, not a manual dispatch.
- Render's 23:30:02Z monitor invocation ended unsuccessful at 23:30:57Z (`nonZeroExit=1`). The 23:30:29Z log confirms media telemetry and pinned read-only production DB identity PASS; hourly slot `23:07Z` is covered by the successful native scheduled run; daily slot audit PASS. The monitor dispatched a freshness read-only check for stale/failed slot `18:07Z`, but that check completed FAILURE. The watchdog therefore reports one unhealthy workflow and `RENDER_BACKUP_MONITOR=FAILED`; native hourly/freshness/health-alert history still contains many missing/failed slots. A recent successful scheduled backup improves current coverage but does not clear historical scheduler gaps or RPO.
- Freshness recovery run **51198201075**, event `workflow_dispatch`, created 23:30:27Z, completed FAILURE. Its hourly recovery preflight was `NOT_DUE` because the 23:29 scheduled encrypted backup covered the latest due slot. The rolling RPO check still fails closed and now enumerates **27** candidate B2 archives with no authenticated index record, down from 29 at 22:20Z. The latest known unindexed archive remains `binance_publisher_production-20261222T103139Z.dump.age`. The reduction is expiry from the candidate window, not backfill, repair or receipt acceptance. The theoretical eligibility boundary remains 2026-12-23 11:36:40Z / 16:36:40 PKT; a full RPO SUCCESS is still required after it.
- PR **#246** latest head is `1c3cbfc659c6ba2a6801a88e20476ceab2602fcc` and is OPEN / READY FOR REVIEW, not merged. It contains the orphan receipt deduplication fix plus failure-injection tests for archive-upload failure and corrupted B2 read-back. Local full repository suite: **2,399 tests, 109 skipped, 0 failures/errors**; all required hosted PR checks passed; `run-agent` was intentionally skipped. No production state changed.
- This update does not authorize merging PR #246 or PR #244, provisioning/rotating credentials, enabling reconciliation, changing B2 retention/Object Lock, deploying Render, or activating publishing/CMS/media recovery. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.26 Final fault-injection expansion and hosted validation for PR #246 (2026-12-22 23:42 UTC / 2026-12-23 04:42 PKT)

- Expanded `BackupArchiveUploadFailureInjectionTests` with three explicit fail-closed cases: B2 archive upload rejection, interrupted archive upload (`TimeoutExpired`), and corrupted B2 read-back. Each test proves the backup writer does not publish a per-archive receipt, signed rolling manifest, or completion marker after the failed/incomplete archive operation.
- All three new failure-injection tests passed. Full repository suite after the complete test expansion: **2,400 tests, 109 skipped, 0 failures/errors** (declared dependency environment; 196.328 seconds). `compileall` and `git diff --check` passed.
- PR **#246** latest head `6b524cbeb57af0fb0ca496b2e4e173cf90ad90c3`; all required hosted PR checks are SUCCESS, including Python Layer 1, pull-request safety, mocked safety/announcement, Module 9, PostgreSQL security and isolated PostgreSQL 16/18 integration. `run-agent` is intentionally SKIPPED. PR #246 is OPEN / READY FOR REVIEW / NOT MERGED. No merge approval was inferred.
- Latest live freshness check **51198201075** at 23:30:27Z failed on **27** unindexed candidate archives; newest remains `binance_publisher_production-20261222T103139Z.dump.age`. The latest native hourly scheduled backup **51197972003** at 23:29:14Z did succeed, but Render's 23:30:57Z watchdog invocation still failed because the freshness recovery check failed and historical native schedule warnings remain.
- The 22-Dec reliability plan remains partially blocked by owner-provisioned B2 receipt-verifier/audit credentials and receipt-keyring/trust configuration; RPO still requires the future full-window read-only PASS, B2 lifecycle/Object Lock audit remains unverified, and one successful disposable restore does not constitute measured end-to-end RTO. Production stays **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 11.27 Latest merge and live B2 audit checkpoint (2026-12-23)

- PR #246 was code-reviewed and squash-merged at `23d57a12e162172c48af5178e0ae452bf86e8f64`; its post-merge Phase 1 Safety Tests run **51211076686** passed.
- PR #247 was code-reviewed, its four current PR checks passed, and it was squash-merged at `eb4de5ed0d7b09d910ed041f72f6be1c04e23f40`. Its shared-key workflow implementation is now on `main`.
- The default-branch read-only B2 bucket audit run **51211657558** failed closed with `B2 application key lacks readBucketRetentions capability`. The currently effective shared key therefore cannot complete the lifecycle/retention/Object Lock audit. Do not report this audit as passed.
- No key capabilities, secrets, B2 objects, lifecycle or Object Lock settings were changed. Receipt reconciliation remains disabled; no production publishing/CMS/media recovery flags were enabled.
- PR #248 contains the canonical owner decision plus this live audit failure evidence. PR #244 contains this continuation history only; its rebuilt diff is documentation-only and excludes already-merged PR #246/#247 code changes.
- Project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. The live B2 capability blocker, authenticated rolling RPO continuity, independent monitoring and restore RTO gates remain open.


### 11.28 Latest merged PRs and live B2 capability blocker (2026-12-23)

- PR #246 merged at `23d57a12e162172c48af5178e0ae452bf86e8f64`; PR #247 merged at `eb4de5ed0d7b09d910ed041f72f6be1c04e23f40`; PR #248 merged at `cfa3a079926625b9f479e04a4c038c86955a1a5f`.
- Post-merge Phase 1 safety runs for #246 and #247 passed. The corresponding #248 main push run `51212159173` completed SUCCESS, including isolated PostgreSQL 16/18 and mocked safety jobs.
- Manual B2 audit run `51211657558` reached B2 but failed closed: `B2 application key lacks readBucketRetentions capability`. The existing shared key cannot currently complete the lifecycle/retention/Object Lock audit. No credential permission or B2 setting was changed.
- Receipt reconciliation remains disabled. Do not enable it until capability gap is resolved and a successful audit/reconciliation evidence chain is obtained.
- PR #244 is now based on current main content, documentation-only, and retains the prior chronological evidence without replaying already-merged code changes.
- Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Publishing, CMS ingestion and media recovery remain disabled.

## 2026-12-23 continuation — B2 key verification and log secrecy

- PR #249 was merged normally (no admin bypass) as `0f5c11c3aad62b3f1f003dbba6a1ff565e7c6ca7` after rebasing on current `main` and passing required checks. Focused local B2 audit tests passed 5/5.
- User confirmed the Backblaze Master Application Key has `readBucketRetentions` enabled and updated GitHub repository secrets `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY` with the matching pair.
- Read-only manual B2 bucket audit run `51221510419` passed on `main` (`2026-12-23T01:46:12Z`). It authenticated and read bucket lifecycle and Object Lock configuration. Bucket `binance-w2e-db-backups-2026` is private (`allPrivate`); Object Lock is disabled with no default retention; daily prefix lifecycle hides after 14 days and deletes 1 day after hiding.
- **User's explicit security requirement:** B2 Master Application Key ID and secret must never be printed or logged anywhere. This includes workflow logs, Python diagnostics, exceptions, debug output, shell tracing, tests, and tool output. Only non-secret capability names and status may be emitted. Maintain regression tests for leakage prevention. Previous audit logs masked both credential fields; no key value was exposed.
- No B2 settings, objects, keys, permissions, restore credentials, production database, Render deployment, publishing, or CMS ingestion were changed by the audit.
- Production status remains **NO-GO**. Continue the 22 December backup reliability plan; do not treat a successful bucket read as proof of Object Lock protection or full backup reliability.


### 11.29 PR #251 merge, read-only RPO recheck, receipt reconciliation and disposable-target diagnosis (2026-12-23 10:24 UTC)

- PR **#251** (`fix: add side-effect-free backup RPO dispatch`) was squash-merged to `main` at `183f682a7e7fd748b0267810d5ce39eb0b926d5e`. The new `read_only_check` workflow_dispatch input defaults to false; when true, it skips the recovery-capable job and runs a separate B2 verification job with GitHub Actions `contents: read` permission only. It invokes `scripts/check_backup_freshness.py` and has no recovery-dispatch token/API environment. Existing scheduled and default manual recovery behavior is unchanged.
- PR #251 required hosted checks passed: Python Layer 1 (2,402 passed, 109 skipped), Module 9 mocked safety (570 passed), PostgreSQL 16/18 integration and other required safety checks. Post-merge Phase 1 Safety Tests run **51307642040** completed SUCCESS. The workflow's B2 application key remains the shared writer-capable key; code-path read-only is not credential-level least privilege.
- Freshness recovery run **51308064007** at 10:20:41Z failed closed after the recovery preflight completed successfully. The exact remaining unindexed candidate archives were `20261222T093058Z`, `20261222T100132Z`, `20261222T100341Z`, and `20261222T103139Z`. This confirms the expected legacy-manifest candidate-window blocker, not a B2 authentication failure. The last archive remains the conservative expiry boundary: do not dispatch the read-only RPO check until strictly after **2026-12-23 11:36:40Z**; this is only the earliest recheck time, not a predicted PASS. Require the actual authenticated 24-hour RPO PASS.
- The new read-only mode was not run early because the boundary had not elapsed. The default recovery-capable path was observed in run 51308064007; its recovery preflight reported the due slot covered, then RPO validation failed on the four legacy archives.
- One manual receipt reconciliation run **51308534367** was performed after temporarily setting repository variable `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`. It reached B2 and completed inventory/receipt checks without writing B2 objects. Result: **34 receipts checked, 248 archives checked, 199 missing receipts, 15 legacy-index-only records**, overall FAIL. The receipt-keyring JSON, active key ID and trusted-key ID variables were empty in the job environment. No receipts or manifests were fabricated/backfilled. The opt-in variable was then set to **false** and verified false, so scheduled reconciliation remains disabled and will not repeatedly emit known failures. `BINANCE_BACKUP_ENABLED` remains true.
- Read-only B2 bucket audit run **51221510419** succeeded. Bucket `binance-w2e-db-backups-2026` is private; Object Lock is disabled and default retention is unset; lifecycle hides `postgres/daily/` objects after 14 days and deletes them one day after hiding. This is observed configuration, not an accepted immutable-backup posture. Backblaze documents that Object Lock can be enabled on an existing eligible bucket, but it cannot be disabled afterward; default retention only protects objects uploaded/copied after the default is configured, not existing objects. Enabling it or choosing Governance/Compliance retention is an irreversible policy decision and was not performed. Sources: https://www.backblaze.com/docs/en/cloud-storage-object-lock and https://www.backblaze.com/docs/cloud-storage-enable-object-lock-or-a-legal-hold-on-an-existing-bucket.
- Disposable DB acceptance run **51102836016** failed for a distinct reason: the pinned disposable target `binance_pg18_restore_acceptance_20261222` already contains user relation objects. The acceptance script intentionally requires an empty target and rejects it before passing identity/TLS acceptance. No relation was dropped and no database was wiped. Correct remediation is a newly provisioned empty disposable restore target plus owner-controlled update of the matching DSN secret and expected database/host variables; do not weaken the empty-target check or repurpose production.
- No production database write/migration, B2 object/manifest/retention/Object Lock mutation, secret read/exposure/rotation, Render deployment/configuration change, production restore, CMS ingestion, media recovery, or publishing activation occurred. Preserve the B2 master key ID and secret secrecy invariant. Overall status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 11.30 Authenticated RPO pass and Render watchdog recovery (2026-12-23 11:40 UTC)

- After the last legacy unindexed archive `binance_publisher_production-20261222T103139Z.dump.age` aged out of the checker's 24-hour window plus 1-hour maximum-gap allowance and 5-minute clock-skew allowance, the strictly-after-boundary read-only run **51322553962** was dispatched at 11:36:43Z on main `ef6a345315cee41d51ddd313505509438ebfd88d`.
- Run **51322553962** completed SUCCESS at 11:37:12Z. Its `Read-only authenticated B2 RPO verification` job and `Verify authenticated encrypted backups without recovery side effects` step passed; the recovery-capable job `Verify recent encrypted production backup in B2` was SKIPPED. Exact output: `BACKUP_RPO=PASS window_hours=24 max_gap_seconds=2666 checked_backups=50`; `BACKUP_FRESHNESS=PASS` for `binance_publisher_production-20261223T113120Z.dump.age`, age 0.10 hours. The 2,666-second maximum gap is below the 3,600-second limit. This proves the authenticated rolling 24-hour RPO at this observation time; it does not prove sustained native schedule cadence or the separate PITR RPO.
- Render's 11:30Z cron run `crn-dc67756c6qcc73bao9gg-29967090` ended unsuccessful (`nonZeroExit=1`, not evicted) before the read-only RPO check completed. Its watchdog showed freshness recovery FAILED and hourly recovery DISPATCHED for due slot 11:07Z. That existing automatic hourly recovery run **51321403788** was created 11:30:39Z and completed SUCCESS at 11:32:01Z; the encrypted archive `binance_publisher_production-20261223T113120Z.dump.age` was uploaded and verified. The workflow log showed `BACKUP_RECOVERY_DISPATCH=true`. This was the existing Render watchdog's configured automatic recovery dispatch, not a manual recovery dispatch made for the RPO recheck. No secret values were emitted.
- The next Render cron run `crn-dc67756c6qcc73bao9gg-29967100` started 11:40:09Z and ended SUCCESS at 11:40:47Z. Its logs confirmed `BACKUP_HOURLY_RECOVERY=RECOVERED`, `BACKUP_FRESHNESS_RECOVERY=RECOVERED`, daily/hourly/freshness/health-alert watchdog checks PASS or HEALTHY, `INDEPENDENT_BACKUP_WATCHDOG=HEALTHY`, and `RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true`. Historical missing native scheduled slots remain explicit SCHEDULER_WARNINGs; they did not make this invocation fail. Media recovery remained disabled and media telemetry had zero pending/failed/expired items.
- Root-cause disposition: the original first failure on 22-Dec run **51036900298** was the checker requiring a B2 SHA-1 field that is absent for large-file objects; PR #220 fixed that assumption by validating the signed manifest against immutable B2 file ID and size. Subsequent failures were the strict authenticated-index gate encountering legacy archives created before the signed index rollout. Once the final legacy archive left the candidate window, the read-only 24-hour authenticated RPO check passed and the next Render cron returned healthy. This was not an OOM, eviction, deployment crash, or Render scheduler crash.
- PR **#253** (`fix/freshness-watchdog-readonly-dispatch`, head `8a7cdad881a0395bea2cdf3d42429445ecf02cf4`) remains draft/unmerged. It explicitly adds `read_only_check: true` to watchdog freshness dispatches; targeted tests and hosted CI passed. It was not merged or deployed. The 11:30 automatic recovery dispatch occurred on main before this safety fix is merged.
- No Render configuration/deployment, Neon configuration, production DB write/migration, B2 lifecycle/Object Lock change, credential rotation, receipt backfill/re-sign, publishing, CMS ingestion, or media recovery activation occurred in this checkpoint. The read-only RPO workflow did not mutate B2. The separate existing automatic hourly backup recovery did upload one new encrypted backup archive as described above.
- Restore evidence refinement: existing disposable restore run **51134785562** (2026-12-22 18:21:27Z–18:23:04Z, source commit `29e819dcf3fb9986224c643d51c9504373bb8842`) completed the AGE decrypt and `pg_restore` command successfully against the pinned PostgreSQL 18.7 target `binance_pg18_restore_acceptance_20261222`. The restore script's preflight verified the target had zero user relation objects at execution time. A read-only Neon check on 2026-12-23 confirmed the now-populated target contains 54 user tables, 10 sequences, 111 indexes, 609 constraints and zero invalid indexes; all 54 tables, 10 sequences and 111 indexes are owned by `binance_backup_restore`; no unvalidated constraints were found. The restore role is not superuser, CREATEDB, CREATEROLE, replication or BYPASSRLS. This proves encrypted archive decryption and structural restore command completion, but **does not** prove application-role ownership or ACL recovery: the restore command deliberately uses `--no-owner --no-acl`, and its own log says full application, ownership and ACL verification remains required. The target is now populated and must not be wiped or reused; provision a separate empty disposable target only if another restore drill is required. Measured end-to-end RTO <=4h remains unproven.
- Remaining production gates: dedicated least-privilege B2 audit/receipt-verifier credentials and receipt keyring/trust configuration remain open; Object Lock is disabled and no default retention is set; PITR RPO and sustained native schedule cadence remain unproven; Neon endpoint-to-project mapping and historical owner-membership issue require current evidence. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Keep publishing/CMS ingestion/media recovery disabled and do not infer release authorization from this RPO pass.
- Security: Backblaze B2 Master Application Key ID and secret remain redacted and must never appear in workflow logs, diagnostics, test output, or handoff notes.

### 11.31 Read-only Neon owner-membership recheck — elevated role grants remain (2026-12-23)

- Read-only Neon inventory identified the current PG16 publisher project `withered-cherry-74978567`, default branch `br-dry-sun-azrjwevu`, database `binance_publisher_production`, owner `binance_publisher_owner`. The connected role for the SQL checks was `binance_backup_reader`; no writes were executed.
- `pg_auth_members` confirms two direct grants to `binance_publisher_owner` made by `cloud_admin`: `binance_publisher_migrator` (admin_option=true, inherit_option=false, set_option=false) and `neon_superuser` (admin_option=false, inherit_option=true, set_option=true). The owner can set role `neon_superuser`; it inherits that role's elevated attributes.
- The owner role itself has `rolsuper=false`, but its effective attributes are `rolcreatedb=true`, `rolcreaterole=true`, `rolreplication=true`, and `rolbypassrls=true`. This is a confirmed least-privilege/security blocker, not a speculative stale membership. The direct `binance_publisher_migrator` membership also remains present, even though it is not inheritable/settable by the owner.
- Neon SQL confirms `cloud_admin` is the actual superuser and grantor. No attempt was made to revoke either membership. Required Neon-admin action remains to remove the unauthorized direct grants, at minimum `REVOKE neon_superuser FROM binance_publisher_owner;` and `REVOKE binance_publisher_migrator FROM binance_publisher_owner;`, executed by the authorized Neon admin/grantor, then re-query `pg_auth_members`, effective role attributes, and application migration permissions. Do not attempt to bypass the grantor boundary with the backup reader or owner role.
- The separate PG16 project `orange-glade-36037611` (`Binance-bot-production`) has default database `binance_bot_production` owned by `binance_bot_staging_owner`; it is not a substitute for the publisher production database or the pinned PG18 restore acceptance target.
- The Render monitor's configured source host `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech` still does not match any endpoint in the currently connected Neon project inventory. This remains an unresolved endpoint/account mapping issue; do not infer that the Render DSN is wrong or change it without owner confirmation and authoritative mapping evidence.
- No role membership, Neon database, branch, endpoint, credential, or privilege was modified. Production remains **NO-GO**.

### 11.32 Neon managed-role semantics correction and least-privilege verification (2026-12-23)

This entry supersedes the security-blocker conclusion in Section 11.31. It is based on Neon documentation updated 2026-12-22 and fresh read-only SQL verification on the publisher production database. No database role, membership, credential, or privilege was changed.

- Official Neon documentation explicitly states that project-owner roles receive `neon_superuser` membership from Neon with grantor `cloud_admin`; customer roles do not have the ADMIN option on `neon_superuser`, and `REVOKE neon_superuser FROM <role>` therefore fails with SQLSTATE 42501. This is documented managed-platform behavior, not a customer-removable unauthorized grant. Reference: https://neon.com/docs/manage/roles
- Neon further documents PostgreSQL 16+ automatic creator membership: when a `neon_superuser` role creates another role using SQL, PostgreSQL records the creator's membership in the created role with `ADMIN=true, INHERIT=false, SET=false`, with `cloud_admin` as grantor. The creator cannot revoke or change this platform-generated grant. This membership adds no privileges beyond those the creator already has. Reference: https://neon.com/docs/manage/database-access
- Fresh read-only query against project `withered-cherry-74978567`, branch `br-dry-sun-azrjwevu`, database `binance_publisher_production`, PostgreSQL 16.16 reconfirmed:
  - `binance_publisher_owner -> neon_superuser`: grantor `cloud_admin`, ADMIN=false, INHERIT=true, SET=true. This is the Neon-managed owner baseline.
  - `binance_publisher_owner -> binance_publisher_migrator`: grantor `cloud_admin`, ADMIN=true, INHERIT=false, SET=false. This matches the documented PostgreSQL 16 creator-membership behavior; it does not make the owner inherit or SET ROLE to migrator.
  - `binance_publisher_migration_login -> binance_publisher_migrator`: grantor `binance_publisher_owner`, ADMIN=false, INHERIT=false, SET=true. This is the intended explicit migration-login path.
- Role attribute verification:
  - `binance_publisher_app`: LOGIN=true; SUPERUSER=false; CREATEDB=false; CREATEROLE=false; REPLICATION=false; BYPASSRLS=false.
  - `binance_publisher_migration_login`: LOGIN=true; SUPERUSER=false; CREATEDB=false; CREATEROLE=false; REPLICATION=false; BYPASSRLS=false; INHERIT=false.
  - `binance_publisher_migrator`: LOGIN=false; SUPERUSER=false; CREATEDB=false; CREATEROLE=false; REPLICATION=false; BYPASSRLS=false.
  - `binance_publisher_owner`: Neon-managed administrative owner role; its effective elevated attributes are expected from its `neon_superuser` membership and must not be used as the application runtime identity.
- Correct disposition: close the alleged `neon_superuser` revoke blocker as **documented Neon-managed behavior**. Do not ask a Neon admin to revoke it; do not attempt to delete/recreate the owner or migrator roles; do not change role memberships as a workaround. Keep the application runtime on `binance_publisher_app` and migrations on the existing `binance_publisher_migration_login -> binance_publisher_migrator` path. Continue to verify the actual Render runtime principal without exposing connection strings or secrets.
- This correction does **not** certify all application grants, object ownership/ACLs, Render endpoint mapping, backup/restore, PITR, RPO continuity, or production readiness. Those remain separate acceptance gates. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; publishing, CMS ingestion, and media recovery remain disabled.


### 11.33 Render hourly recovery dispatch race and bounded completion verification (2026-12-23 12:30–12:46 UTC)

- A later Render backup-monitor invocation failed with `nonZeroExit=1` after the hourly watchdog dispatched recovery for the uncovered 12:07Z slot. The watchdog logged `BACKUP_HOURLY_RECOVERY=DISPATCHED`, then immediately treated the still-running recovery as unhealthy and exited before GitHub Actions had completed the backup. This is a distinct asynchronous state-handling defect; it is not an OOM, Render eviction, scheduler crash, or evidence that the encrypted backup job itself failed.
- The dispatched GitHub Actions recovery subsequently completed successfully about **62 seconds after dispatch**. This confirms the failure mechanism: the dispatch endpoint acknowledged the workflow before the workflow's encrypted backup job completed, while the Render watchdog did not wait for completion before deciding its exit status.
- Focused code trace found that `scripts/independent_backup_watchdog.py` immediately propagated the `dispatched`/in-flight state as unhealthy. The hourly recovery helper also did not return workflow identity for an already-running `workflow_dispatch`, preventing the caller from safely polling the existing run.
- PR **#255** (`fix: wait for dispatched hourly backup verification`) adds workflow ID and dispatch timestamp to new and existing in-flight dispatch results; polls the matching GitHub Actions workflow read-only for up to 90 seconds at 5-second intervals; and reports recovery PASS only after the workflow completes and the encrypted off-site backup job is verified successful. API errors, malformed evidence, failed jobs, and timeout remain fail-closed. The wait path never issues another dispatch.
- PR **#255** (`fix/hourly-watchdog-wait-for-recovery-20261223`) was reviewed against exact head `d3825a3cd5e79c9ace0f5c436ef4ca8ae2a02e54`; all required hosted PR checks passed, with `run-agent` intentionally skipped by repository policy. Focused backup watchdog + workflow health suites passed **124 tests**; `compileall` and `git diff --check` passed. It was squash-merged at **`78127377031a0823a5e3b9cd708a126648f2a079`** on 2026-12-23 at 12:49:22Z. Post-merge Phase 1 Safety Tests run **51336281964** was queued at 12:49:25Z and had not yet reached a terminal result at this record. The full local discovery run executed 2,343 tests with 107 skipped and 63 import errors in this local environment, including missing `Pillow` (`PIL`) and `psycopg`; it is not a clean full-suite pass and must not be reported as one.
- PR **#253** was refreshed onto current `main` after PR #255 merged. Its latest head is `c287133e96ee684a4c8054bdf71fbb931135acb7`; it now retains the explicit `read_only_check: true` dispatch and adds bounded completion verification for the read-only freshness job. It remains OPEN / DRAFT / UNMERGED; hosted checks were in progress at the 12:55Z observation. PR **#254** is this continuation-documentation PR and remains OPEN / DRAFT / UNMERGED pending its refreshed checks.
- No Render deploy/configuration change, GitHub secret change, production DB mutation, B2 object/retention/Object Lock change, receipt backfill/re-sign, publishing activation, CMS ingestion activation, or media-recovery activation occurred. The code fix is not live in Render until separately merged and deployed through its release gates. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; keep publishing, CMS ingestion and media recovery disabled.
- Preserve the secrecy invariant: Backblaze B2 Master Application Key ID and secret must never be printed, logged, echoed, or included in test/tool output.


### 11.34 Follow-on freshness dispatch race observed after hourly fix (2026-12-23 12:40–12:55 UTC)

- After PR #255 was merged, the next Render monitor run **29967160** started at 12:40:18Z and ended unsuccessful at 12:40:48Z (`nonZeroExit=1`, not evicted). Its logs show hourly recovery already `RECOVERED` for slot `2026-12-23T12:07:00Z`, but freshness recovery was `DISPATCHED` for slot `2026-12-23T06:07:00Z`. The independent watchdog then logged `ALERT` for `monitor-database-backup-freshness.yml` because the read-only check was still in flight, and returned `RENDER_BACKUP_MONITOR=FAILED media_monitor=0 backup_watchdog=1`.
- The next Render run **29967170** started at 12:50:19Z and ended SUCCESS at 12:50:49Z. It observed the same freshness workflow run completed successfully within the one-hour health window, logged `BACKUP_FRESHNESS_RECOVERY=RECOVERED`, `INDEPENDENT_BACKUP_WATCHDOG=HEALTHY`, and `RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true`. This confirms the second asynchronous dispatch/completion race; the 12:50 success does **not** validate the new wait code because Render auto-deploy is disabled and the service had not been updated to the merged main commit.
- Root cause: `recover_missed_freshness_slot` dispatched the read-only B2 check and returned immediately; `main()` marked the stale initial freshness snapshot unhealthy before the dispatched run could complete. The freshness dispatch path also lacked workflow ID/dispatch-time identity for safe polling.
- PR **#253** was refreshed to current main `78127377031a0823a5e3b9cd708a126648f2a079` at head **`c287133e96ee684a4c8054bdf71fbb931135acb7`**. It retains `read_only_check: true`, records exact-slot workflow identity, waits up to 90 seconds at 5-second intervals, and requires both the `Read-only authenticated B2 RPO verification` job and `Verify authenticated encrypted backups without recovery side effects` step to succeed. Only a verified current dispatch can clear the stale initial health snapshot; older recovery runs remain unable to mask a stale latest run. API errors, missing job/step, failed result, and timeout fail closed; no repeat dispatch occurs during polling.
- Focused backup watchdog + workflow health suites on PR #253 pass **129 tests**. `compileall` and `git diff --check` pass. All required hosted checks passed on the exact head; `run-agent` was intentionally skipped. PR #253 was squash-merged at **`eb2667cace44d3502676086b2d6ff6cb84c8e9fe`** on 2026-12-23 at 12:56:36Z. Post-merge Phase 1 Safety Tests run **51337663974** was queued at 12:56:38Z and had not yet reached a terminal result at this record.
- PR #255's post-merge Phase 1 Safety Tests run **51336281964** completed SUCCESS at 12:50:21Z. PR #255 is merged at `78127377031a0823a5e3b9cd708a126648f2a079`.
- Render service `binance-media-upload-recovery` remains `autoDeploy=no`, `autoDeployTrigger=off`, branch `main`; no deployment was triggered. The 12:50 run still used the pre-fix deployed service code. No Render deployment/configuration change, GitHub secret change, B2 object/retention mutation, DB write, publishing, CMS ingestion, or media-recovery activation occurred.
- Historical native scheduler gaps remain `SCHEDULER_WARNING`s and are not resolved by these dispatch-wait fixes. The authenticated 24-hour RPO pass is still a point-in-time result, not proof of sustained schedule cadence or PITR. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; publishing, CMS ingestion and media recovery remain disabled.


### 11.35 Freshness dispatch wait merged; Render deployment remains intentionally pending (2026-12-23 12:56 UTC)

- PR **#253** was merged at `eb2667cace44d3502676086b2d6ff6cb84c8e9fe` after all required PR checks passed on head `c287133e96ee684a4c8054bdf71fbb931135acb7`; `run-agent` was intentionally skipped by repository policy.
- The merge adds bounded read-only verification for the exact-slot freshness recovery dispatch, including required job and step success. This complements PR #255's already-merged hourly recovery completion wait. Both known Render dispatch/completion races now have code-level fixes on `main`.
- Post-merge Phase 1 Safety Tests run **51337663974** completed **SUCCESS** at 12:57:34Z.
- Render service `binance-media-upload-recovery` was re-read after both merges: `autoDeploy=no`, `autoDeployTrigger=off`, branch `main`; `lastSuccessfulRunAt=2026-12-23T12:50:47Z`. The only Render events after 12:50 were the existing 12:50 cron start/end; no deployment event was observed. The 12:50 successful run used the previously deployed code, before PR #253 merged. **Neither fix is live on Render yet.** No deployment was triggered because prior deployment approval was limited to the earlier `ef6a345` deployment and does not authorize this new deployment.
- PR **#254** remains OPEN / DRAFT / UNMERGED with the latest continuation document update. Its hosted checks were queued/in progress after the latest push.
- The latest 12:50 Render run was healthy, but it only observed the already-completed freshness run; it is not a live test of the new bounded wait. A real Render validation must occur only after separately authorized deployment, then must exercise a dispatch that remains in flight long enough to prove the monitor waits and exits success after the required job/step verification.
- Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Historical native scheduler gaps, PITR RPO, sustained RPO cadence, B2 least-privilege audit/receipt verification, Object Lock/retention posture, full restore ACL/application validation and RTO proof remain separate gates. Publishing, CMS ingestion and media recovery remain disabled.

### 11.36 Final PR and post-merge status reconciliation (2026-12-23 13:01 UTC)

This section supersedes any earlier statements in Sections 11.31–11.35 that described PR #253 or #254 as open/draft/unmerged, or their post-merge Phase 1 Safety Tests as queued/in progress.

- PR **#255** (hourly backup dispatch completion wait) is merged at `78127377031a0823a5e3b9cd708a126648f2a079`; post-merge Phase 1 Safety Tests run **51336281964** completed SUCCESS at 12:50:21Z.
- PR **#253** (read-only freshness dispatch completion wait) is merged at `eb2667cace44d3502676086b2d6ff6cb84c8e9fe`; post-merge Phase 1 Safety Tests run **51337663974** completed SUCCESS at 12:57:34Z.
- PR **#254** (this continuation context update) is merged at `b59668596a0243e27c09c9544d7e7e88da20c6f5`; post-merge Phase 1 Safety Tests run **51338331581** completed SUCCESS at 13:01:15Z.
- Current `main` is `b59668596a0243e27c09c9544d7e7e88da20c6f5`. Both watchdog dispatch/completion fixes and the updated context document are now merged. Their PR check suites passed; `run-agent` was intentionally skipped by repository policy.
- Render service `binance-media-upload-recovery` remains `autoDeploy=no` and `autoDeployTrigger=off`. The last verified Render cron event is the 12:50:49Z success, running the pre-fix deployed code. No deployment was triggered. The merged fixes are **not live on Render** until an explicitly authorized deployment is performed and then verified.
- The two Render dispatch races are fixed in GitHub `main`, but this does not close the remaining production gates: sustained native schedule cadence, PITR RPO, B2 least-privilege audit/receipt verification, retention/Object Lock posture, complete application-role/ACL restore acceptance, measured RTO, and Render-to-Neon endpoint mapping remain open. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Publishing, CMS ingestion and media recovery remain disabled.

### 11.37 Live Render run after merges: old hourly watchdog still deployed (2026-12-23 13:00–13:01 UTC)

- Render cron run **29967180** started at 13:00:31Z and ended unsuccessful at 13:01:24Z with `nonZeroExit=1`, `evicted=false`. This is not an OOM or Render eviction.
- Logs show `BACKUP_HOURLY_RECOVERY=DISPATCHED` for slot `2026-12-23T12:37:00+00:00`; `BACKUP_FRESHNESS_RECOVERY=RECOVERED` for slot `2026-12-23T06:07:00Z`; and `INDEPENDENT_BACKUP_WATCHDOG=ALERT workflow=hourly-database-backup.yml reason=hourly encrypted backup recovery is pending; completion remains unverified`. Final status: `INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows=1`, `RENDER_BACKUP_MONITOR=FAILED media_monitor=0 backup_watchdog=1`.
- The dispatched hourly GitHub Actions workflow is **51338478915**, created at 13:00:54Z, event `workflow_dispatch`, status `in_progress` at 13:01:02Z. Its job `Read-only encrypted off-site backup` was still running the PostgreSQL/age/rclone setup; upload/verification steps had not started at that observation. Do not dispatch another backup while this run is in flight; verify its final job result and encrypted B2 artifact once it completes.
- This is the same hourly dispatch/completion race fixed by merged PR #255. The Render service is still running the pre-fix deployed code: service settings remain `autoDeploy=no` and `autoDeployTrigger=off`; no deployment event occurred after merges. The 13:00 failure therefore does not demonstrate a regression in merged `main`; it demonstrates that the old deployed watchdog still exits before its asynchronously dispatched recovery completes.
- The 13:00 logs also show the freshness path itself `RECOVERED`; the outstanding failing workflow in this invocation is hourly backup recovery. Historical native scheduler coverage warnings remain separate and continue to be reported as `SCHEDULER_WARNING`s.
- No manual re-dispatch, Render deployment, production DB write, B2 retention/Object Lock mutation, credential change, publishing activation, CMS ingestion activation, or media-recovery activation was performed. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. The merged fixes require explicit deployment authorization and post-deployment verification before being considered live.

### 11.38 Completion of the 13:00 backup run and pending-state correction (2026-12-23 13:06 UTC)

This section supersedes the in-progress observation for run 51338478915 in Section 11.37.

- GitHub Actions hourly backup run **51338478915** completed **SUCCESS** at **13:06:11Z**; job `Read-only encrypted off-site backup` completed successfully. Its `Create encrypted backup and upload to private B2 bucket` step succeeded and logged that the encrypted PostgreSQL archive was uploaded and verified. No B2 Master Application Key ID or secret was emitted in this report.
- The run took **5m17s** from dispatch (13:00:54Z) to completion. GitHub logs show apt package-index refresh and installation of PostgreSQL client, age and rclone consumed about 4m30s; the backup upload/verification step then completed. Therefore the 90-second completion wait in PRs #255/#253 is intentionally bounded and cannot treat a still-running workflow as terminal failure.
- PR **#257** (`fix/render-pending-recovery-status-20261223`) was opened from current main `b59668596a0243e27c09c9544d7e7e88da20c6f5`, latest head **`b0208c52a5d166dcf8ca496cc6c56b87f2e6a0d8`**. It changes an in-flight workflow that remains queued/running after the 90-second poll into an explicit `PENDING` state, not `FAILED`; keeps alert fallback active; returns child exit code 75 (EX_TEMPFAIL); and maps that code to `RENDER_BACKUP_MONITOR=PENDING` with outer Render monitor exit 0. It does **not** mark backup health PASS. The watchdog log parser recognizes PENDING and remains `INCOMPLETE`/unhealthy until a later check verifies completion. Missing workflow, failed job, missing verification evidence, media-monitor failure, or terminal backup failure still produce non-zero status.
- Focused watchdog/workflow-health/Render-monitor suites on PR #257 pass **168 tests**; `compileall` and `git diff --check` pass. Hosted checks on exact head were in progress at this observation; `run-agent` is intentionally skipped by repository policy.
- No Render deployment/configuration, GitHub secret, production DB, B2 object/retention/Object Lock, credential, publishing, CMS ingestion, or media-recovery change was made. Render `autoDeploy=no`; the 13:00 Render failure used the old deployed code. PR #257 is not yet merged or deployed.
- Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. The pending-state design preserves visibility and alerting without confusing a long-running backup with a failed Render monitor process; the next scheduled run must still verify the final backup result.

### 11.39 Pending-state fix merged; 13:10 backup verification (2026-12-23 13:14–13:15 UTC)

This section supersedes the PR #257 open/draft status in Section 11.38.

- PR **#257** (`fix/render-pending-recovery-status-20261223`) was reviewed on exact head `b0208c52a5d166dcf8ca496cc6c56b87f2e6a0d8`, all required hosted checks passed, and it was squash-merged at **`c29b3c95ea68b5b8b5467a29d1db913ad988e1ca`** on 2026-12-23 at 13:14:40Z. Post-merge Phase 1 Safety Tests run **51341209352** was in progress at the 13:14:57Z observation.
- The merged pending-state behavior preserves the distinction between monitor execution and backup health: a still-running workflow after the bounded poll is `PENDING` (not `FAILED`), alert fallback remains active, the watchdog child returns 75, and the Render wrapper logs `RENDER_BACKUP_MONITOR=PENDING` while exiting 0. Log health remains `INCOMPLETE`/unhealthy until a later run verifies the backup. Missing workflow, failed job, missing verification evidence, or media-monitor failure still fails closed.
- Render cron run **29967190** started at 13:10:09Z and completed SUCCESS at 13:10:40Z. It verified hourly recovery run **51338478915** as successful (`DAILY_BACKUP_HOURLY_COVERAGE_CHECK ... verified=true`), reported `BACKUP_HOURLY_RECOVERY=RECOVERED`, `BACKUP_FRESHNESS_RECOVERY=RECOVERED`, `INDEPENDENT_BACKUP_WATCHDOG=HEALTHY`, and `RENDER_BACKUP_MONITOR=HEALTHY`. This confirms the 13:00 backup completed and was subsequently observed; it does not exercise the new pending state because the workflow was already complete by 13:10.
- Render service remains `autoDeploy=no`, `autoDeployTrigger=off`; no deployment event occurred. The 13:10 run still used the pre-fix deployed code. PRs #255, #253 and #257 are merged to GitHub `main`, but their behavior is not live on Render until a separately authorized deployment is completed and verified.
- Current `main` is `c29b3c95ea68b5b8b5467a29d1db913ad988e1ca`. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; sustained schedule cadence, PITR RPO, B2 least-privilege audit/receipt verification, retention/Object Lock posture, full restore ACL/application validation, measured RTO and Render-to-Neon endpoint mapping remain open. Publishing, CMS ingestion and media recovery remain disabled.

### 11.40 PR #257 post-merge CI completed (2026-12-23 13:15 UTC)

- Post-merge Phase 1 Safety Tests run **51341209352** for PR #257 completed **SUCCESS** at 13:15:45Z. Isolated PostgreSQL integration acceptance, PostgreSQL 16, PostgreSQL 18 and mocked safety checks all passed.
- Current `main` remains `c29b3c95ea68b5b8b5467a29d1db913ad988e1ca`. PRs #255, #253, #254 and #257 are merged; the pending-state correction is covered by both its PR checks and post-merge Phase 1 checks.
- PR #256 is the documentation status-correction PR and is still OPEN / DRAFT / UNMERGED at head `f64c0999e2d2dc0b819ddc3970278fb94d52951d`; its hosted checks were queued after the latest documentation update.
- Render remains `autoDeploy=no`, `autoDeployTrigger=off`, with last successful cron run 13:10:34Z. No deployment has been authorized or performed. The merged pending-state code is not live on Render.

### 11.41 Render watchdog deployment and first live post-deploy recovery verification (2026-12-23 13:20–13:32 UTC)

This section supersedes the earlier statements in Sections 11.38–11.40 that the merged watchdog/pending-state changes were not yet deployed to Render.

- Explicit user approval to deploy the current `main` was received in ChatGPT on 2026-12-23. Render Cron service `binance-media-upload-recovery` (`crn-dc67756c6qcc73bao9gg`, workspace `tea-db8u854s728c73b3pr60`) was manually deployed from `main` at commit **`ae19ff3554e689191d3d3aac2bdcfdff40702f4d`**. Deployment **`dep-dclsl1qvcj2c739s4rk0`** and build **`bld-dclsl1qvcj2c739s4rkg`** both completed SUCCESS; deployment became LIVE at **13:20:38Z**.
- Render service configuration remains branch `main`, schedule `*/10 * * * *`, command `python scripts/run_render_backup_monitor.py`, `autoDeploy=no`, `autoDeployTrigger=off`. No service configuration or environment variables were changed.
- Render cron run **29967200** started at 13:20:18Z during deployment and completed SUCCESS at **13:20:51Z**. Its post-deploy logs showed the monitor running, media recovery disabled, zero pending/failed/expired media records, read-only database monitoring as `binance_backup_reader`, `INDEPENDENT_BACKUP_WATCHDOG=HEALTHY`, and `RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true`.
- Render cron run **29967210** started at 13:30:17Z and completed SUCCESS at **13:32:00Z**. It dispatched and verified hourly encrypted backup workflow **51344370610** (event `workflow_dispatch`, head SHA `ae19ff3554e689191d3d3aac2bdcfdff40702f4d`), which completed SUCCESS at **13:31:48Z**. The exact job `Read-only encrypted off-site backup` and step `Create encrypted backup and upload to private B2 bucket` completed SUCCESS; the upload/verification step ran 13:31:06–13:31:45Z. Render logs then reported `BACKUP_HOURLY_RECOVERY=RECOVERED`, `INDEPENDENT_BACKUP_WATCHDOG=HEALTHY`, and `RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true`.
- This is the first verified live Render execution of the merged hourly/freshness dispatch-completion fixes after deployment. The `PENDING` path from PR #257 was not exercised by these two runs: the 13:30 dispatched backup completed within the 90-second bounded wait. Do not claim PENDING runtime acceptance until a controlled in-flight run exceeds that wait and the subsequent monitor confirms completion.
- Historical native scheduled-slot gaps remain visible as `SCHEDULER_WARNING` (the 13:30 monitor reported 48 checked hourly slots and missing historical schedule slots, including the 13:07 UTC slot before the recovery dispatch). The latest due slot was covered by a successfully dispatched and verified encrypted backup, so the current watchdog health was HEALTHY; this does **not** erase historical cadence gaps or prove sustained native schedule reliability.
- Media recovery remains disabled (`MEDIA_RECOVERY_ENABLED` is not true); no publishing or CMS ingestion was enabled. The monitor reports zero pending/failed/expired media records and read-only database access. No production database write, migration, B2 retention/Object Lock change, credential rotation, or backup-object mutation was performed by this deployment.
- Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Open gates remain: sustained native backup schedule cadence, independently proven rolling RPO/PITR, dedicated least-privilege B2 audit/receipt verification, approved retention/Object Lock posture, complete application-role/ACL and application-invariant restore acceptance, measured RTO, and Render-to-Neon endpoint mapping. The 13:30 successful backup and watchdog health are point-in-time evidence only, not closure of those gates.

### 11.42 Fresh authenticated rolling-24h B2 RPO verification after deployment (2026-12-23 13:35 UTC)

- A manual dispatch of `monitor-database-backup-freshness.yml` was explicitly configured with `read_only_check=true` on `main` commit `ae19ff3554e689191d3d3aac2bdcfdff40702f4d`. GitHub Actions run **51345241816** completed SUCCESS at **13:35:19Z**; job **158626510668** (`Read-only authenticated B2 RPO verification`) and step `Verify authenticated encrypted backups without recovery side effects` completed SUCCESS. The backup/recovery job was correctly skipped.
- Authenticated output: **`BACKUP_RPO=PASS window_hours=24 max_gap_seconds=2666 checked_backups=50`** and **`BACKUP_FRESHNESS=PASS`** for `binance_publisher_production-20261223T133106Z.dump.age`, age **0.07 hours**. Max observed gap 2,666 seconds (44m26s) is below the 3,600-second one-hour target for this rolling 24-hour inventory.
- This is fresh point-in-time authenticated B2 evidence after the live Render deployment. It does not prove sustained native GitHub scheduled-trigger cadence, future continuity, PITR RPO, full disaster recovery acceptance, or RTO. Historical schedule warnings remain open despite the latest slot being covered by successful watchdog-dispatched recovery.
- The check was read-only: no backup, restore, database write, object mutation, retention/Object Lock change, or credential change was performed.

### 11.43 Native GitHub schedule-trigger delivery diagnosis (2026-12-23 13:36 UTC)

- Current `hourly-database-backup.yml` on `main` is active and contains `schedule: cron: "7,37 * * * *"` plus `workflow_dispatch`; the job's `BINANCE_BACKUP_ENABLED` condition is satisfied for successful manual dispatches. The workflow is configured on the default branch.
- Read-only `gh run list` inspection of the latest 100 runs for this workflow returned **92 `workflow_dispatch`** and only **8 `schedule`** events. The latest schedule-created run was **51313216992 at 10:47:36Z**; subsequent 11:07, 11:37, 12:07, 12:37 and 13:07 UTC schedule slots did not create schedule runs. This establishes missing schedule-trigger events, not merely slow runner execution or failed backup steps.
- The latest scheduled run's actor was `shehrozali6465372-ctrl`; the same account successfully created commits and manual workflow dispatches in this period. This makes an inactive/deprovisioned actor less likely, but does not establish GitHub's internal scheduler cause.
- GitHub's official troubleshooting guidance says schedule events can be delayed or dropped under Actions load; it also documents that scheduled workflows can stop while remaining enabled and manual dispatch still works if the associated actor is suspended/deleted/deprovisioned, and that a cron-schedule commit can restart the schedule. Sources: https://docs.github.com/en/actions/how-tos/troubleshoot-workflows (sections “Scheduled workflows running at unexpected times” and “Scheduled workflow stopped running”) and https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows (`schedule`).
- **Root cause is not yet proven.** Available evidence points to GitHub schedule-trigger delivery/synchronization, not the backup script or Render monitor. Do not claim the cron cadence is fixed. A cron resynchronization change should be made as a reviewed PR, then observed across multiple scheduled slots; do not infer reliability from manual dispatch success.
- The Render watchdog remains the compensating recovery path: it detects missing due slots, dispatches a backup, waits for exact workflow completion, verifies the encrypted B2 upload, and then reports HEALTHY for the covered latest slot. This protects point-in-time freshness but does not close the sustained native-schedule cadence gate.

### 11.44 Render-to-Neon endpoint inventory cross-check (2026-12-23 13:37 UTC)

- Live Render monitor logs identify the production database host as `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech`, database `binance_publisher_production`, role `binance_backup_reader`, with `database_read_only=True`.
- Read-only Neon connector inventory listed **4 accessible projects** (`purple-union-36345549`, `withered-cherry-74978567`, `misty-wildflower-60247190`, `orange-glade-36037611`) and **16 compute endpoints** across them. Exact-host search for `ep-aged-breeze-bi2hrvmm` returned no match; none of the 16 listed endpoint hosts matches the Render log host.
- This confirms the endpoint mapping discrepancy across the currently connected Neon account inventory. It does **not** prove the Render DSN is invalid or that the application is connected to the wrong database: Render successfully queried the named production database read-only, and the host could belong to another Neon account/project not visible to this connector or to a legacy endpoint.
- Do not change Render's DSN, Neon roles, project memberships, or database settings based on this mismatch alone. Resolve by matching the Render host against the owning Neon console/account and verifying database/project ownership without exposing credentials. Production endpoint identity remains an open gate.

### 11.45 Native backup schedule cron resynchronization merged (2026-12-23 13:48 UTC)

- PR **#259** (`fix: resynchronize native backup schedule trigger`) was reviewed on exact head `5e1b8d72e340c033b9c2cd28b6c2b5a0513460b1` against current base `ae19ff3554e689191d3d3aac2bdcfdff40702f4d`; AI review found no blocking issues. Strict branch protection initially rejected merge because the branch was behind the base. The branch was updated by a normal merge of latest `main`, and all required checks were rerun on the updated exact head.
- Required checks on updated head `5e1b8d72e340c033b9c2cd28b6c2b5a0513460b1` all passed: `pull-request-safety`, `Mocked Module 9 validation (no live providers)`, `postgres-security-integration`, isolated PostgreSQL 16 and 18 acceptance (plus aggregate), `python-layer1-tests`, `mocked-safety-tests`, and `mocked-announcement-tests`. `run-agent` was intentionally skipped by repository policy. Local focused suites: **247 passed**; `git diff --check` passed.
- PR #259 squash-merged at **2026-12-23 13:48:51Z**, merge commit **`3f79e0dfe8e76c37c3d05a723a5d98a406b86af2`**. Main workflow now contains `cron: "37,7 * * * *"`, which is syntactically changed from `7,37 * * * *` but denotes the exact same minute set and preserves the 30-minute cadence, UTC schedule slots, watchdog registry, and backup job behavior.
- This is the documented GitHub resynchronization action: commit a change to the cron schedule so GitHub rebinds the scheduled workflow actor and reactivates a stopped schedule. It is a best-effort scheduler resync, not proof that missing native schedule events are fixed. Root cause remains unproven; high-load schedule drops remain a documented GitHub possibility. The workflow had reported `state=active`, and the associated actor had recent commit and manual-dispatch activity.
- Post-merge Phase 1 Safety Tests run **51348031192** was triggered by the merge commit and remained **in_progress** at the time of this note. Native schedule recovery must be judged only after observing actual `event=schedule` runs on main at subsequent due slots and verifying the encrypted backup job/upload. Do not count manual dispatches as native schedule proof.
- No Render deployment/configuration, DB role/DSN, B2 credential/object/retention/Object Lock, publishing, CMS ingestion, or media recovery changes were made. Render's watchdog continues as compensating recovery. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO** until sustained schedule cadence and all other documented gates pass.

### 11.46 PR #259 post-merge safety CI completed (2026-12-23 13:49 UTC)

- Post-merge Phase 1 Safety Tests run **51348031192** for merge commit `3f79e0dfe8e76c37c3d05a723a5d98a406b86af2` completed **SUCCESS** at **13:49:49Z**.
- The merge-triggered post-merge CI is green. This validates the repository's Phase 1 safety suite on the merge commit; it does not validate native cron delivery. The next due native scheduled backup run must still appear with `event=schedule` and its encrypted off-site backup job/upload must succeed.
- Current main remains `3f79e0dfe8e76c37c3d05a723a5d98a406b86af2`. No additional production action was taken.

### 11.47 Read-only PostgreSQL 18 restore target role/ACL acceptance audit (2026-12-23)

- Read-only Neon queries were run against the existing populated acceptance database `binance_pg18_restore_acceptance_20261222` on project `purple-union-36345549`, branch `br-restless-cell-bi5z32cb`. No writes, role changes, grant changes, migrations, truncation, or destructive actions were performed.
- The target is PostgreSQL **18.7** and currently contains **54 public base tables, 10 public sequences, 111 public indexes, and 609 public constraints**. All 54 tables, 10 sequences, and 111 indexes are owned by `binance_backup_restore`. Public index audit found **0 invalid indexes**; public constraint audit found **0 unvalidated constraints**.
- The database's `current_user` is `binance_backup_restore`; its role attributes are `SUPERUSER=false`, `CREATEDB=false`, `CREATEROLE=false`, `REPLICATION=false`, `BYPASSRLS=false`, `LOGIN=true`.
- The role inventory query returned only `binance_backup_restore` among the expected publisher roles. `binance_publisher_app`, `binance_publisher_owner`, `binance_publisher_migration_login`, and `binance_publisher_migrator` are absent from this restore target. `information_schema.role_table_grants` showed table privileges only for `binance_backup_restore` (54 tables for each standard table privilege), not the production application/migration roles.
- This confirms structural restore acceptance only; it does **not** prove application runtime role ownership/ACL or app-role connection acceptance. The observed absence is consistent with the earlier restore invocation using `pg_restore --no-owner --no-acl`, which intentionally omits source ownership and grants. Do not retrofit roles/grants into this already-populated acceptance target without explicit approval. A complete restore acceptance requires a separate newly provisioned empty target and an approved, repeatable role/grant bootstrap or restoration procedure, followed by app-role connection and privilege/invariant tests.
- The restore target is not production and must not be wiped, reset, or reused. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; full restore ACL/application acceptance and measured RTO remain open.

### 11.48 Read-only GitHub B2 credential and receipt configuration inventory (2026-12-23)

- Repository Actions secret **names only** were listed; no secret values were read, printed, copied, or changed. The visible B2-related secrets include the shared upload key pair `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY`, plus a separate restore key pair. No dedicated B2 audit/read-only verifier key name was present in the returned secret inventory.
- Repository Actions variable names and the values of three non-secret boolean flags were inspected. `BACKUP_RECEIPT_RECONCILIATION_ENABLED=false`; `BACKUP_AUTO_RECOVERY_ENABLED=true`; `BINANCE_AGENT_ENABLED=false`. The variables `BACKUP_RECEIPT_ACTIVE_KEY_ID` and `BACKUP_RECEIPT_TRUSTED_KEY_IDS` were absent from the inventory. The secret `BACKUP_RECEIPT_HMAC_KEYRING_JSON` was also absent.
- The hourly and daily backup workflows pass the optional receipt keyring/active/trusted variables into `backup_postgres_to_b2.py`. The code falls back to the legacy `BACKUP_MANIFEST_HMAC_KEY` as the receipt signing key when no separate receipt keyring is configured; this preserves receipt creation but does **not** establish an independently rotated receipt-signing keyring.
- The receipt reconciliation workflow is configured to run only when both `BINANCE_BACKUP_ENABLED=true` and `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`. The latter is currently false, so automated receipt reconciliation is disabled. The workflow's `B2_RECEIPT_VERIFY_APPLICATION_KEY_ID` and `B2_RECEIPT_VERIFY_APPLICATION_KEY` are sourced from the same `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY` upload credentials, not from a dedicated read-only verifier credential.
- Therefore B2 least-privilege audit and independent receipt verification remain open. Do not enable reconciliation, rotate receipt keys, or change B2 permissions without an approved credential plan and evidence of the target B2 key capabilities. Secret values were not accessed and no configuration was modified.
- `BINANCE_AGENT_ENABLED=false` is consistent with the current no-publishing posture. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**; publishing, CMS ingestion, and media recovery remain disabled.

### 11.49 Receipt verifier can reuse the existing read/list-only B2 restore key (2026-12-23)

This section refines Section 11.48: the secret inventory did contain an existing dedicated read/list-only **restore** key, even though there was no separate receipt-audit-named key.

- `B2_RESTORE_APPLICATION_KEY_ID` and `B2_RESTORE_APPLICATION_KEY` are present in repository Actions secrets. `BACKBLAZE_BACKUP_SETUP.md` documents this pair as a dedicated read/list-only key, distinct from the `B2_APPLICATION_KEY_ID` / `B2_APPLICATION_KEY` upload writer key, which has write/delete capability. The restore key's actual bucket restriction and exact capability set have not been independently probed.
- The receipt reconciliation workflow only lists B2 object versions and reads receipt/manifest objects (`rclone lsjson --b2-versions`, `rclone cat`); it does not upload, delete, or change retention. The workflow previously sourced its verifier environment from the writer key, which was an unnecessary privilege escalation.
- PR **#262** changes only the verifier credential mapping to the existing `B2_RESTORE_APPLICATION_KEY_ID` / `B2_RESTORE_APPLICATION_KEY`, updates the contract test to forbid writer-key use, and corrects this setup guide. It does not change either secret value or B2 key capabilities. The workflow remains fail-closed behind `BACKUP_RECEIPT_RECONCILIATION_ENABLED=true`, which is currently **false**; no reconciliation run was enabled or dispatched by this change.
- The actual read/list key capability set has **not yet been live-probed** for both `rclone lsjson --b2-versions` and `rclone cat`. Keep reconciliation disabled until that read-only probe succeeds. The separate manual bucket lifecycle/Object Lock audit may require `readBucketRetentions`; the restore key's support for that capability is unverified, so a dedicated read-only retention-audit credential remains open.
- Receipt signing still falls back to the legacy manifest HMAC key because the independent receipt keyring/active/trusted IDs are not configured. B2 independent receipt-key rotation and automated reconciliation therefore remain open production gates.
- The PostgreSQL 18 structural restore was completed on 2026-12-22; the previous setup-guide statement that no restore had ever run was stale. The populated target is protected from reuse/wipe, and full application-role/ACL acceptance remains open.

### 11.50 GitHub scheduled-event delivery audit, watchdog compensation, and production backup-reader ACL verification (2026-12-23 14:34 UTC)

**Native GitHub schedule delivery is delayed before workflow-run creation.**

- The daily backup workflow on `main` is configured for **03:30 UTC** (`30 3 * * *`). Four recent `event=schedule` runs were created and started immediately at these later times:
  - 2026-12-23: run **51312501247**, created/started **10:43:51Z** — **7h13m51s** after its 03:30 slot.
  - 2026-12-22: run **51036529755**, created/started **10:40:15Z** — **7h10m15s** late.
  - 2026-12-21: run **50786522910**, created/started **11:04:39Z** — **7h34m39s** late.
  - 2026-12-20: run **50608886448**, created/started **09:41:18Z** — **6h11m18s** late.
- All four runs identify actor `shehrozali6465372-ctrl`, and each `run_started_at` equals `created_at`. This demonstrates the delay occurs before GitHub creates the workflow run, not while an already-created runner job waits. The account is actively authoring commits and dispatching workflows. Together with the sparse hourly `schedule` events, the evidence points to GitHub Actions schedule-event delivery delay/drop, not a broken backup script or an inactive workflow actor.
- PR #259's cron-syntax resynchronization is merged, but the first post-resync hourly slot **14:07 UTC** still had no native `event=schedule` run by **14:18:24Z**. Do not call the resync successful. The next hourly slot at 14:37 UTC remains under observation; manual/watchdog dispatches do not count as native schedule proof.

**Render watchdog compensation remains operational.**

- Hourly backup run **51356690160** was created by `workflow_dispatch` at **14:30:49Z** on main `41820bc44d064bebf1fa98155372335ebab95987`; logs show `BACKUP_RECOVERY_DISPATCH=true`. The `Read-only encrypted off-site backup` job and `Create encrypted backup and upload to private B2 bucket` step both completed SUCCESS. Archive `binance_publisher_production-20261223T143145Z.dump.age` was uploaded and verified at **14:32:25Z**.
- A fresh read-only authenticated B2 RPO check, run **51357258502**, completed SUCCESS at **14:33:58Z**: `BACKUP_RPO=PASS window_hours=24 max_gap_seconds=2666 checked_backups=50`; `BACKUP_FRESHNESS=PASS` for the 14:31 archive, age **0.04 hours**. The 2,666-second maximum observed gap remains below the 3,600-second target. This is point-in-time rolling-24h evidence, not sustained future cadence or PITR proof.
- The 14:00 Render/watchdog recovery backup **51350371085** also completed SUCCESS; its encrypted B2 upload/verification step passed. No manual backup workflow dispatch was issued by the operator for either of these two hourly runs; the separate read-only freshness checks were explicitly dispatched with `read_only_check=true`.

**Production database backup-reader privilege audit (read-only Neon queries).**

- Connected to project `withered-cherry-74978567`, branch `br-dry-sun-azrjwevu`, database `binance_publisher_production` as `binance_backup_reader`.
- `binance_backup_reader` is LOGIN, not SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS, has no role memberships, has SELECT on all **38** public tables and SELECT on all **6** public sequences, no INSERT/UPDATE/DELETE/TRUNCATE/REFERENCES/TRIGGER on tables, no sequence USAGE/UPDATE, public schema USAGE, and no public schema CREATE.
- The production backup-reader DB identity therefore has least-privilege read access in the inspected Neon branch. The Render/backup expected host `ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech` still does not match any of the 16 endpoints in the connected Neon project inventory. Successful backup and Render monitor logs prove the host is reachable, but exact Neon project/account ownership remains unresolved; do not change DSNs based on this mismatch alone.

No production DB writes, migrations, B2 object/retention/Object Lock changes, credential changes, Render configuration changes, publishing, CMS ingestion, or media recovery activation were performed. Production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Open gates still include sustained schedule reliability (or approved alternate scheduler acceptance), PITR RPO, B2 read-only verifier capability probe and receipt-keyring configuration, separate retention/Object Lock audit, full PG18 application-role/ACL restore acceptance, measured RTO, and Neon endpoint ownership mapping.

### 11.51 Manual-only B2 restore-key capability probe prepared (2026-12-23)

- PR **#264** adds `.github/workflows/b2-readonly-key-probe.yml` and `scripts/probe_b2_restore_key.py`. The workflow is `workflow_dispatch` only, runs only on `main`, has `contents: read`, shares the backup concurrency group, disables persisted checkout credentials, and injects only `B2_RESTORE_APPLICATION_KEY_ID` / `B2_RESTORE_APPLICATION_KEY` plus the bucket name.
- The probe calls Backblaze B2 Native API v4 `b2_authorize_account` and validates the returned `apiInfo.storageApi.allowed` scope: exactly the expected single bucket, `listFiles` and `readFiles`, no write/delete capabilities, no `shareFiles`/`listKeys`/`listAllBucketNames`/`bypassGovernance`, and a `namePrefix` that permits `postgres/daily/`. It does not print the authorization token or either key value.
- It then uses rclone `lsjson --b2-versions` to list the backup prefix and `rclone cat` to read the latest archive receipt and `backup-rpo-manifest.json` to `/dev/null`. No B2 object is uploaded, deleted, copied, or modified. It reports only the bucket scope, capability names, listed version count, and selected object names.
- TDD contract suite: **11 probe tests PASS**; existing receipt/backup/freshness/watchdog/workflow-health/Render-monitor regression suite: **225 tests PASS**; `compileall` and `git diff --check` PASS.
- PR #264 was merged at 2026-12-23 15:03 UTC as commit `c182371f913990f5b7b7fbb915be6ff0c425c553`. Manual run `51363721677` was dispatched on `main` and failed at the probe step with only `error_type=ValueError`; the initial implementation did not expose a safe failure stage. The actual B2 restore-key scope and `rclone` list/read capability therefore remain unverified. `BACKUP_RECEIPT_RECONCILIATION_ENABLED=false` remains unchanged; the probe did not enable receipt reconciliation.
- This probe validates bucket restriction and read-only capability, but it does not inspect Object Lock/lifecycle state. If `readBucketRetentions` is absent from the returned capability list, the separate retention/Object Lock audit still requires another dedicated read-only key. Independent receipt HMAC keyring/active/trusted IDs also remain unconfigured.


### 11.52 B2 read-only probe failure diagnosis hardening (2026-12-23 15:08 UTC)

- Manual workflow run `51363721677` reached the B2 probe after checkout and rclone installation, then failed with `B2_RESTORE_KEY_READ_LIST_PROBE=FAIL error_type=ValueError`. The current output did not identify whether failure occurred during B2 authorization, scope validation, version listing, receipt/manifest discovery, or object reads. The secret values and B2 response body were not exposed.
- Root cause of the live probe failure is **not yet established**. It is incorrect to infer invalid credentials from the generic `ValueError`.
- Added fail-closed `ProbeError` codes for each diagnostic stage and only safe metadata (error class, HTTP status, rclone exit code, and object type). No exception body, stderr, authorization token, key ID, or key secret is emitted.
- TDD: three new diagnostic tests were observed failing before implementation, then the focused probe suite passed **14/14**. Existing backup/receipt/freshness/watchdog/workflow-health/Render-monitor suite passed **225/225**; compileall and `git diff --check` passed.
- The diagnostic patch is on branch `fix/b2-probe-safe-diagnostics-20261223`, based on merge commit `c182371f913990f5b7b7fbb915be6ff0c425c553`. It has not yet been committed, pushed, reviewed, merged, or dispatched. Next: verify exact diff and tests, open a focused PR, merge only after hosted required checks pass, then rerun the manual read-only probe to obtain a safe stage-specific result.
- No B2 credentials, key capabilities, object contents, object versions, retention settings, database state, or production settings were changed. Receipt reconciliation remains disabled.


### 11.53 B2 capability failure classification refinement (2026-12-23 15:12 UTC)

- After PR #265 merged, the second manual probe run `51365258662` failed with the now-specific code **`elevated_capabilities_present`**. This establishes that the existing restore key's authorized capability set includes at least one capability the probe intentionally rejects; it is not an authentication failure, missing object, or rclone read/list failure.
- The exact capability names were not included in the first safe diagnostic. A minimal follow-up adds only the names of capabilities already classified as unsafe (write/delete or explicitly forbidden) to the diagnostic. These names are permission metadata, not credentials; key IDs, key secrets, tokens, API response bodies and stderr remain suppressed.
- TDD: the new unsafe-capability metadata test failed before implementation, then the focused probe suite passed **16/16**; the existing backup/receipt/watchdog/monitor suite passed **225/225**; compileall and diff check passed.
- This refinement is on the existing `fix/b2-probe-safe-diagnostics-20261223` branch after syncing it to main commit `6b0406e531ca58668c029c9063fb884423c0b66a`. It has not yet been committed or pushed. Next: PR review/merge, then rerun the read-only probe to identify the exact excessive permission(s). Do not use the current key for receipt verification until its least-privilege scope is corrected.
- No B2 key or object was modified; reconciliation remains disabled.


### 11.54 PostgreSQL 18 role-aware restore acceptance implementation (2026-12-23)

- Created isolated Neon branch `pg18-role-restore-acceptance-2026-12-23` (`br-bold-paper-biceqicp`) and empty database `binance_pg18_role_restore_acceptance_20261223`. Existing populated restore databases and production databases were not modified.
- Provisioned the target's publisher roles on the isolated branch only: `binance_publisher_owner` (NOLOGIN/CREATEROLE), `binance_publisher_migrator` (NOLOGIN/NOINHERIT), `binance_publisher_app` (LOGIN/NOINHERIT), `binance_publisher_migration_login` (LOGIN/NOINHERIT), and `binance_backup_reader` (LOGIN/NOINHERIT). The owner has Neon's `cloud_admin`-granted ADMIN-only bootstrap membership on migrator; the migration login has only SET-only membership on migrator; app is not a member of migrator.
- Live Neon preflight SQL was executed in the empty target under `SET ROLE binance_publisher_migration_login` and returned the expected 24 fields: exact database/login identity, empty database, no elevated login flags, no unexpected role memberships, login NOINHERIT, migrator NOLOGIN/NOINHERIT, exact grantor/option membership rows, app schema USAGE without CREATE, migrator schema CREATE, owner `binance_publisher_owner`, and no residual non-relation objects. Result: **PASS**. Temporary owner-to-login SET membership used only to exercise the preflight was revoked; live membership query confirms only the intended cloud_admin ADMIN-only owner membership and owner-granted SET-only migration-login membership remain.
- Added role-aware restore mode to `scripts/restore_postgres_from_b2.py`: pinned migration-login target, `pg_restore --role=binance_publisher_migrator`, then apply the existing `fresh_migration_runtime_grants.sql`, then run the read-only `audit_onchain_postgres_roles.py` and fail closed unless its report is PASS. The legacy `binance_backup_restore` path remains unchanged.
- Added `scripts/provision_fresh_restore_acceptance_roles.sql.template` for a fresh empty target. It is explicitly guarded to run only as `binance_publisher_owner`, keeps all login passwords out of source, checks the Neon `cloud_admin` ADMIN-only membership, and enforces that the app role is not a migrator member.
- Added `.github/workflows/manual-pg18-role-restore-acceptance.yml`, restricted to owner-triggered manual dispatch on the default branch and the protected `backup-restore` environment. It runs the strict B2 read-only key probe before any B2 download/restore and targets only the isolated PG18 acceptance database using a separate environment secret `BACKUP_RESTORE_POSTGRES_DSN_PG18_ACCEPTANCE`. This secret has not been provisioned yet.
- Tightened B2 verifier scope validation: the key must have exactly `listFiles` and `readFiles`, and exact `namePrefix=postgres/daily/`; broader prefixes and any additional capability now fail closed. TDD test first failed on all three cases, then probe suite passed **17/17**. The prior live key still has `shareFiles`, so it remains rejected and must not be used for reconciliation.
- Tests after these changes: restore suite + B2 probe suite **47 passed**; backup receipts/PostgreSQL-to-B2/freshness/watchdog/workflow-health/Render-monitor regression suite **225 passed**; compileall and `git diff --check` passed. YAML parses successfully with PyYAML. Live SQL preflight passed on the isolated Neon database.
- Work is currently on local branch `fix/postgres-restore-role-acceptance-20261223`, based on the latest main branch. The changes have not yet been committed, pushed, reviewed, or opened as a PR at this checkpoint.
- Remaining blockers: (1) provision the separate B2 verifier application key with exactly `listFiles`,`readFiles`, bucket `binance-w2e-db-backups-2026`, exact prefix `postgres/daily/`; (2) provision the separate PG18 acceptance DSN secret for the isolated Neon database; (3) run hosted workflow against a selected encrypted backup and verify 54 tables, 10 sequences, 111 indexes, 609 constraints plus complete app role/ACL audit; (4) complete application login/CMS importer/worker acceptance; (5) configure separate receipt keyring and dedicated verifier credential, then prove receipt reconciliation in disabled/staging mode before any enablement. `BACKUP_RECEIPT_RECONCILIATION_ENABLED=false` remains unchanged.
- No B2 keys or key secrets were printed, logged, or modified. No populated restore database was changed. No production database, deployment, publishing, CMS ingestion, or receipt reconciliation setting was changed.


### 11.55 Follow-up secret separation and PR #267 merge (2026-12-23)

- PR #267 was merged after all required hosted checks passed, including PostgreSQL 16 and PostgreSQL 18 integration acceptance, mocked Module 9 validation, Python layer 1 tests, mocked announcement/safety tests, and PostgreSQL security integration. Repository-policy `run-agent` remained skipped.
- Merge commit: `dab6df4dd4b3c7782be4c539f5a7b9f3cdbdaf3e`.
- Follow-up discovered that the new PG18 acceptance workflow still referenced the existing `B2_RESTORE_APPLICATION_KEY_ID` and `B2_RESTORE_APPLICATION_KEY` secrets. Those hold the previously probed key with `shareFiles`, so they must not be reused for the new strict verifier.
- Follow-up branch `fix/separate-b2-verifier-secrets-20261223` changes the PG18 workflow, existing manual disposable restore workflow, manual B2 probe workflow, and receipt reconciliation workflow to source `B2_READONLY_VERIFIER_KEY_ID` and `B2_READONLY_VERIFIER_KEY` environment secrets while preserving the script's existing environment variable interface. Existing restore-key secrets are not overwritten.
- These two new environment secrets are not configured yet. Do not dispatch the probe or restore workflow until the replacement B2 key has exactly `listFiles` and `readFiles`, is scoped to bucket `binance-w2e-db-backups-2026`, and has exact prefix `postgres/daily/`.

- Focused post-fix verification on the final secret-mapping branch: `tests.test_backup_receipts.BackupReceiptWorkflowContractTests.test_reconciliation_workflow_uses_dedicated_read_list_only_restore_key`, all `tests.test_b2_readonly_key_probe`, and all `tests.test_restore_postgres_from_b2` passed **49/49**; `compileall` and `git diff --check` passed. The hosted checks for the pre-empty-commit code revision also passed the formerly failing `python-layer1-tests` and `mocked-safety-tests`; final branch-head CI is being re-triggered by this context update.

---
## 2026-12-25 — GitHub API rate-limit guard, production deployment, and natural Cron verification

### Incident and root-cause separation
- Do not conflate the earlier GitHub API 403 with a confirmed rate-limit event. The earlier authenticated-history/backup-job verification 403 was traced to the relevant GitHub GET requests not carrying the configured authentication; PR #284 fixed those requests to use the configured GITHUB_TOKEN.
- PR #285 addressed a separate reliability gap: the scheduler had no explicit per-invocation GitHub API request budget and no durable cross-invocation cooldown protection for primary/secondary rate limiting. This was preventative hardening. No production 429 or actual quota-exhaustion event has been intentionally induced or observed.
- PR #285 root cause: absent request-budget enforcement, immediate stop-on-zero-quota behavior, and persistent cooldown coordination meant repeated scheduled invocations could continue making GitHub API calls without a shared cooldown guard when GitHub reported primary/secondary rate limiting.

### PR #285 implementation and exact policy
- PR: https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/285
- Title: Add GitHub API request budget and quota guard.
- Merged 2026-12-25 09:46:08 UTC (14:46:08 PKT) as merge commit 3ca0a27d6ed06b9166af86b115816b1d0828f92e. PR state verified closed/merged.
- Reviewed source branch head: 03a8df05ba170a54b4c8b0762ebe8cca6103aa2a.
- Production main source file: cloudflare/backup-scheduler/src/index.js, blob SHA 775f1e703ea5dc371d7898c51395c8b4bc607136.
- Exact rate-limit controls:
  1. Hard cap: 20 GitHub API requests per scheduler invocation. Stop issuing additional GitHub API requests when this budget is reached.
  2. Immediate quota stop: if X-RateLimit-Remaining is 0, issue no subsequent GitHub API request during that invocation.
  3. Primary reset cooldown: use X-RateLimit-Reset (Unix epoch seconds), convert to milliseconds, and add a 3-second safety buffer.
  4. Retry-After cooldown: accept numeric seconds or an HTTP-date, then add a 3-second safety buffer.
  5. Fallback cooldown: if a rate-limit response has no usable future deadline, persist a conservative 60-second cooldown.
  6. Shared persistence: persist cooldown in the existing Durable Object namespace/class under separate identity github-api-rate-limit; separate from active backup-slot/dispatch-lock state.
  7. Fail closed: if durable cooldown state cannot be read, is malformed, or invalid, scheduler execution fails closed rather than continuing GitHub API calls.
  8. No cooldown shortening: updates only extend the stored deadline. Expiry read and conditional deletion are atomic in a Durable Object storage transaction, preventing an old expiry read from deleting a concurrently extended cooldown.
- 20 is the scheduler's own request-count cap, not a GitHub quota limit.

### Verification before production deployment
- Scheduler test suite: 64 passed, 0 failed, 0 skipped.
- git diff --check: PASS.
- Latest PR-head GitHub Actions: 10 applicable checks successful; run-agent skipped by workflow conditions (not a failed check).
- Live staging probe succeeded and exercised Durable Object contention plus rate-limit cooldown persistence, active cooldown, and expiry. Staging Worker version: 16dd7db7-4598-4645-8dce-69cb3751dcba.
- Staging GitHub token identity and repository access were verified without exposing the token. Staging remained isolated and has no production Cron.
- No deliberate production quota exhaustion or fake GitHub 429 was performed.

### Production deployment — verified
- Production Worker: binance-backup-fallback-scheduler.
- Deployed version 16: b168e971-a509-4ae1-9731-dac66e706e61.
- Deployment ID: 9248322f-66e0-442a-9265-69a077f8d1c4; deployment list verified 100% traffic on version 16.
- Exact scheduler source from merged main was deployed. Existing Durable Object namespace/class, environment configuration, plain-text binding names, secret binding names, and observability configuration were preserved.
- Existing Cron remains */15 * * * * (every 15 minutes).
- Secret values were not read, copied, printed, or exposed. Never reveal GitHub tokens, probe keys, or B2 Master Application Key material.
- No manual backup workflow dispatch was issued as part of deployment or verification.

### First natural production Cron after version 16 deployment — PASS
Cloudflare production observability query for 2026-12-25 10:00:00–10:02:00 UTC returned:
- Scheduled event timestamp: 2026-12-25 10:00:31.652 UTC (15:00:31.652 PKT).
- Cron trigger */15 * * * *; event type scheduled; origin scheduled.
- Executing version b168e971-a509-4ae1-9731-dac66e706e61 (deployed version 16).
- Worker outcome ok; wall time 488 ms; CPU time 2 ms.
- Same invocation/version recorded successful Durable Object calls:
  - GET /rate-limit at 10:00:31.446 UTC, outcome ok.
  - GET /active at 10:00:31.567 UTC, outcome ok.
- This proves the natural Cron event ran on version 16 and both Durable Object read paths returned successfully. It does not prove a GitHub API request occurred: no GitHub API call or backup workflow dispatch was present in this invocation's correlated logs. The next eligible backup-window path still requires separate runtime evidence.

### Current status and remaining gates (2026-12-25)
- Rate-limit guard implementation: merged, deployed to production version 16, and its first natural Cron plus both DO read paths verified.
- Live GitHub rate-limit response handling: not directly observed in production; no quota exhaustion/429 was induced. Unit tests and staging persistence/expiry probe are the available evidence.
- GitHub API/backup-window path: still needs a naturally eligible invocation with evidence of authenticated GitHub API calls and the expected safe dispatch/skip result. Do not manually dispatch a backup workflow to manufacture this evidence.
- Backup RPO/schedule reliability: sustained native hourly schedule reliability and ongoing RPO compliance remain separate gates. A point-in-time successful RPO check does not prove future uninterrupted cadence or remove the scheduler reliability gate.
- Disaster recovery: end-to-end encrypted B2 archive AGE decryption, isolated PostgreSQL restore, application-role/ACL recovery, application acceptance, and measured RTO <= 4 hours remain unproven.
- B2 retention/Object Lock: latest recorded read-only bucket audit (2026-12-23) observed Object Lock disabled and no default retention; daily-prefix lifecycle hides after 14 days and deletes one day after hiding. These are observed settings, not a PASS for immutable retention. Dedicated read-only audit evidence/credential and an owner-approved retention design remain separate work.
- Production publishing, CMS ingestion, and media recovery remain disabled. Overall project status remains PARTIAL / NOT PRODUCTION-READY / NO-GO until every production gate is evidenced and the user explicitly approves activation.
- Continue from this checkpoint without redesigning architecture, duplicating completed work, weakening fail-closed checks, or exposing secrets.


### 2026-12-25 17:30 UTC — workflow_dispatch attribution follow-up

- Re-fetched GitHub Actions run `51822194066` (run number 345) and run `51818514216` (run number 344). Both are now terminal `completed/success`, on `main` at head SHA `4bd163024609549adb64f06e955a92348fcd6234`.
- Both runs have event `workflow_dispatch`, actor and triggering_actor `shehrozali6465372-ctrl`. Their job `Read-only encrypted off-site backup` completed successfully. Sanitized job-log inspection confirms encrypted backup upload and verification for timestamped archives `binance_publisher_production-20261225T170107Z.dump.age` and `binance_publisher_production-20261225T173045Z.dump.age` respectively. No credential values were read or recorded.
- Run 345 was created at `2026-12-25T17:30:25Z`, six seconds before the observed natural Cloudflare Cron event at approximately `17:30:31Z`. Run 344 was created at `17:00:39Z`.
- Both run creation times are before the 25 December expected-backup grace deadline `21:30Z`. The production fallback source returns `not_due` before that deadline. Therefore neither run is attributable to the Cloudflare fallback scheduler based on the available timing and source evidence.
- GitHub run metadata establishes the event type and actor account but does not identify whether the dispatch originated from a human, another automation, or another system. Workflow job logs do not provide that caller attribution. Exact origin remains UNKNOWN; do not infer human initiation from the actor field.
- The workflow definition supports both `schedule` and `workflow_dispatch`; these two runs are not native schedule evidence and must not count toward scheduled RPO reliability.
- Next: continue observing natural production Cron events and correlate the first invocation at/after `2026-12-26T21:30:00Z` (`02:30 PKT`) with scheduler decision, Durable Object state, GitHub API request and any resulting workflow run. Do not manually dispatch a backup to manufacture evidence.

- Cadence clarification from the current `main` workflow definition: `.github/workflows/hourly-database-backup.yml` declares `schedule.cron: "37,7 * * * *"`, i.e. native schedule triggers at minute 07 and 37 of each UTC hour (30-minute cadence). The workflow display/run name says “Hourly”, but the actual cron expression is every 30 minutes. Keep this distinction in RPO reporting; only runs with event `schedule` count as native schedule evidence.


### 2026-12-25 17:50 UTC — backup wiring cross-check and dispatch attribution resolution

- **Run 51822194066 (hourly workflow run 345) attribution is now established as Render watchdog recovery, not Cloudflare.** Render Cron `binance-media-upload-recovery` started at `17:30:07.498Z`; GitHub created run 51822194066 at `17:30:25Z`; Render's same cycle logged at `17:32:15Z` `BACKUP_HOURLY_RECOVERY=RECOVERED slot=2026-12-25T17:07:00Z` with reason `dispatched encrypted backup job completed and was verified`. This is direct cross-system evidence that Render dispatched and verified the run. The Cloudflare Cron occurred later at approximately `17:30:31Z` and was not its source.
- **Run 51818514216 (hourly workflow run 344) is also attributable to the Render recovery cycle with high confidence.** Render's `17:00:21Z` cycle began before the GitHub run was created at `17:00:39Z`; Render logged `BACKUP_HOURLY_RECOVERY=RECOVERED slot=2026-12-25T16:37:00Z` at `17:01:54Z` and explicitly checked run 51818514216 as successful at `17:10:35Z`. Its origin should be recorded as Render recovery, not native schedule or Cloudflare.
- **Cloudflare target binding verified as intentional and correct.** Live production Worker settings show non-secret `GITHUB_BACKUP_WORKFLOW_ID=441503108`, `GITHUB_OWNER=shehrozali6465372-ctrl`, `GITHUB_REPO=Binance-bot`, and `GITHUB_DEFAULT_BRANCH=main`. GitHub identifies workflow ID `441503108` as active `daily-database-backup.yml`; ID `457310778` is the separate active 30-minute `hourly-database-backup.yml`. The Cloudflare source's expected slot is daily 03:30 UTC and its dispatch payload explicitly supplies `recovery_run=true` plus the exact `recovery_slot_utc`, satisfying the daily workflow's guarded recovery inputs. Do not change the Cloudflare target to the hourly workflow ID.
- Production Worker architecture/settings rechecked read-only: version 16 remains 100% traffic, Cron `*/15 * * * *`, Durable Object namespace/class binding preserved, and secret binding names `GITHUB_TOKEN` / `PRODUCTION_PROBE_KEY` present. Secret values were not read. No deployment or configuration mutation was made. The 25 December 17:50 UTC observation is still before the daily fallback deadline `21:30 UTC`, so the first naturally eligible Cloudflare invocation remains pending.
- **B2 read-only verifier wiring is now proven complete.** Owner-only provisioning run `51482896389` succeeded and uploaded the one-time encrypted artifact (one-day retention; artifact is now expired). The first probe `51484182355` failed only at `version_listing_failed` because the runner's distro rclone was `1.60.1`. PR #272 pinned and signature-verified official rclone `1.76.1`. Subsequent read-only probe runs `51486302784` and `51498485140` both completed SUCCESS. Logs verify exact bucket `binance-w2e-db-backups-2026`, prefix `postgres/daily/`, capabilities `listFiles,readFiles,shareFiles`, and successful listing/reading of archive, receipt, and RPO manifest (530 and 542 versions in the two snapshots). No B2 object was mutated and no credential values were exposed.
- **Remaining restore gate:** no successful hosted run of `manual-pg18-role-restore-acceptance.yml` is present in the checked workflow history. The separate PG18 acceptance DSN and protected Environment prerequisites must be verified before running the restore. Do not claim PostgreSQL restore/application acceptance from the B2 read-only probe.
- Backup job logs show separate receipt-keyring variables were empty in the inspected 17:00/17:30 hourly runs. The backup script's current compatibility path derives the active `legacy-manifest-v1` receipt signing key from the already configured manifest HMAC key when no separate keyring is supplied; this is not evidence of a missing archive receipt. Separate key rotation/reconciliation remains gated, and receipt reconciliation must stay disabled until its own approval/evidence is complete.
