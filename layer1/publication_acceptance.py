"""Durable proof and recovery for provider-confirmed publication acceptance."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any


def _canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _verify_authorization_snapshot(payload: dict[str, Any], authorization_id: str) -> None:
    from layer1.publication_authorization import PublicationAuthorization
    normalized = dict(payload)
    normalized["approved_claim_ids"] = tuple(normalized.get("approved_claim_ids") or ())
    normalized["image_hashes"] = tuple(normalized.get("image_hashes") or ())
    try:
        authorization = PublicationAuthorization(**normalized)
    except (TypeError, ValueError):
        raise ValueError("persisted authorization snapshot schema is invalid") from None
    if authorization.authorization_id != authorization_id or not authorization.verify_integrity():
        raise ValueError("persisted authorization snapshot integrity check failed")


def record_sqlite_provider_acceptance(
    connection: sqlite3.Connection, *, attempt_id: int, authorization_id: str,
    symbol: str, content_hash: str, remote_post_id: str, share_link: str,
    http_status: int, provider_code: str, observed_at: str | None = None,
) -> dict[str, Any]:
    """Persist a typed receipt only for a validated successful provider response."""
    if isinstance(attempt_id, bool) or not isinstance(attempt_id, int) or attempt_id < 1:
        raise ValueError("acceptance receipt requires a positive attempt ID")
    if not isinstance(authorization_id, str) or not re.fullmatch(r"[0-9a-f]{64}", authorization_id):
        raise ValueError("acceptance receipt requires a lowercase authorization digest")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{2,20}", symbol):
        raise ValueError("acceptance receipt requires a normalized asset symbol")
    if not isinstance(content_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", content_hash):
        raise ValueError("acceptance receipt requires a lowercase content digest")
    if not isinstance(remote_post_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_post_id):
        raise ValueError("acceptance receipt requires a valid remote post ID")
    if not isinstance(share_link, str):
        raise ValueError("acceptance receipt share link must be a string")
    if isinstance(http_status, bool) or not isinstance(http_status, int) or not 200 <= http_status < 300:
        raise ValueError("acceptance receipt requires a successful HTTP status")
    if provider_code != "000000":
        raise ValueError("acceptance receipt requires Binance success code 000000")

    from layer1.publication_postgres import validate_attempt_completion
    validate_attempt_completion(
        current_status="SUBMITTING", target_status="PUBLICATION_UNKNOWN",
        existing_remote_id="", existing_share_link="",
        remote_post_id=remote_post_id, share_link=share_link,
    )

    timestamp = observed_at or _utc_now()
    try:
        parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ValueError("acceptance receipt timestamp must be ISO-8601") from None
    if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
        raise ValueError("acceptance receipt timestamp must include timezone")
    timestamp = parsed_time.astimezone(timezone.utc).isoformat()

    if connection.in_transaction:
        raise RuntimeError("acceptance receipt persistence requires its own durable transaction")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        attempt = connection.execute(
            "SELECT id,coin_symbol,content_hash,status,authorization_id,remote_post_id,share_link "
            "FROM publication_attempts WHERE id=?", (attempt_id,),
        ).fetchone()
        if (attempt is None or attempt["status"] != "SUBMITTING"
                or attempt["authorization_id"] != authorization_id
                or attempt["remote_post_id"] or attempt["share_link"]
                or attempt["coin_symbol"] != symbol or attempt["content_hash"] != content_hash):
            raise ValueError("acceptance receipt does not match the exact submitting attempt")
        authorization = connection.execute(
            "SELECT payload_json,quota_reservation_id,draft_id,content_hash "
            "FROM publication_authorizations WHERE authorization_id=?", (authorization_id,),
        ).fetchone()
        if authorization is None:
            raise ValueError("durable authorization snapshot is missing")
        payload = json.loads(authorization["payload_json"])
        _verify_authorization_snapshot(payload, authorization_id)
        if (payload.get("authorization_id") != authorization_id
                or payload.get("symbol") != symbol or payload.get("content_hash") != content_hash
                or payload.get("draft_id") != authorization["draft_id"]
                or payload.get("quota_reservation_id") != authorization["quota_reservation_id"]
                or authorization["content_hash"] != content_hash):
            raise ValueError("durable authorization snapshot identity mismatch")
        draft = connection.execute(
            "SELECT content,asset_id,content_hash,research_package_id,editorial_brief_id,approved_claim_ids_json "
            "FROM content_draft_versions WHERE draft_id=?", (authorization["draft_id"],),
        ).fetchone()
        if (draft is None or draft["asset_id"] != payload.get("asset_id")
                or draft["content_hash"] != content_hash
                or hashlib.sha256(draft["content"].encode("utf-8")).hexdigest() != content_hash
                or draft["research_package_id"] != payload.get("research_package_id")
                or draft["editorial_brief_id"] != payload.get("editorial_brief_id")):
            raise ValueError("exact persisted authorized draft is missing or mismatched")
        stored_claims = draft["approved_claim_ids_json"]
        if isinstance(stored_claims, str):
            stored_claims = json.loads(stored_claims)
        if not isinstance(stored_claims, list) or sorted(stored_claims) != sorted(payload.get("approved_claim_ids") or []):
            raise ValueError("persisted draft approved claims differ from authorization snapshot")
        # Resolve the exact immutable editorial brief referenced by the snapshot.
        brief = connection.execute(
            "SELECT event_id,research_package_id,payload_json FROM editorial_brief_versions WHERE brief_id=?",
            (payload.get("editorial_brief_id"),),
        ).fetchone()
        if brief is None or brief["event_id"] != payload.get("event_id") or brief["research_package_id"] != payload.get("research_package_id"):
            raise ValueError("persisted editorial brief no longer matches authorization snapshot")
        brief_payload = brief["payload_json"] if isinstance(brief["payload_json"], dict) else json.loads(brief["payload_json"])
        from layer1.editorial_strategy import editorial_brief_approved_claim_ids
        if not set(stored_claims).issubset(set(editorial_brief_approved_claim_ids(brief_payload))):
            raise ValueError("persisted draft claims exceed the authorized editorial brief allowlist")
        quota = connection.execute(
            "SELECT reservation_id,symbol,status,authorization_id,attempt_id "
            "FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization["quota_reservation_id"],),
        ).fetchone()
        if (quota is None or quota["status"] != "SUBMITTING"
                or quota["authorization_id"] != authorization_id
                or quota["attempt_id"] != attempt_id or quota["symbol"] != symbol):
            raise ValueError("acceptance receipt quota binding is missing or mismatched")

        receipt_payload = {
            "attempt_id": attempt_id, "authorization_id": authorization_id,
            "symbol": symbol, "content_hash": content_hash,
            "remote_post_id": remote_post_id, "share_link": share_link,
            "http_status": http_status, "provider_code": provider_code,
            "observed_at": timestamp,
        }
        receipt_id = hashlib.sha256(_canonical_json(receipt_payload).encode("utf-8")).hexdigest()
        existing = connection.execute(
            "SELECT receipt_id,payload_json FROM publication_acceptance_receipts WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        if existing is not None:
            if existing["receipt_id"] != receipt_id or json.loads(existing["payload_json"]) != receipt_payload:
                raise ValueError("attempt already has a different provider-acceptance receipt")
            return {"receipt_id": receipt_id, **receipt_payload}
        connection.execute(
            "INSERT INTO publication_acceptance_receipts "
            "(receipt_id,attempt_id,authorization_id,symbol,content_hash,remote_post_id,share_link,http_status,provider_code,observed_at,payload_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (receipt_id, attempt_id, authorization_id, symbol, content_hash,
             remote_post_id, share_link, http_status, provider_code, timestamp,
             _canonical_json(receipt_payload)),
        )
        return {"receipt_id": receipt_id, **receipt_payload}


def recover_sqlite_publication_from_receipt(
    connection: sqlite3.Connection, *, attempt_id: int,
) -> dict[str, Any]:
    """Atomically reconstruct the canonical post and finalize ledger from a valid receipt."""
    if isinstance(attempt_id, bool) or not isinstance(attempt_id, int) or attempt_id < 1:
        raise ValueError("recovery requires a positive attempt ID")
    if connection.in_transaction:
        raise RuntimeError("receipt recovery requires its own durable transaction")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        receipt = connection.execute(
            "SELECT * FROM publication_acceptance_receipts WHERE attempt_id=?", (attempt_id,),
        ).fetchone()
        if receipt is None:
            raise ValueError("provider-acceptance receipt is missing")
        receipt_payload = json.loads(receipt["payload_json"])
        expected_receipt_id = hashlib.sha256(_canonical_json(receipt_payload).encode("utf-8")).hexdigest()
        receipt_columns = {
            "attempt_id": receipt["attempt_id"],
            "authorization_id": receipt["authorization_id"],
            "symbol": receipt["symbol"], "content_hash": receipt["content_hash"],
            "remote_post_id": receipt["remote_post_id"], "share_link": receipt["share_link"],
            "http_status": receipt["http_status"], "provider_code": receipt["provider_code"],
            "observed_at": receipt["observed_at"],
        }
        if (receipt["receipt_id"] != expected_receipt_id
                or receipt_payload != receipt_columns
                or receipt_payload.get("attempt_id") != attempt_id
                or receipt_payload.get("provider_code") != "000000"):
            raise ValueError("provider-acceptance receipt integrity check failed")
        attempt = connection.execute(
            "SELECT * FROM publication_attempts WHERE id=?", (attempt_id,),
        ).fetchone()
        if (attempt is None or attempt["status"] not in {"SUBMITTING", "PUBLICATION_UNKNOWN", "PUBLISHED_CONFIRMED"}
                or attempt["authorization_id"] != receipt["authorization_id"]
                or attempt["coin_symbol"] != receipt["symbol"]
                or attempt["content_hash"] != receipt["content_hash"]
                or (attempt["remote_post_id"] and attempt["remote_post_id"] != receipt["remote_post_id"])
                or (attempt["share_link"] and attempt["share_link"] != receipt["share_link"])):
            raise ValueError("receipt does not match a recoverable publication attempt")
        authorization = connection.execute(
            "SELECT payload_json,draft_id,quota_reservation_id FROM publication_authorizations WHERE authorization_id=?",
            (receipt["authorization_id"],),
        ).fetchone()
        if authorization is None:
            raise ValueError("exact authorization snapshot is missing")
        auth_payload = json.loads(authorization["payload_json"])
        _verify_authorization_snapshot(auth_payload, receipt["authorization_id"])
        if (auth_payload.get("authorization_id") != receipt["authorization_id"]
                or auth_payload.get("symbol") != receipt["symbol"]
                or auth_payload.get("content_hash") != receipt["content_hash"]
                or auth_payload.get("draft_id") != authorization["draft_id"]
                or auth_payload.get("quota_reservation_id") != authorization["quota_reservation_id"]):
            raise ValueError("authorization snapshot identity mismatch")
        draft = connection.execute(
            "SELECT content,asset_id,content_hash,research_package_id,editorial_brief_id,approved_claim_ids_json "
            "FROM content_draft_versions WHERE draft_id=?", (authorization["draft_id"],),
        ).fetchone()
        if (draft is None or draft["asset_id"] != auth_payload.get("asset_id")
                or draft["content_hash"] != receipt["content_hash"]
                or hashlib.sha256(draft["content"].encode("utf-8")).hexdigest() != receipt["content_hash"]
                or draft["research_package_id"] != auth_payload.get("research_package_id")
                or draft["editorial_brief_id"] != auth_payload.get("editorial_brief_id")):
            raise ValueError("exact authorized draft is missing or mismatched")
        stored_claims = draft["approved_claim_ids_json"]
        if isinstance(stored_claims, str):
            stored_claims = json.loads(stored_claims)
        if not isinstance(stored_claims, list) or sorted(stored_claims) != sorted(auth_payload.get("approved_claim_ids") or []):
            raise ValueError("persisted draft approved claims differ from authorization snapshot")
        brief = connection.execute(
            "SELECT event_id,research_package_id,payload_json FROM editorial_brief_versions WHERE brief_id=?",
            (auth_payload.get("editorial_brief_id"),),
        ).fetchone()
        if brief is None or brief["event_id"] != auth_payload.get("event_id") or brief["research_package_id"] != auth_payload.get("research_package_id"):
            raise ValueError("persisted editorial brief no longer matches authorization snapshot")
        brief_payload = brief["payload_json"] if isinstance(brief["payload_json"], dict) else json.loads(brief["payload_json"])
        from layer1.editorial_strategy import editorial_brief_approved_claim_ids
        if not set(stored_claims).issubset(set(editorial_brief_approved_claim_ids(brief_payload))):
            raise ValueError("persisted draft claims exceed the authorized editorial brief allowlist")
        quota = connection.execute(
            "SELECT reservation_id,symbol,status,authorization_id,attempt_id FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization["quota_reservation_id"],),
        ).fetchone()
        if (quota is None or quota["symbol"] != receipt["symbol"]
                or quota["authorization_id"] != receipt["authorization_id"]
                or quota["attempt_id"] != attempt_id
                or quota["status"] not in {"SUBMITTING", "PUBLICATION_UNKNOWN", "PUBLISHED_CONFIRMED"}):
            raise ValueError("receipt quota binding is missing or inconsistent")

        matching_posts = []
        for row in connection.execute(
            "SELECT id,content,coin_symbol,metadata FROM posts "
            "WHERE json_valid(metadata) AND json_extract(metadata,'$.remote_post_id')=?",
            (receipt["remote_post_id"],),
        ).fetchall():
            metadata = json.loads(row["metadata"] or "{}")
            matching_posts.append((row, metadata))
        if len(matching_posts) > 1:
            raise ValueError("multiple canonical posts already use this remote post ID")
        if matching_posts:
            post_row, metadata = matching_posts[0]
            if (post_row["content"] != draft["content"]
                    or post_row["coin_symbol"] != receipt["symbol"]
                    or metadata.get("authorization_id") != receipt["authorization_id"]
                    or metadata.get("acceptance_receipt_id") != receipt["receipt_id"]):
                raise ValueError("existing canonical post conflicts with the acceptance receipt")
            post_id = int(post_row["id"])
        else:
            metadata = {
                "coin_symbol": receipt["symbol"], "remote_post_id": receipt["remote_post_id"],
                "share_link": receipt["share_link"], "publication_status": "PUBLISHED_CONFIRMED",
                "authorization_id": receipt["authorization_id"],
                "acceptance_receipt_id": receipt["receipt_id"],
                "publication_attempt_id": attempt_id, "content_hash": receipt["content_hash"],
                "provider_code": receipt["provider_code"], "provider_accepted_at": receipt["observed_at"],
            }
            cursor = connection.execute(
                "INSERT INTO posts (created_at,coin_symbol,content,metadata) VALUES (?,?,?,?)",
                (receipt["observed_at"], receipt["symbol"], draft["content"], _canonical_json(metadata)),
            )
            post_id = int(cursor.lastrowid)
        if attempt["status"] != "PUBLISHED_CONFIRMED":
            updated_attempt = connection.execute(
                "UPDATE publication_attempts SET status='PUBLISHED_CONFIRMED',remote_post_id=?,share_link=?,http_status=?,error='',updated_at=? WHERE id=? AND status IN ('SUBMITTING','PUBLICATION_UNKNOWN')",
                (receipt["remote_post_id"], receipt["share_link"] or None,
                 receipt["http_status"], receipt["observed_at"], attempt_id),
            )
            if updated_attempt.rowcount != 1:
                raise RuntimeError("publication attempt changed during receipt recovery")
        if quota["status"] != "PUBLISHED_CONFIRMED":
            updated_quota = connection.execute(
                "UPDATE publication_quota_reservations SET status='PUBLISHED_CONFIRMED',updated_at=? WHERE reservation_id=? AND attempt_id=? AND authorization_id=? AND status IN ('SUBMITTING','PUBLICATION_UNKNOWN')",
                (receipt["observed_at"], quota["reservation_id"], attempt_id, receipt["authorization_id"]),
            )
            if updated_quota.rowcount != 1:
                raise RuntimeError("quota reservation changed during receipt recovery")
        return {"status": "PUBLISHED_CONFIRMED", "post_id": post_id,
                "remote_post_id": receipt["remote_post_id"], "receipt_id": receipt["receipt_id"]}
