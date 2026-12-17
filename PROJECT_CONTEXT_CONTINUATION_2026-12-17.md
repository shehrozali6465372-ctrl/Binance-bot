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
