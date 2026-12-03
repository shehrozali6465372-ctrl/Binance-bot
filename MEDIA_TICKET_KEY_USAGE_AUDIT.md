# Media Ticket Encryption Key Usage Audit

**Purpose:** Produce a read-only inventory of key IDs still referenced by persisted encrypted media-upload tickets. This supports key rotation and retirement evidence without exposing ticket ciphertext or key material.

## Command

Run only against the owner-approved database target, using strict TLS and the approved CA bundle:

```bash
POSTGRES_DSN='host=<approved-host> dbname=<approved-db> user=<read-only-audit-role> sslmode=verify-full sslrootcert=<ca-bundle-path> channel_binding=require' \
python scripts/audit_media_ticket_key_usage.py \
  --configured-key-ids active-v2,retained-v1 \
  --retiring-key-id retained-v1
```

The script accepts key IDs only; never pass encryption key material. It runs the shared read-only PostgreSQL connection guard, which requires `sslmode=verify-full`, an existing `sslrootcert` file, and `SET TRANSACTION READ ONLY`.

## Checks performed

- Counts persisted rows with `encrypted_ticket IS NOT NULL`, grouped by `ticket_key_id` and upload state.
- Checks the envelope's embedded `key_id` matches the database `ticket_key_id`.
- Checks the JSON envelope has `AES-256-GCM`, version `1`, nonce and ciphertext fields; no ciphertext or plaintext is returned.
- If configured key IDs are supplied, reports persisted key IDs absent from that configured set.
- If `--retiring-key-id` is supplied, reports the number of current database rows still using it.

## Interpretation and limitations

- `database_retirement_clear=true` means only that the current database inventory has zero rows for the selected key ID.
- `full_retirement_proven` deliberately remains `false`: database rows do not cover backups, PITR snapshots, exported archives, disaster-recovery copies, or independently held ciphertext. A named key owner and recovery custodian must attest to those stores and the restore process before key destruction.
- A zero-row result on a disposable/test branch is not production retirement evidence.
- The script never decrypts tickets, reads secret values, changes key configuration, deletes rows, rotates keys, or modifies database state.


## Latest disposable-branch result (2026-12-01)

- Database: `binance_onchain_test` on the disposable Neon branch, accessed with `sslmode=verify-full` and `channel_binding=require`.
- Persisted encrypted ticket rows: **0**; key IDs: none; malformed/mismatched envelopes: 0.
- `integration-test-v1` has zero rows in this database. This is a database-only observation; `full_retirement_proven` remains false and no production key retirement is authorized by this result.
