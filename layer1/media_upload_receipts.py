"""Canonical validation and identity for persisted authorized media-upload receipts."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit


def validate_media_upload_receipt(*, authorization_id, quota_reservation_id,
                                   draft_hash, image_hash, image_url, uploaded_at=None):
    if not isinstance(authorization_id, str) or not re.fullmatch(r"[0-9a-f]{64}", authorization_id):
        raise ValueError("media receipt requires a valid authorization ID")
    if not isinstance(quota_reservation_id, str) or not quota_reservation_id.strip():
        raise ValueError("media receipt requires a quota reservation ID")
    for label, value in (("draft", draft_hash), ("image", image_hash)):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError(f"media receipt {label} hash must be lowercase SHA-256")
    if not isinstance(image_url, str) or not image_url:
        raise ValueError("media receipt requires the exact uploaded image URL")
    try:
        parsed = urlsplit(image_url)
        host = (parsed.hostname or "").lower()
        valid_host = host == "bin.bnbstatic.com" or host.endswith(".bnbstatic.com")
        valid_url = (
            parsed.scheme == "https" and valid_host
            and parsed.port in (None, 443)
            and parsed.username is None and parsed.password is None
            and not parsed.fragment
        )
    except (TypeError, ValueError):
        valid_url = False
    if not valid_url:
        raise ValueError("media receipt URL is not an allowlisted Binance CDN URL")
    timestamp = uploaded_at or datetime.now(timezone.utc).isoformat()
    try:
        parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
            raise ValueError
        timestamp = parsed_time.astimezone(timezone.utc).isoformat()
    except (AttributeError, TypeError, ValueError):
        raise ValueError("media receipt upload timestamp must be timezone-aware ISO-8601") from None
    payload = {
        "authorization_id": authorization_id,
        "quota_reservation_id": quota_reservation_id,
        "draft_hash": draft_hash,
        "image_hash": image_hash,
        "image_url": image_url,
        "uploaded_at": timestamp,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    payload["receipt_id"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload
