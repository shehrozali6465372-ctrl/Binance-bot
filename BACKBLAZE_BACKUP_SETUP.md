# Daily PostgreSQL backup to Backblaze B2

## Current implementation status

The scheduled/manual GitHub Actions workflow and fail-closed backup runner are committed on the Module 9 continuation PR branch. The production read-only role, GitHub secret names, and public configuration variables have been verified. The workflow is **not active** until this draft PR is reviewed and merged to the repository default branch; no backup has been uploaded yet.

The runner pins the database name, host, TLS mode and dedicated database role before it starts `pg_dump`; writes a mode-0600 temporary `.pgpass` file so the DSN/password never appear in process arguments; writes a custom-format dump to temporary storage; encrypts it with `age`; uploads only the encrypted object to the private B2 bucket; and permanently removes current daily objects older than 14 days after a successful upload.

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

## Verified GitHub repository secrets

- `BACKUP_POSTGRES_DSN` = present; value intentionally not read
- `B2_APPLICATION_KEY_ID` = present; value intentionally not read
- `B2_APPLICATION_KEY` = present; value intentionally not read

The backup DSN must use the production `binance_backup_reader` role, direct/non-pooler Neon endpoint, `sslmode=verify-full`, and `channel_binding=require`. Never use the publisher/runtime DSN.

Keep the matching age private identity offline in a secure operator-controlled location. It is needed for restore, but the scheduled backup workflow must receive only the public recipient. Never put the age private identity in the repository or backup workflow.

## Production database role

`binance_backup_reader` was created on the production database with CONNECT and SELECT on the public schema's 38 tables and 6 sequences. Verification confirmed LOGIN enabled, no SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS, public schema USAGE but no CREATE, no table write/DDL privileges, and no sequence USAGE/UPDATE privileges. Default SELECT grants for future objects were configured for the production object owner. The role authenticated successfully for a read-only metadata query.

The production database currently has one application schema (`public`); no additional application schema required grants at the time of verification.

## Workflow behavior and acceptance gates

- Schedule: daily at 03:30 UTC; manual dispatch is restricted to the repository default branch.
- No `pull_request` or `push` trigger; no secrets are exposed to untrusted PR code.
- GitHub token permission: `contents: read` only.
- No database migrations or application writes are performed.
- The encrypted dump is uploaded to B2; plaintext dump exists only in the runner's temporary directory and is removed before upload.
- After PR review and merge to the default branch, run a controlled `workflow_dispatch` test first.
- A successful job is not enough for DR acceptance. Confirm the object exists, download it with a read-scoped key, decrypt it with the offline identity, restore into a disposable PostgreSQL database, run schema/data integrity checks, and record restore time/RPO evidence.
- Confirm the cleanup behavior on disposable objects before relying on the 14-day policy. Monitor B2 storage/transactions against the free allowance.
