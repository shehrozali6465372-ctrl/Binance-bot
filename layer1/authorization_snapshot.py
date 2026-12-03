"""Verify persisted publication authorization snapshots before media side effects."""
from __future__ import annotations

from typing import Any


def verify_authorization_snapshot(payload: dict[str, Any], authorization_id: str) -> None:
    from layer1.publication_authorization import PublicationAuthorization
    if not isinstance(payload, dict) or not isinstance(authorization_id, str):
        raise ValueError("persisted authorization snapshot schema is invalid")
    normalized = dict(payload)
    normalized["approved_claim_ids"] = tuple(normalized.get("approved_claim_ids") or ())
    normalized["image_hashes"] = tuple(normalized.get("image_hashes") or ())
    try:
        authorization = PublicationAuthorization(**normalized)
    except (TypeError, ValueError):
        raise ValueError("persisted authorization snapshot schema is invalid") from None
    if authorization.authorization_id != authorization_id or not authorization.verify_integrity():
        raise ValueError("persisted authorization snapshot integrity check failed")
