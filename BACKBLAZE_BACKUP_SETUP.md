# Daily PostgreSQL backup to Backblaze B2

## Current implementation status

The repository now contains a scheduled/manual GitHub Actions workflow and a fail-closed backup runner. The runner pins the database name, host, TLS mode and dedicated database role before it starts `pg_dump`; writes a mode-0600 temporary `.pgpass` file so the DSN/password never appear in process arguments; writes a custom-format dump to temporary storage; encrypts it with `age`; uploads only the encrypted object to the private B2 bucket; and permanently removes current daily objects older than 14 days after a successful upload.

This is **not active yet**. It requires the operator-created production read-only database role and GitHub repository secrets/variables below. Do not substitute `POSTGRES_DSN`, `binance_publisher_app`, the migration owner, or a production write-capable account.

## Backblaze bucket

- Bucket: `binance-w2e-db-backups-2026`
- Visibility: Private
- Bucket encryption: Backblaze-managed encryption at rest is enabled.
- The B2 application key must be scoped to this bucket only and must never be the Master Application Key.
- Required B2 capabilities: list files, read files (for restore verification), write files and delete files (for 14-day cleanup). Do not grant bucket administration or all-bucket listing.
- Keep the generated application key secret out of chat, source control and logs.

The dashboard option **“Keep prior versions for 14 days”** governs older versions of the same object; it does not expire uniquely named daily backup objects. The workflow therefore runs `rclone delete --min-age 14d` against the dedicated `postgres/daily` prefix and sets `RCLONE_B2_HARD_DELETE=true`, so current unique backup objects older than 14 days are permanently deleted rather than hidden and retained for another 14 days. The bucket lifecycle setting remains useful for any prior versions created by a same-name overwrite. Verify hard-delete and age filtering against disposable test objects before treating retention as accepted. Never enable Object Lock for this bucket while automatic deletion is required.

## GitHub repository variables

- `BACKUP_EXPECTED_DATABASE` = `binance_publisher_production`
- `BACKUP_EXPECTED_HOST` = exact Neon production database hostname (hostname only; no credentials)
- `BACKUP_AGE_RECIPIENT` = age public recipient (`age1...`); public key only
- `B2_BUCKET_NAME` = `binance-w2e-db-backups-2026`

## GitHub repository secrets

- `BACKUP_POSTGRES_DSN` = production PostgreSQL URI for `binance_backup_reader`, with `sslmode=verify-full`; do not use the publisher/runtime DSN.
- `B2_APPLICATION_KEY_ID` = bucket-scoped B2 application key ID
- `B2_APPLICATION_KEY` = matching B2 application key secret

Keep the matching age private identity offline in a secure operator-controlled location. It is needed for restore, but the scheduled backup workflow must receive only the public recipient. Never put the age private identity in the repository or backup workflow.

## Database role prerequisite

An authorized database owner must provision `binance_backup_reader` on the production database with CONNECT and SELECT on the required database schemas/tables/sequences, and no INSERT, UPDATE, DELETE, TRUNCATE, CREATE, ownership, role-management or bypass-RLS privileges. Grant default read privileges for future objects as appropriate. Verify the effective role grants before storing its DSN in GitHub. This repository workflow does not create or modify production roles.

## Workflow behavior and acceptance gates

- Schedule: daily at 03:30 UTC; manual dispatch is restricted to the repository default branch.
- No `pull_request` or `push` trigger; no secrets are exposed to untrusted PR code.
- GitHub token permission: `contents: read` only.
- No database migrations or application writes are performed.
- The encrypted dump is uploaded to B2; plaintext dump exists only in the runner's temporary directory and is removed before upload.
- A successful job is not enough for DR acceptance. Confirm the object exists, download it with a read-scoped key, decrypt it with the offline identity, restore into a disposable PostgreSQL database, run schema/data integrity checks, and record restore time/RPO evidence.
- Confirm the cleanup behavior on disposable objects before relying on the 14-day policy. Monitor B2 storage/transactions against the free allowance.
