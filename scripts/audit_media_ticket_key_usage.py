#!/usr/bin/env python3
"""Read-only inventory of persisted media-ticket encryption key IDs."""
from __future__ import annotations

import argparse
import json
import os
import re

_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def audit_media_ticket_key_usage(connection, *, retiring_key_id=None, configured_key_ids=None):
    if retiring_key_id is not None and (
        not isinstance(retiring_key_id, str) or not _KEY_ID_RE.fullmatch(retiring_key_id)
    ):
        raise ValueError("retiring key ID is invalid")
    configured = None
    if configured_key_ids is not None:
        configured = set(configured_key_ids)
        if any(not isinstance(key_id, str) or not _KEY_ID_RE.fullmatch(key_id) for key_id in configured):
            raise ValueError("configured media-ticket key ID is invalid")
    rows = connection.execute(
        """SELECT ticket_key_id, state, COUNT(*) AS ticket_count,
                  COUNT(*) FILTER (
                      WHERE encrypted_ticket->>'key_id' IS DISTINCT FROM ticket_key_id
                  ) AS key_id_mismatch_count,
                  COUNT(*) FILTER (
                      WHERE jsonb_typeof(encrypted_ticket) IS DISTINCT FROM 'object'
                         OR encrypted_ticket->>'algorithm' IS DISTINCT FROM 'AES-256-GCM'
                         OR encrypted_ticket->>'version' IS DISTINCT FROM '1'
                         OR encrypted_ticket->>'nonce' IS NULL
                         OR encrypted_ticket->>'ciphertext' IS NULL
                         OR ticket_key_id IS NULL
                  ) AS malformed_envelope_count
           FROM publication_media_upload_intents
           WHERE encrypted_ticket IS NOT NULL
           GROUP BY ticket_key_id, state
           ORDER BY ticket_key_id, state"""
    ).fetchall()
    key_ids = sorted({row["ticket_key_id"] for row in rows if row["ticket_key_id"]})
    ticket_count = sum(int(row["ticket_count"]) for row in rows)
    mismatch_count = sum(int(row["key_id_mismatch_count"]) for row in rows)
    malformed_count = sum(int(row["malformed_envelope_count"]) for row in rows)
    missing_configured = sorted(set(key_ids) - configured) if configured is not None else []
    retiring_count = (
        sum(int(row["ticket_count"]) for row in rows if row["ticket_key_id"] == retiring_key_id)
        if retiring_key_id is not None else None
    )
    passed = mismatch_count == 0 and malformed_count == 0 and not missing_configured
    return {
        "mode": "READ_ONLY_MEDIA_TICKET_KEY_INVENTORY",
        "status": "PASS" if passed else "FAIL",
        "ticket_count": ticket_count,
        "key_ids": key_ids,
        "counts_by_key_and_state": [
            {"key_id": row["ticket_key_id"], "state": row["state"], "ticket_count": int(row["ticket_count"])}
            for row in rows
        ],
        "key_id_mismatch_count": mismatch_count,
        "malformed_envelope_count": malformed_count,
        "configured_key_ids_checked": configured is not None,
        "missing_configured_key_ids": missing_configured,
        "retiring_key_id": retiring_key_id,
        "retiring_key_ticket_count": retiring_count,
        "database_retirement_clear": retiring_count == 0 if retiring_key_id is not None else None,
        "retirement_scope": "current_database_rows_only",
        "full_retirement_proven": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN", ""))
    parser.add_argument("--configured-key-ids", default="", help="comma-separated key IDs; never pass key material")
    parser.add_argument("--retiring-key-id", default=None)
    args = parser.parse_args(argv)
    configured = (
        {item.strip() for item in args.configured_key_ids.split(",") if item.strip()}
        if args.configured_key_ids else None
    )
    try:
        from scripts.audit_onchain_postgres_roles import open_postgres_readonly
    except ModuleNotFoundError:
        from audit_onchain_postgres_roles import open_postgres_readonly
    connection = open_postgres_readonly(args.postgres_dsn)
    try:
        report = audit_media_ticket_key_usage(
            connection, retiring_key_id=args.retiring_key_id, configured_key_ids=configured,
        )
    finally:
        connection.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
