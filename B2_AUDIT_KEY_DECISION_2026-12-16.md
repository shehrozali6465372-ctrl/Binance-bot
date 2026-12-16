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
