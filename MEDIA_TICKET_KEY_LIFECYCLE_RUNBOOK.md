# Media-ticket encryption key lifecycle and recovery runbook

Status: **Operational draft — NOT approved for production activation**

Scope: AES-256-GCM envelopes stored in `publication_media_upload_intents.encrypted_ticket`, with the key identifier persisted in `ticket_key_id` and repeated in the envelope as `encrypted_ticket->>'key_id'`.

## 1. Secret custody and execution boundary

The approved secret-storage provider is the Render service Environment configuration. The publication database target is not hard-coded in the worker: `POSTGRES_ALLOWED_DATABASE` must be explicitly set to the independently approved database name after schema/role acceptance. The CMS-only `binance_bot_production` database is not a valid publication target; the separate `binance_publisher_production` database is the publication-schema candidate, but its media migrations and least-privilege role are not yet accepted. Render documents that service environment variables and secret files are encrypted at rest, and that service configuration is injected at runtime. This is secret storage/configuration, not an application-callable KMS/HSM and not a managed key-rotation service.

**Important execution mismatch found during the 2026-11-29 audit:** the current unactivated `.github/workflows/media-upload-recovery.yml` runs in GitHub Actions and reads `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY` and `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID` from GitHub Secrets/Variables. It cannot automatically read Render service environment variables. Do not copy the same production key into GitHub Secrets as an undocumented workaround. The approved Render custody choice requires the recovery process to run as a Render service/cron job (or a separately approved secret-broker design). The third Render account currently has `binance-cms-announcement-worker`, a Node web service on `feature/binance-cms-announcement-worker`; it is not the Python recovery runtime and must not be repurposed. No Python Render Cron Job for this project was present in the read-only service inventory.

Render Cron Jobs support per-service environment variables and scheduled command execution. User approval to create/deploy this dedicated Cron Job was recorded on 2026-11-29. Render bills by active runtime seconds with a minimum $1/month per Cron Job service. The selected smallest `starter` Cron plan is 0.5 CPU / 512 MB; actual monthly billing is usage-based subject to the $1 minimum. See https://render.com/docs/cronjobs and https://render.com/docs/compute-plans.

## 2. Environment contract

Preferred keyring configuration:

- `BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS`: JSON object mapping key IDs to standard Base64-encoded, exactly 32-byte AES keys.
- `BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID`: key ID used for all newly encrypted tickets.
- `MEDIA_RECOVERY_ENABLED`: must be `true` before the recovery script will proceed.
- `POSTGRES_DSN`, `POSTGRES_ALLOWED_HOST`, `POSTGRES_ALLOWED_DATABASE`, and `SQUARE_API_KEY`: required by the recovery script. The target guard requires the DSN database name and connected `current_database()` to match the explicit non-secret `POSTGRES_ALLOWED_DATABASE`, as well as the exact host allowlist, `sslmode=verify-full`, and `channel_binding=require`.

The code retains legacy single-key compatibility (`BINANCE_MEDIA_TICKET_ENCRYPTION_KEY` and optional `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID`) only when the keyring JSON variable is absent. Do not configure both formats during a cutover; keyring JSON takes precedence.

Generate each production key using an approved cryptographically secure process outside chat, source control, build logs, and issue trackers. Never paste key material into this runbook. Do not log environment values. Do not auto-generate a fallback key at application startup.

## 3. Rotation procedure

1. Assign a named operational owner and a separate recovery/backup custodian before rotation. Record the approved key IDs, effective date, approver, and recovery location in the organization's access-controlled secret inventory; never record key bytes here.
2. Generate a new random 32-byte key in the approved secure environment. Give it a new immutable ID (for example, a date/version label that satisfies `[A-Za-z0-9._-]{1,64}`).
3. In the Render Environment configuration for the actual Python publisher/recovery runtime, add the new key to `BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS` while retaining every existing key still needed to decrypt stored envelopes. Do not update `BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID` yet.
4. Deploy/restart the target runtime through an approved change. Run the non-production keyring compatibility tests with synthetic keys and synthetic tickets. Confirm old envelopes decrypt and new envelopes encrypt/decrypt under the intended active ID. Confirm no key material appears in logs.
5. Change `BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID` to the new ID and deploy/restart through an approved change. Verify newly created envelopes carry that ID. Existing records remain decryptable because old keys remain configured.
6. Keep all previous keys in the decryption keyring. Do not retire a key based on age, state, or assumptions about ticket expiry. Completed records can still retain an encrypted envelope; the retirement audit must include **every row with `encrypted_ticket IS NOT NULL`**, not just `UPLOAD_IN_FLIGHT` rows.
7. Before retirement, run the read-only audit SQL in section 4 against the explicitly verified target database. The candidate old key must have zero encrypted-ticket rows in every state, zero envelope/column key-ID mismatches, and zero malformed envelopes. If results are nonzero, unknown, incomplete, or the query cannot be run against the verified target, retain the key and stop.
8. Obtain approval from the key owner and recovery custodian, then remove only that retired key from Render's configured keyring in a separately reviewed change. Keep the secure backup according to the organization's retention policy. Do not delete the backup merely because the runtime no longer needs the key.

## 4. Read-only database audit before key retirement

Run only after the operator has independently verified the database identity and read-only role. These statements are not run by this runbook and have **not** been executed against production. They intentionally count all non-null encrypted tickets, including `COMPLETED` rows.

```sql
BEGIN TRANSACTION READ ONLY;

-- Every persisted envelope still requiring decryption, grouped by key and state.
SELECT ticket_key_id AS key_id, state, COUNT(*) AS encrypted_ticket_rows
FROM publication_media_upload_intents
WHERE encrypted_ticket IS NOT NULL
GROUP BY ticket_key_id, state
ORDER BY ticket_key_id, state;

-- Must be zero: database key ID must match the authenticated envelope key ID.
SELECT COUNT(*) AS envelope_key_id_mismatches
FROM publication_media_upload_intents
WHERE encrypted_ticket IS NOT NULL
  AND encrypted_ticket->>'key_id' IS DISTINCT FROM ticket_key_id;

-- Must be zero: envelope shape/version/algorithm must match the supported format.
SELECT COUNT(*) AS malformed_ticket_rows
FROM publication_media_upload_intents
WHERE encrypted_ticket IS NOT NULL
  AND (jsonb_typeof(encrypted_ticket) <> 'object'
       OR encrypted_ticket->>'algorithm' IS DISTINCT FROM 'AES-256-GCM'
       OR encrypted_ticket->>'version' IS DISTINCT FROM '1');

ROLLBACK;
```

Retirement gate for candidate key `<candidate-id>`: its grouped count must be absent/zero across **all** states; mismatch and malformed counts must both be zero; the operator must save the query output, database identity evidence, timestamp, and approvals in the access-controlled operational record. A zero count alone does not prove a backup exists or that recovery has been tested.

## 5. Recovery behavior and operational controls

- The recovery script is bounded (`--limit 5` in the Render Cron Job) and polls status only; it does not repeat presign or storage PUT operations.
- Unknown/missing key IDs, corrupt envelopes, authentication failures, and provider polling errors fail closed for that row and surface a job failure for operator review.
- Never delete an encrypted ticket or mark an upload successful to make a key-retirement query pass. Follow the durable recovery/receipt workflow and preserve fencing semantics.
- A key loss can make outstanding tickets permanently unrecoverable. Restore/backup custody and a tested recovery owner are production gates.
- A scheduled job needs a monitored alert destination and an accountable on-call owner. A failed job without notification is not an operationally complete recovery design.

## 6. Current verification and no-go gates

Historical verification in the original dirty worktree: keyring-focused tests 38 passed and full suite 1,494 passed / 78 skipped. Fresh isolated deployment-branch verification on 2026-11-29: focused media recovery/keyring/receipt/target-guard/runtime suite 37 passed; full repository suite 1,377 passed / 72 skipped; `compileall`, `git diff --check`, and static migration safety scan passed. All 72 skipped tests are guarded PostgreSQL tests; no `TEST_POSTGRES_DSN`, `POSTGRES_DSN`, Binance API key, or media encryption key was present in the test process environment. These are local results, not hosted Render acceptance or production database evidence.

Read-only Render inventory of the third account found only the Node-based `binance-cms-announcement-worker` for this repository, on `feature/binance-cms-announcement-worker`; no dedicated Python recovery Cron Job was present. The GitHub Actions recovery workflow consumes GitHub Secrets, not Render environment values, and is excluded from the isolated deployment branch. No Render environment variables were read or changed; no secret values were retrieved; no service was created; no deployment or production database query was performed.

Production remains **NO-GO** despite the disabled Cron Job deployment. Remaining gates: actual key generation and backup owner; keyring configuration in Render and safe secret deployment; recovery alert routing and owner; approved publication database target and least-privilege role; production migration verification; read-only key-retirement audit; producer upload path deployment; hosted recovery dry verification; and an independently approved live provider acceptance test.


## 7. Render Cron Job deployment boundary

- The dedicated Python Render Cron Job has been created from the isolated pushed branch and both observed builds/deploys succeeded; see Section 8. Use the existing 15-minute cadence from the inactive recovery workflow (`*/15 * * * *`) and bounded `--limit 5` unless a separately approved change updates the schedule.
- Initial service configuration must set only `MEDIA_RECOVERY_ENABLED=false`; do not add `POSTGRES_DSN`, `POSTGRES_ALLOWED_HOST`, `POSTGRES_ALLOWED_DATABASE`, `SQUARE_API_KEY`, or encryption-key values during disabled deployment. The script exits before target validation, database, keyring, or provider access.
- `MEDIA_RECOVERY_ENABLED=true` requires a separate explicit activation approval, verified production publication schema/migrations, independently selected database name/host, least-privilege DB role, provisioned Render secrets, named key owner and recovery custodian, and tested alert routing.
- The existing CMS Node web service is not modified or reused. The GitHub Actions workflow is intentionally excluded because it consumes GitHub Secrets rather than Render Environment custody.


## 8. Current Render deployment record — 2026-11-29

- Dedicated Cron Job created in the approved third Render account/workspace: `binance-media-upload-recovery`, service ID `crn-dc67756c6qcc73bao9gg`; dashboard: https://dashboard.render.com/cron/crn-dc67756c6qcc73bao9gg.
- Source branch: `deploy/media-ticket-recovery-2026-11-29`; deployed commit: `244dd17e9e1269ea2dce3e764e01c82bf1c6ed54` (context-only follow-up commit on top of implementation commit `cb9439b385020398decffb534c86ae4307f4f99f`). Runtime: Python 3.14.10, Singapore region, smallest `starter` Cron compute (0.5 CPU / 512 MB), schedule `*/15 * * * *` UTC, start command `python scripts/recover_media_upload_tickets.py --limit 5`, build command `pip install -r requirements-onchain-postgres.txt`, auto-deploy off.
- The service was created with only `MEDIA_RECOVERY_ENABLED=false`. No PostgreSQL DSN, allowed host/database, Binance Square API key, or media-ticket encryption key was configured or retrieved. The script returns before database/keyring/provider setup unless the enable flag is exactly true.
- Two identical deployments of the same commit were observed: the service-creation flow started the first deploy, and a manual trigger was also accepted before the first deploy status was visible. Both builds and deploys completed successfully (`dep-dc6775ec6qcc73baob4g`, `dep-dc6776ko3iic73dojbug`). No source or configuration difference exists between them. Auto-deploy remains off.
- Render event history showed both deploys/builds succeeded and no `cron_job_run_started` or `cron_job_run_ended` event at verification time. No manual Cron run was triggered. The first scheduled tick is expected on the next 15-minute UTC boundary; the enable flag remains false.
- This is hosted build/deployment acceptance only. It is not a hosted recovery execution, production DB acceptance, live Binance polling, media upload, or Square publication. Production remains **NO-GO**.


### 2026-11-30 — First scheduled disabled recovery tick verified
- Render recorded scheduled Cron run `crn-dc67756c6qcc73bao9gg-29932980`: started `2026-11-29T19:00:21Z` and ended `successful` at `2026-11-29T19:00:48.105137Z` (2026-11-30 00:00:48 PKT). This was the scheduled `*/15 * * * *` tick; no manual run was triggered.
- Hosted application log confirms command `python scripts/recover_media_upload_tickets.py --limit 5` started at `19:00:26.145Z`, then emitted `media recovery disabled: MEDIA_RECOVERY_ENABLED is not true` at `19:00:27.872Z`. Render subsequently reported the Cron run successful.
- This verifies the hosted Python 3.14.10 worker starts, imports/executes the recovery entry point, observes the disabled flag, and exits successfully without entering recovery. It is a disabled-path smoke check only—not DB connectivity, migrations, keyring, provider polling, upload, or Square publication acceptance.
- `MEDIA_RECOVERY_ENABLED` remains false; no DB/API/encryption secrets were added. Production remains **NO-GO**; all existing human approval gates remain in force.


### 2026-11-30 — Producer/recovery deployment boundary re-verified
- Read-only inspection of the original dirty worktree confirms the producer-side staged upload integration is present locally: `main.py` wires `upload_authorized_image()` with the PostgreSQL media intent/receipt callbacks, encrypted ticket persistence, presigned storage PUT acknowledgement, and ticket polling; `image_engine.py` contains the staged producer flow.
- The related original-worktree files remain modified and uncommitted: `main.py`, `image_engine.py`, `layer1/publication_runtime.py`, `layer1/publication_postgres.py`, and `layer1/content_generation.py`. These changes were not copied into, committed to, or pushed with the isolated recovery branch. The isolated branch's deployed commit therefore does not include the current local producer implementation.
- Consequence: the deployed Cron Job can safely execute the disabled guard, but it cannot yet reconcile producer-created tickets from this local-only publisher code. Producer integration deployment is a separate review/approval step. Preserve the original dirty worktree exactly; no reset, stash, stage, commit, or push was performed there.
- No live publisher run, media upload, Binance API request, database connection, migration, Square publication, or secret provisioning occurred. Production remains **NO-GO**.


### 2026-11-30 — Local producer/recovery regression validation
- Ran the original dirty worktree's focused unittest regression set across `test_cloudflare_image_generation`, `test_publisher_safety`, `test_publication_runtime`, `test_publication_postgres`, `test_media_ticket_polling`, `test_media_upload_receipts`, and `test_media_recovery_target_guard`.
- Result: **238 tests passed, 29 skipped, 0 failures/errors**. The test process explicitly had `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, and media-ticket encryption key variables unset; no database/provider operation was authorized or performed. The skipped tests were left skipped; no PostgreSQL integration acceptance is claimed.
- The first attempt on the host's bare Python failed only because Pillow and psycopg were not installed there. A disposable validation virtual environment at `/tmp/w2e-validation-venv` was then created from the project's existing `requirements-onchain-postgres.txt`; no project dependencies or source files were changed by this setup.
- Original worktree remains unchanged by validation: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, 54 tracked modified files, 28 untracked files, 0 staged. No source file was staged, committed, reset, stashed, or pushed.


### 2026-11-30 — Approved isolated producer-side media-ticket integration extraction
- User explicitly approved extracting only the producer-side media-ticket integration from the original dirty worktree into a separate isolated review branch. Approval does not authorize deployment, production activation, production DB access/migrations, secret provisioning, Binance live calls, Square publication, PR creation, or merge.
- New isolated worktree: `/tmp/binance-media-producer-deploy`; branch: `deploy/media-ticket-producer-2026-11-30`; base: recovery branch commit `719b33bacd5f23fbdafce3f88f1b99a7b09a5a92` (the recovery branch itself is six commits ahead of `work/module9-continuation-local`). Original worktree remains `/tmp/binance-w2e-continuation` and was not staged, committed, reset, stashed, or pushed.
- Extracted producer scope: `image_engine.py` (validated presign request, allowlisted storage PUT, typed ticket polling, durable staged upload sequence and receipt reuse); `main.py` (production caller wiring plus exact persisted image-receipt verification before publishing); `layer1/publication_postgres.py` (PostgreSQL-fenced media intent claim, including safe pre-PUT `TICKET_ISSUED` lease reclamation); `layer1/publication_runtime.py` (PostgresDraftStore adapter contract and forwarding methods); new `layer1/authorization_snapshot.py` (standalone snapshot-integrity verifier, separated from provider-acceptance implementation to avoid pulling unrelated provider-acceptance work into this branch).
- `PostgresDraftStore` had a real integration gap: publisher wiring called `save_media_upload_ticket` and `mark_media_upload_put_acknowledged`, but the adapter did not expose them. Added a failing adapter contract test first (RED: `AttributeError` for `save_media_upload_ticket`), then added required-method validation and both forwarding methods (GREEN).
- Added explicit fail-closed behavior for image publishing when the durable PostgreSQL media receipt store is unavailable. A test was strengthened to require the explicit PostgreSQL guard; it failed before the guard (RED) and passed after implementation (GREEN). SQLite media-ticket production persistence was intentionally not extracted; image publication without the PostgreSQL receipt store is refused.
- Added focused media producer tests for encrypted ticket persistence before PUT, durable PUT acknowledgement before polling, receipt reuse, upload fencing, PostgreSQL claim/lease behavior, adapter forwarding, exact persisted receipt enforcement, and authorization-snapshot integrity. Provider-acceptance receipt/recovery implementation and unrelated dirty hunks were excluded. No migrations were changed; the isolated recovery branch already contains the required media migrations 0006–0010.
- Verification on the isolated producer branch: `python -m unittest discover -s tests` — **1,398 passed, 72 skipped, 0 failures/errors**. The 72 skips are guarded PostgreSQL integration tests; this does not establish live PostgreSQL acceptance. `compileall`, `git diff --check`, and static migration destructive-DDL scan passed (no DROP/TRUNCATE/DELETE matches). Test environment explicitly unset PostgreSQL DSNs, Square API key, and media-ticket encryption secrets.
- No PostgreSQL connection, migration, secret access/provisioning, Binance API call, media upload, or Square publication occurred. No Render deployment/redeploy, manual Cron run, PR, or merge occurred. The deployed recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`.
- Original dirty worktree rechecked unchanged after extraction and tests: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, 54 tracked modified files, 28 untracked files, 0 staged. Preserve it exactly.
- Producer branch is a review-only candidate pending commit/push verification; project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Production DB target, migrations/role, key custody, alert owner, and live publication approvals remain outstanding.


### 2026-11-30 — Producer review branch commit/push verified
- Implementation and its test/context updates were committed in the isolated producer worktree as `7599cc79a96f6d3ebfd3241fa2b801e729542a0c` (`Add isolated media-ticket producer integration`).
- Branch `deploy/media-ticket-producer-2026-11-30` was pushed to origin. GitHub independently resolved the remote commit SHA to the same value; comparison against `deploy/media-ticket-recovery-2026-11-29` reports exactly 1 commit ahead and 0 behind.
- The producer branch is review-only. No PR was created, no merge occurred, and Render was not redeployed. The existing recovery Cron remains disabled (`MEDIA_RECOVERY_ENABLED=false`).
- Isolated producer worktree is clean after push. Original dirty worktree remains at HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, with 54 tracked modified and 28 untracked files; it remains untouched.

### 2026-11-30 — Producer branch review fixes: runtime callback wiring and receipt fencing
- Detailed review of `deploy/media-ticket-producer-2026-11-30` found the production `main.py` call created an `ImageUploader` and ticket cipher but did not pass the staged presign/PUT/poll callbacks or durable PostgreSQL receipt/intent callbacks into `upload_authorized_image()`. The helper therefore failed closed before any media upload. Added `_upload_persisted_authorized_image()` and wired the complete callback set from the actual `publisher.postgres_store`.
- Review caught a second interface mismatch while validating the first fix: `publisher.postgres_store` is the raw `PostgresPublicationStore`, not `PostgresDraftStore`; the raw store exposes `load_latest_visual_validation()`, while `visual_validation_is_current_pass()` exists only on the adapter. The production helper now reads the raw store's latest validation and returns true only for `status == PASS` and `validation_version == visual-quality-v3`. Regression coverage uses the raw-store contract and verifies missing PostgreSQL storage fails before uploader/key setup.
- Review also found `save_media_upload_receipt()` could insert a receipt even when no durable upload-intent row existed. It now rejects missing intent rows and requires the persisted intent's owner/fencing token to match before finalizing an `UPLOAD_IN_FLIGHT` intent or accepting an idempotent `COMPLETED` receipt. The transaction rolls back on a missing intent. It deliberately does not require `put_acknowledged_at` for recovery finalization: a storage PUT may have succeeded while its acknowledgement write was lost, and the persisted provider ticket is the recovery evidence.
- TDD coverage: production callback wiring, fail-closed missing-store behavior, and receipt-without-intent rejection. Focused regression tests: **3 passed**. Final isolated-branch full suite after the raw-store contract correction: `python -m unittest discover -s tests` — **1,401 passed, 72 skipped, 0 failures/errors**. The 72 skips are guarded PostgreSQL integration tests; no live PostgreSQL acceptance is claimed. `compileall` and `git diff --check` passed.
- The full test process explicitly unset `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY`, and `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID`. No database connection, migration, secret access/provisioning, Binance API request, media upload, or Square publication occurred.
- This is still an isolated review branch only. No PR, merge, Render deploy/redeploy, Cron activation, or production database action is authorized. Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Preserve the original dirty worktree `/tmp/binance-w2e-continuation` unchanged.

### 2026-11-30 — Final producer review verification and handoff
- Producer callback/receipt guard fix commit: `e891a5e67bc9ba45dfc9eec9ead559200d3b84b2` (`Fix producer media upload callback wiring`). The follow-up contract-test commit `4216d04d88579c9da5abf4ff70cf14e06e068b52` (`Test producer wiring against raw PostgreSQL store`) strengthened the production wiring test to instantiate the actual raw `PostgresPublicationStore` class rather than an adapter-shaped fake.
- After that final test change, local validation again passed: **1,401 tests passed, 72 skipped, 0 failures/errors**; `compileall` and `git diff --check` passed. The test process explicitly unset PostgreSQL DSNs, Square API key, and media-ticket encryption key variables. No live PostgreSQL integration acceptance is claimed because the 72 guarded DB tests were skipped.
- Remote producer branch was independently verified at `4216d04d88579c9da5abf4ff70cf14e06e068b52` immediately after the test commit push. GitHub compare against `deploy/media-ticket-recovery-2026-11-29` reported **4 commits ahead, 0 behind**. GitHub pull-request lookup for this branch returned no PR; GitHub commit check-runs and Actions workflow-runs both returned zero, so no hosted CI result exists. Remote `main` remains `895b42403aa676f2b509aba8d0e31321a14a1e4f`.
- The producer worktree was clean after the test commit push. This branch remains review-only; no PR was created, no merge or Render deployment/redeploy occurred, and the recovery Cron remains disabled (`MEDIA_RECOVERY_ENABLED=false`).
- Original worktree `/tmp/binance-w2e-continuation` remains at HEAD `536dd352c98333a152de8f2c15ebff3c112bc947` with **54 tracked modified files, 28 untracked files, and 0 staged files**. It was not reset, stashed, staged, committed, or pushed.
- Outstanding human gates remain unchanged: select/approve the exact publication DB target; approve migrations and least-privilege DB role; assign key owner and independent recovery custodian; provision/rotate secrets; set alert destination/operator; approve any production enablement, live Binance media upload, Square publication, PR, merge, or Render redeploy. Until these are explicitly approved and validated, project status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 2026-11-30 — PostgreSQL media failure propagation and quota safety
- Continued producer-branch review found that `upload_authorized_image()` sanitized PostgreSQL `OperationalError`/`InterfaceError` from visual-validation lookup, receipt lookup, intent claim, ticket persistence and intent-start callbacks into generic `ValueError`. That hid durable-store outages from the scheduler. The main upload exception handler also released quota without first classifying PostgreSQL transport/session failures.
- TDD RED reproduced all five wrapped-callback failures and both missing quota-handler tests. GREEN now preserves psycopg transport/session exception types from those media callbacks, and `main.py` routes upload failures through `_handle_media_upload_failure()`: PostgreSQL connection loss propagates to the scheduler before quota release, leaving the reservation RESERVED for supervised reconciliation; ordinary provider/policy failures continue to release quota. The direct PUT-ack and receipt-store callbacks already propagate their database errors and are covered by the same main handler.
- Focused regression: **3 tests passed** (the media callback test exercises five distinct persistence failure points; two quota tests verify PostgreSQL preserve-vs-SQLite release behavior). Final full suite after this change: **1,404 passed, 72 skipped, 0 failures/errors**. `compileall` and `git diff --check` passed.
- The full test process explicitly unset `POSTGRES_DSN`, `TEST_POSTGRES_DSN`, `SQUARE_API_KEY`, `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY`, and `BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID`. No database connection, migration, secret access/provisioning, Binance API request, media upload, or Square publication occurred. The 72 guarded PostgreSQL integration tests remain skipped; no live DB acceptance is claimed.
- This is still an isolated review branch only. No PR, merge, Render deploy/redeploy, Cron activation, or production DB action is authorized. Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Preserve the original dirty worktree `/tmp/binance-w2e-continuation` unchanged.

### 2026-11-30 — Approved producer integration merge and safe integration target
- User replied **“Approved all”** to the pending approval list. Opened producer review PR `#17` (`deploy/media-ticket-producer-2026-11-30` → `deploy/media-ticket-recovery-2026-11-29`) and verified it was mergeable. PR #17 was successfully merged using the expected head SHA `dff6d112f5ce4cef28227d9ede98aa7e9749cf50`; merge commit is `03c2de9536c435fa31067c22966394947ed765d3`. The producer changes are now part of the isolated recovery branch. No merge to `main` and no deployment occurred.
- The recovery branch now has a clean 13-commit delta over `work/module9-continuation-local` (base SHA `536dd352c98333a152de8f2c15ebff3c112bc947`), with the media recovery foundation plus producer integration. GitHub compare reports 13 ahead / 0 behind.
- Direct PR from the recovery branch to `main` is **not safe**: GitHub compare reports the recovery branch and `main` are diverged, with 378 commits ahead and 46 behind from merge base `1daf19b132a5bef4ed6bd0b0f485483b92249258`. Do not create a recovery-to-main PR or attempt to merge/rebase/cherry-pick this history without a deliberate baseline/integration plan.
- `work/module9-continuation-local` remains remotely at base SHA `536dd352c98333a152de8f2c15ebff3c112bc947`. The local original worktree `/tmp/binance-w2e-continuation` still has 54 tracked modified files, 28 untracked files and 0 staged files. A PR from recovery to the work branch is the narrow review target; do not merge it into the work branch while the local original worktree is dirty, because that would move the remote base out from under the uncommitted local work.
- Operational gates remain unchanged: production DB target/migrations/role, key ownership and recovery custodian, secret provisioning/rotation, alert operator, live Binance/Square activity, Render redeploy and Cron activation remain unperformed. Cron remains `MEDIA_RECOVERY_ENABLED=false`; production status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.

### 2026-11-30 — Work-branch integration PR opened
- Created PR `#18` (`deploy/media-ticket-recovery-2026-11-29` → `work/module9-continuation-local`): https://github.com/shehrozali6465372-ctrl/Binance-bot/pull/18. It proposes the 14-commit recovery + producer delta against the exact original remote work-branch base `536dd352c98333a152de8f2c15ebff3c112bc947`. GitHub PR metadata currently reports open and mergeable; no review submissions and no associated Actions workflow runs are present.
- PR #18 has intentionally **not** been merged. The original local worktree still contains 54 tracked modifications and 28 untracked files; merging the remote work branch underneath that dirty local checkout would create avoidable divergence/conflict risk. Keep the local worktree unchanged and review/reconcile its outstanding work before merging the remote PR.
- PR #17 is closed/merged into the isolated recovery branch only. The recovery branch is still not being proposed directly to `main`: compare against `main` remains 378 ahead / 46 behind from a different merge base. No main PR, main merge, production migration, secrets, live Binance/Square action, Render redeploy or Cron activation occurred.
- Recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; production status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 2026-11-30 — Recovery + original dirty-worktree integration review
- Created isolated review worktree `/tmp/binance-integration-review` on branch `integration/review-original-dirty-2026-11-30`, based on `work/module9-continuation-local` at `536dd352c98333a152de8f2c15ebff3c112bc947`. Captured the original dirty snapshot as sandbox-only commit `13013b8`; this includes exactly the original 54 tracked modifications and 28 untracked files (82 paths total). The original worktree was not staged, committed, reset, stashed, or edited.
- Merged `origin/deploy/media-ticket-recovery-2026-11-29` at `0c4cd98ba33ba77982b472b189f748099db951e0` into the isolated sandbox. Resolved source/test/documentation conflicts by preserving the local on-chain, publication-acceptance, projection-recovery and context work while retaining the reviewed recovery/producer changes. Removed the stale GitHub Actions media-recovery workflow from this integration candidate because it consumed GitHub Secrets while the approved recovery runtime uses Render-owned secret custody; the dedicated Render Cron remains disabled.
- Integration fixes retained: `PostgresDraftStore` now forwards encrypted ticket persistence and PUT-ack methods; production upload wiring uses the raw `publisher.postgres_store`; psycopg transport/session failures propagate to scheduler supervision without releasing reserved quota; media publication requires PostgreSQL receipts (SQLite-only receipts cannot authorize an image POST); receipt completion requires an existing upload-intent row and exact owner/fencing-token binding; recovery target validation requires an explicit `POSTGRES_ALLOWED_DATABASE` plus exact host/TLS checks.
- A first focused test run exposed a verifier-mocking contract mismatch after introducing `layer1.authorization_snapshot`; regression tests were updated to patch the canonical verifier. A separate publisher test was corrected to assert that a SQLite-only receipt cannot authorize production image publication. These were actual integration defects, not skipped tests.
- Focused suites passed, including image/producer, target guard, receipt lifecycle, runtime adapter, publication PostgreSQL, publisher safety, recovery runtime contract, authorization snapshot and scheduler safety tests. Full repository suite: **1,503 passed, 78 skipped, 0 failures/errors**. `compileall` and `git diff --check` passed. All 78 skipped tests are guarded PostgreSQL integration tests; no live PostgreSQL acceptance is claimed. Test process explicitly unset PostgreSQL DSNs, Square API key and media-ticket encryption-key variables.
- No DB connection/migration/role change, secret retrieval/provisioning, Binance API request, storage PUT, Square publication, Render deploy/redeploy, or Cron activation occurred. Render recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`. No GitHub push, PR merge, or main-branch action has yet occurred from this sandbox.
- Original worktree rechecked unchanged: HEAD `536dd352c98333a152de8f2c15ebff3c112bc947`, **54 tracked modifications, 28 untracked files, 0 staged**. Recovery worktree/branch is preserved separately. PR #18 remains open and unmerged; it has no submitted reviews or GitHub Actions checks. This sandbox is the candidate for a replacement integration PR after final diff review.
- Project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**. Outstanding production gates remain exact publication DB approval, media migrations and least-privilege role acceptance, key owner and independent recovery custodian, secret provisioning/backup, alert destination/operator, and separate live provider/publication authorization.


### 2026-11-30 — Work-branch integration merge completed and verified
- Reconciled integration PR **#19** (`integration/review-original-dirty-2026-11-30` → `work/module9-continuation-local`) was merged successfully by GitHub. Merge commit: `8216db1cfc796bed76dffb9f460785850c0b552e`; PR head: `0f022687a00156576eafa131370764395032788d`; base before merge: `536dd352c98333a152de8f2c15ebff3c112bc947`.
- Earlier PR **#18** was also marked merged/closed after PR #19; its head `0c4cd98ba33ba77982b472b189f748099db951e0` is an ancestor of the merged work-branch commit. Its merge commit SHA is PR #19's head `0f022687...`, so it adds no duplicate code beyond the reconciled merge already contained in PR #19.
- GitHub API and direct Git remote verification both report `work/module9-continuation-local` at `8216db1cfc796bed76dffb9f460785850c0b552e`. PR #19 was `mergeable_state=clean`; no GitHub check-runs or workflow runs existed, and the branch had no protection/rulesets. Local full-suite validation remains the available test evidence: **1,503 passed, 78 skipped, 0 failures/errors**. The 78 skipped are guarded PostgreSQL integration tests.
- The isolated integration worktree `/tmp/binance-integration-review` was fast-forwarded to the canonical remote work-branch merge commit and is clean. The original worktree `/tmp/binance-w2e-continuation` remains deliberately untouched at old base SHA `536dd352c98333a152de8f2c15ebff3c112bc947` with 54 tracked modifications, 28 untracked files and 0 staged; do not pull/rebase it until its dirty snapshot is deliberately reconciled against the merged branch.
- Remote `main` was not a target and remains unchanged. No DB connection/migration/role change, secret provisioning, Binance API call, storage PUT, Square publication, Render deploy/redeploy or Cron activation occurred. Render recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`; project remains **PARTIAL / NOT PRODUCTION-READY / NO-GO**.


### 2026-11-30 — Current integration/deployment boundary
- Canonical code integration is merged into `work/module9-continuation-local` at `420b7c0488f3fa828cedc30b75a6d07181f3204f`; use clean worktree `/tmp/binance-integration-review` for continuation. Do not continue from stale original dirty worktree `/tmp/binance-w2e-continuation` (54 modified + 28 untracked, base `536dd352...`).
- Render Cron `binance-media-upload-recovery` remains on older branch `deploy/media-ticket-recovery-2026-11-29`, with auto-deploy disabled and `MEDIA_RECOVERY_ENABLED=false`. Latest retrieved logs show only the disabled guard. It has not deployed the reconciled work-branch integration. Do not change branch/redeploy or enable it without separate approval.
- Typed provider outcomes and terminal `FAILED` persistence are present in the integrated code (migration 0010). No production migration or live DB/provider operation has occurred. Full local suite: 1,503 passed, 78 guarded PostgreSQL tests skipped; no live PostgreSQL acceptance claim.
- Release status remains **PARTIAL / NOT PRODUCTION-READY / NO-GO** pending DB target/schema/role acceptance, key custody, alert owner, deployment approval and live provider/publication acceptance.

### 2026-11-30 — Integrated work-branch deployment checkpoint
- The existing Render Cron `binance-media-upload-recovery` is configured to branch `work/module9-continuation-local` and now has live deploy `dep-dc6cm4t6e07s73dhup30` at commit `c8760021508dd3881158bc72a2f0d43aa04b9a59` (deploy finished `2026-11-30T01:02:31.850975Z`). Build logs confirm exact branch/commit checkout and successful build/dependency installation.
- Auto-deploy remains off; schedule remains `*/15 * * * *`; build/start commands, plan and region are unchanged. No environment variables were modified. The last scheduled run before redeploy confirmed `MEDIA_RECOVERY_ENABLED` is not true. Verify a post-deploy scheduled disabled-path run before treating the new deployed runtime smoke check as complete.
- This is deployment alignment only. Do not infer database, keyring, provider polling, storage upload, publication, or production acceptance. No manual run or activation was performed. Keep `MEDIA_RECOVERY_ENABLED=false` until the independent DB, key custody, alert ownership and explicit activation gates are satisfied.

### 2026-11-30 operational checkpoint
- CI workflow branch filters were aligned to the integration work branch in commit `921fdecdd2f167f00ac9bda98b8f47d5272666ae`; this does not change media-ticket cryptography, secret custody or runtime configuration.
- Render recovery Cron remains `MEDIA_RECOVERY_ENABLED=false`. The post-deploy scheduled disabled-path run was not visible in the checked event/log interval and remains unverified. Do not enable recovery based on this checkpoint.
- Key owner, independent recovery custodian, secure backup/restore, Render secret provisioning, rotation and retirement proof remain open.
