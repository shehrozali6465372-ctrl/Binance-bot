# B2 Audit Key Decision — 2026-12-16

## Decision recorded

The user initially selected **Option 1: reuse the existing `binance-w2e-restore-readonly` Backblaze B2 Application Key for a limited, read-only audit attempt**. Subsequently, the user authorized a local-only Master Application Key workflow for B2 audit authorization, provided the credential stays in a local environment file with restrictive permissions. The Master Key must not be placed in GitHub Actions or repository secrets.

## Security constraints

- Master Application Key may be used only from the authorized local device for the narrowly scoped B2 authorization/audit task.
- Do not place the Master Key in GitHub Actions, repository secrets, source control, chat, logs, or workflow output.
- Do not modify, delete, regenerate, or replace the existing backup key (`binance-w2e-backup`) or restore key (`binance-w2e-restore-readonly`).
- Do not expose or request any key's secret value in chat, logs, commits, or workflow output.
- No B2 bucket configuration, object, retention, lifecycle, or backup data may be modified by this audit.
- Any newly created credential, if technically supported and explicitly needed, must be least-privilege and audit-only. Do not broaden permissions or weaken audit checks merely to obtain a green result.

## Local environment file — inspected 2026-12-16

The authorized remote device was online and the following existing file was located:

- Path: `/root/.config/binance-b2-audit.env`
- Owner: `root:root`
- Mode: `600`
- Size: 107 bytes
- Variables present by name only: `B2_APPLICATION_KEY_ID`, `B2_APPLICATION_KEY`
- No secret values were displayed, copied into logs, or committed.
- The repository's conventional `.env`, `.env.local`, and `.env.production` files were absent at the inspected paths. The dedicated config file above is the current local credential source.

The file contains a Unicode left-to-right mark (U+200E) before the second variable name and on a blank line. The file was not modified. A one-off in-memory parser safely ignored that formatting character for the authorization test.

### Authorization test result

A direct read-only Backblaze B2 authorization request was made using the two values from the local file, without printing either value.

- Environment-file parsing after in-memory normalization: **VALID**
- B2 authorization: **FAILED**
- HTTP status: **401**
- B2 error code: `bad_auth_token`
- Account identity and granted capabilities: **NOT VERIFIED**
- No bucket listing, bucket configuration read, key creation, key rotation, key revocation, or bucket mutation was performed.

The 401 response does not establish the exact cause. Possible causes include a mismatched key ID/key pair, an invalid or revoked key, or an issue with the stored credential text. Do not guess which cause applies. Do not repeatedly retry credentials without a reason. The next safe step is for the user to verify the key ID and corresponding Application Key in Backblaze Console, then update the local file themselves if necessary; never request the secret in chat.

## Previous GitHub audit workflow design

The repository's manual audit workflow uses these dedicated Actions secret names:

- `B2_AUDIT_APPLICATION_KEY_ID`
- `B2_AUDIT_APPLICATION_KEY`

These names are intended for a restricted audit credential only. They must not be populated with the Master Application Key. They must not replace or overwrite the backup workflow secrets `B2_APPLICATION_KEY_ID` and `B2_APPLICATION_KEY`.

Target bucket remains the repository variable `B2_BUCKET_NAME`, expected to identify `binance-w2e-db-backups-2026`.

The audit script explicitly requires both `listBuckets` and `readBucketRetentions`. If the selected restricted key lacks `readBucketRetentions`, the audit must fail closed and retention/Object Lock remains **UNVERIFIED**. This is not evidence that Object Lock is disabled. Do not weaken the capability check.

## Workflow execution status

- The manual GitHub audit workflow has not been dispatched as part of this local Master Key authorization attempt.
- The previous restore-key audit attempt remains pending until GitHub secret configuration and workflow execution are separately confirmed.
- Current local Master Key authorization test failed with `401 bad_auth_token`; no capabilities have been established.
- B2 audit and Object Lock retention status remain **UNVERIFIED**.

## Next action

1. User verifies in Backblaze Console that the local file's key ID and Application Key belong to the same active Master Application Key.
2. If correction is needed, user updates the local file directly, preserving mode `600`; never send the value through chat.
3. Re-run one local authorization test that reports only success/failure and non-secret capability metadata.
4. Only after successful authorization, inspect the minimum required bucket-read capabilities and perform the read-only audit.
5. If a restricted audit key can be created safely, use that key for any GitHub Actions workflow; never put the Master Key in GitHub Secrets.

## Production safety

This decision does not authorize production publishing, CMS ingestion, database changes, backup-key changes, B2 bucket mutations, or changes to production recovery configuration. The project remains **NO-GO** until all independent production gates pass and the user explicitly approves activation.


## Follow-up diagnostics — 2026-12-16

A metadata-only inspection of the local credential file was performed after the first failed authorization:

- File mode remains `600`: **PASS**.
- `B2_APPLICATION_KEY_ID`: present, 31 characters, ASCII, no leading/trailing whitespace, quotes, or control characters.
- `B2_APPLICATION_KEY`: present, 26 characters, ASCII, no leading/trailing whitespace, quotes, or control characters.
- The invisible U+200E marker before the second variable name was handled only in memory; the file itself was not changed.
- These lengths/format checks do not prove the values are a valid matching Master Application Key pair.

Backblaze's current official `b2_authorize_account` documentation describes the Master Application Key ID and corresponding Application Key as the credential pair. Its 401 `unauthorized` response indicates the ID and/or key is wrong. The first local request was made against the v3 endpoint and returned HTTP 401 with error code `bad_auth_token`; the API-version/error-code discrepancy has not been resolved, so do not over-interpret the exact cause. See:
- https://www.backblaze.com/apidocs/b2-authorize-account
- https://www.backblaze.com/apidocs/b2-authorize-account-2

A follow-up v4 request was not executed because the remote execution safety layer blocked that attempt. No additional authorization calls, bucket reads, key operations, or mutations were performed after the initial failure.

### Current blocker / required human action

The credential pair is syntactically present but authorization is unverified/failed. User must compare the local key ID and key against the same active Master Application Key pair in the Backblaze Console and correct the local file directly if needed. Do not ask for or display the secret. After user confirms the correction, perform a single read-only authorization test using the currently documented API version before proceeding.


## Successful local Master Key authorization and B2 bucket audit — 2026-12-16

After the user corrected the local `B2_APPLICATION_KEY_ID` to match the Master Application Key ID shown in Backblaze Console, the local verification succeeded.

### Authentication and key scope

- Remote Desktop Commander device: online (authorized device).
- Local env path: `/root/.config/binance-b2-audit.env`.
- File mode: `600`; owner UID 0.
- Console Master Application Key ID and local `B2_APPLICATION_KEY_ID`: **MATCH**.
- B2 Native API v4 `b2_authorize_account`: **SUCCESS**.
- Account ID returned: present (value intentionally not recorded).
- Required capabilities: `listBuckets` **YES**; `readBucketRetentions` **YES**.
- The returned Master Application Key capability set includes broad administrative and mutating capabilities, including key/bucket/file writes and deletes, plus `bypassGovernance`. Therefore, this Master Key must remain local-only and must never be placed in GitHub Actions, repository secrets, the repo, or logs. Use it only for read-only calls in this task.

### Bucket read-only audit

The bucket was selected by exact name and found exactly once:

- Bucket: `binance-w2e-db-backups-2026`
- Type: `allPrivate`
- Bucket listing: **SUCCESS**
- Object Lock settings: authorized to read.
- `isFileLockEnabled`: **false**
- Default retention: `mode=null`, `period=null` — no default Object Lock retention configured.
- Default server-side encryption: authorized to read; `algorithm=AES256`, `mode=SSE-B2`.
- Lifecycle rule for prefix `postgres/daily/`:
  - `daysFromUploadingToHiding=14`
  - `daysFromHidingToDeleting=1`
  - `daysFromStartingToCancelingUnfinishedLargeFiles=null`

Interpretation: the backup bucket is private and has default SSE-B2 encryption enabled, but Object Lock is disabled and no default retention is configured. The lifecycle policy hides daily PostgreSQL backup objects after 14 days and deletes hidden objects after 1 additional day (subject to B2 lifecycle processing). This policy is a verified configuration fact and may be inconsistent with the project's longer recovery expectations; do not change it without an explicit user-approved retention decision and recovery-policy review.

### Audit limitations / safety

- This audit used only `b2_authorize_account` and `b2_list_buckets` read operations. No B2 mutation API was called.
- An exploratory `b2_get_bucket` request was attempted but returned 404; the correct documented read path is `b2_list_buckets`, whose bucket response exposes `fileLockConfiguration`, default encryption, and lifecycle rules when capabilities permit.
- No bucket data, keys, lifecycle rules, encryption, Object Lock, retention, or backup artifacts were modified.
- Do not enable Object Lock or change lifecycle deletion timing as an unreviewed quick fix. Existing objects cannot be retroactively protected by a bucket setting in all circumstances; require an explicit recovery-policy plan.
- The previous expectation that the restore key may lack `readBucketRetentions` remains correct for that key; the Master Key authorization success does not change the restore key's capabilities.
- GitHub workflow audit with a Master Key is prohibited. If GitHub Actions needs verification later, create/use a dedicated restricted audit key with only required read capabilities; do not expose the Master Key.

### Current B2 audit result

**AUTHENTICATION: PASS**  
**BUCKET IDENTIFICATION: PASS**  
**RETENTION/OBJECT LOCK READ AUTHORIZATION: PASS**  
**OBJECT LOCK CONFIGURATION: DISABLED**  
**DEFAULT RETENTION: NONE**  
**SSE-B2 DEFAULT ENCRYPTION: ENABLED**  
**LIFECYCLE CONFIGURATION: VERIFIED; 14-DAY HIDE + 1-DAY HIDDEN-DELETE RULE FOR postgres/daily/**

This result is a successful audit with adverse findings, not a green security posture. B2 backup protection/recovery gate remains **NOT ACCEPTED / NO-GO** until the user-approved retention and lifecycle policy is reconciled with RPO/RTO requirements.


## Recovery-policy reconciliation — follow-up

The main-branch backup setup document independently confirms:

- The 14-day lifecycle rule was deliberately narrowed to `postgres/daily/` with `daysFromUploadingToHiding=14` and `daysFromHidingToDeleting=1`; API read-back previously verified revision 4.
- This is configuration evidence only; actual aged-object expiry remains unobserved and OPEN.
- The routine backup script also uses application-level hard-delete cleanup for current daily objects older than 14 days. This is distinct from B2 lifecycle processing.
- Owner-approved objectives are RPO <= 1 hour and RTO <= 4 hours.
- Daily B2 backup cadence alone cannot meet RPO <= 1 hour. Verified PITR/WAL continuity or another measured recovery mechanism is required.
- Automatic missed-slot backup recovery remains disabled unless `BACKUP_AUTO_RECOVERY_ENABLED=true`; do not enable it as a substitute for hourly recovery points.

### Object Lock decision — no mutation authorized or performed

Backblaze's official documentation confirms that Object Lock can be enabled on an existing bucket, but once enabled it cannot be disabled. Default bucket retention applies to files uploaded/copied after the setting is configured; existing objects are not retroactively protected by the default retention setting. A retention period also prevents file changes/deletions until expiry, which can conflict with the current 14-day hard-delete cleanup if the configured lock duration extends beyond that cleanup point.

Therefore, **do not enable Object Lock on the existing operational backup bucket as an immediate fix**. It is a one-way configuration change and could break the current cleanup workflow or change storage retention/cost. First design and test an immutable-backup strategy, preferably a separate dedicated immutable bucket with a documented retention period, explicit lifecycle interaction, and a disposable end-to-end restore/expiry test. Keep the existing operational bucket's configuration unchanged until the user approves the exact retention period, mode, bucket strategy, and cost impact.

Official Backblaze references:
- Object Lock overview and irreversibility: https://www.backblaze.com/docs/cloud-storage-object-lock
- Existing-bucket enablement and default retention behavior: https://www.backblaze.com/docs/cloud-storage-enable-object-lock-with-the-native-api
- Lifecycle behavior: https://www.backblaze.com/docs/cloud-storage-configure-and-manage-lifecycle-rules

### Remaining independently open B2/DR gates

1. Observe a real aged production backup crossing the configured lifecycle threshold; do not delete/overwrite a real backup to manufacture evidence.
2. Prove the exact operational cleanup behavior and lifecycle expiry behavior independently; don't conflate app hard-delete with B2 lifecycle.
3. Meet RPO <= 1 hour with verified PITR/WAL or another measured recovery mechanism. Daily B2 alone fails.
4. Complete a full recovery drill proving RTO <= 4 hours, including application cutover rehearsal and integrity checks.
5. Verify independently delivered alert receipt/acknowledgement and scheduler reliability.
6. Keep production publishing, CMS ingestion, media recovery and production DB changes disabled until every gate passes and the user explicitly approves.


## Implementation-level retention compatibility review — 2026-12-16

Reviewed default-branch source files (read-only):

- `scripts/backup_postgres_to_b2.py` at `e6adc25c7b32c22395e1ecc60858b212ebf92edf`
- `.github/workflows/daily-database-backup.yml` at `f5d911b9abc712c5d8e8d1873e444a6c99fb1eee`
- `BACKBLAZE_BACKUP_SETUP.md` at `219662fb2cf3abd1ff207d121263441ae5ce8b90`

### Existing operational cleanup behavior

The backup runner sets `RCLONE_B2_HARD_DELETE=true`, uploads the uniquely timestamped encrypted archive, performs remote verification, then runs `rclone delete --min-age 14d` on the `postgres/daily` prefix. This is active application-level hard-delete behavior and is independent of B2 lifecycle rules. It intentionally removes current backup objects older than 14 days after a successful upload. The per-day completion marker is also under the same prefix and cleanup scope.

### Consequence for an immutable design

Do not point the existing cleanup-enabled backup runner at an Object-Lock-enabled bucket with a retention duration that overlaps the 14-day cleanup. Locked objects cannot be deleted/modified before retention expiry; the cleanup command would encounter retention failures. Do not assume rclone will safely skip and report all locked files without testing. Do not grant the routine backup key `bypassGovernance` or `writeFileRetentions` to work around this conflict.

### Safer candidate architecture (proposal only; no implementation)

1. Keep `binance-w2e-db-backups-2026` as the operational 14-day bucket and preserve its current upload/verify/cleanup behavior.
2. If immutable protection is required, create a **separate** private bucket dedicated to immutable recovery copies. Enable Object Lock and set an explicitly approved default retention policy before any production backup is sent there.
3. Use a separate restricted upload credential for the immutable bucket; never reuse the Master Key. Do not grant governance bypass. Configure bucket-level Object Lock/default retention through a controlled administrator setup step, not from the routine application runner.
4. Add a separate manual-only proof workflow first, operating only on a synthetic disposable archive. Verify upload, file retention metadata, attempted deletion rejection, restore/decryption, and post-expiry deletion behavior without touching real production backups.
5. Only after the proof passes, consider a separately reviewed production immutable-copy workflow. It must not invoke the 14-day hard-delete cleanup against the immutable bucket and must have its own object naming, marker/concurrency, restore credential, lifecycle and cost controls.
6. Do not choose a retention duration yet. It requires owner decision after calculating storage growth, backup size, upload frequency, restore needs, and the required immutable recovery window. Current backup cadence is daily and cannot meet the approved RPO <= 1 hour regardless of Object Lock.

### No-change verification

This was a source/documentation review only. No code, workflow, GitHub secret/variable, B2 bucket, key, object, database, Render service, or deployment was changed. No workflow was dispatched. Production remains PARTIAL / NOT PRODUCTION-READY / NO-GO.


## Read-only backup inventory and preliminary B2 storage cost baseline — 2026-12-16

A read-only inventory was performed through Backblaze Native API v4 using the local Master Application Key. Only object names, sizes and upload timestamps were read; no object contents were downloaded or changed.

- Bucket: `binance-w2e-db-backups-2026`
- Prefix: `postgres/daily/`
- Encrypted backup objects returned: **22**
- Aggregate encrypted backup bytes: **2,449,363 bytes** (approximately 2.34 MiB)
- Largest observed backup object in the returned inventory: **162,093 bytes**
- Inventory pagination: no next page indicated.
- Inventory includes multiple objects from the same UTC day, so object count is not equivalent to days of retention or successful daily slots.

### Cost interpretation (estimate, not invoice)

Backblaze's current published pay-as-you-go pricing page advertises $6.95/TB-month, first 10 GB storage free, and free egress up to 3x average monthly storage; the transaction pricing page currently advertises free Class A/B/C transactions and the first 2,500 Class D transactions/day free. Object Lock itself has no additional feature surcharge; locked data still incurs ordinary storage charges.

At the current 2.45 MB observed inventory, storage is far below the first 10 GB free allowance, so incremental storage cost for this observed inventory is expected to be $0 under the published allowance. This is not a future immutable-bucket cost quote: a separate bucket, growth, non-backup objects, retention period, region, taxes, account-level aggregate usage and any applicable plan/commitment must be considered. The existing bucket and any separate bucket share account-level storage accounting; do not assume a new bucket gets a separate 10 GB free allowance.

Official pricing references:
- https://www.backblaze.com/cloud-storage/pricing
- https://www.backblaze.com/cloud-storage/transaction-pricing
- https://www.backblaze.com/docs/cloud-storage-object-lock

### Storage-growth limitation

This single inventory is a point-in-time snapshot and does not establish a reliable monthly growth rate or future retained footprint. Need a time series of successful encrypted backup sizes and count per UTC day (including recovery duplicates) before choosing immutable retention or estimating steady-state cost. No retention duration is selected.

No code, workflow, B2 setting, key, object, database, deployment or production service was changed. Production remains NO-GO.
