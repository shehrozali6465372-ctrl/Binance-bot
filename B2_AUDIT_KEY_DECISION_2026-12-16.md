# B2 Audit Key Decision — 2026-12-16

## Decision recorded

The user selected **Option 1: reuse the existing `binance-w2e-restore-readonly` Backblaze B2 Application Key for a limited, read-only audit attempt**. Do not create a new key at this stage.

## Security constraints

- Do not use the Backblaze Master Application Key in GitHub Actions, repository secrets, or the audit workflow.
- Do not modify, delete, regenerate, or replace the existing backup key (`binance-w2e-backup`) or restore key (`binance-w2e-restore-readonly`).
- Do not expose or request either key's secret value in chat, logs, commits, or workflow output.
- No B2 bucket configuration, object, retention, lifecycle, or backup data may be modified by this audit.

## GitHub secret mapping

If not already present, the user will add these repository Actions secrets directly in GitHub:

- `B2_AUDIT_APPLICATION_KEY_ID`: Key ID of the existing `binance-w2e-restore-readonly` key.
- `B2_AUDIT_APPLICATION_KEY`: Application Key secret belonging to that same key.

These are dedicated audit-workflow secret names. They must not replace or overwrite the backup workflow secrets `B2_APPLICATION_KEY_ID` and `B2_APPLICATION_KEY`.

Target bucket remains the repository variable `B2_BUCKET_NAME`, expected to identify `binance-w2e-db-backups-2026`.

## Expected limitation — fail closed

The existing restore key's displayed capabilities include read/list capabilities such as `listBuckets`, `listFiles`, `readFiles`, and other bucket-read permissions. The screenshot did not show `readBucketRetentions`.

The current `scripts/audit_b2_bucket_config.py` explicitly requires both `listBuckets` and `readBucketRetentions`. Therefore, if the restore key lacks `readBucketRetentions`, the manual workflow `.github/workflows/manual-audit-b2-bucket-config.yml` is expected to authenticate/check capabilities and then fail closed with Object Lock retention reported as **UNVERIFIED**. This is an expected permission limitation, not evidence that Object Lock is disabled.

Do not weaken the script's capability check or report retention/Object Lock as verified without a successful API response.

## Workflow execution status

At the time this decision was recorded:
- Workflow source and audit script were inspected on the repository default branch.
- The user had selected reuse of the existing restore key.
- The two `B2_AUDIT_*` GitHub secrets had not yet been confirmed as configured.
- The manual audit workflow had not yet been run with this key.
- Audit result remains **PENDING / UNVERIFIED** until the user adds the secrets and the workflow run is inspected.

## Next action

After the user confirms the two secrets are saved in GitHub, manually dispatch `manual-audit-b2-bucket-config.yml` from the default branch. Inspect the run result and logs without exposing secret values. Preserve fail-closed behavior. If `readBucketRetentions` is missing, record that specific blocker and leave Object Lock retention unverified.

## Production safety

This decision does not authorize production publishing, CMS ingestion, database changes, backup-key changes, B2 bucket mutations, or changes to production recovery configuration. The project remains **NO-GO** until all independent production gates pass and the user explicitly approves activation.
