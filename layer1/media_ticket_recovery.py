"""Bounded status-only reconciliation for in-flight Binance media uploads.

A durable PUT acknowledgement may be missing if the process crashed after the
storage provider accepted the PUT. Polling the persisted encrypted ticket can
confirm processing without repeating a presign request or storage PUT.
"""
from __future__ import annotations

from typing import Callable

from layer1.media_ticket_polling import MediaTicketPollResult


def reconcile_in_flight_media_uploads(*, store, cipher, api_key: str,
                                       poll_fn: Callable[[str, str], str | None | MediaTicketPollResult],
                                       limit: int = 5) -> dict:
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("Binance Square API key is required for media recovery")
    if not callable(poll_fn):
        raise ValueError("media status poll function is required")
    rows = store.load_recoverable_media_uploads(limit=limit)
    result = {"checked": 0, "completed": 0, "pending": 0, "failed": 0, "poll_errors": 0}
    for row in rows:
        result["checked"] += 1
        identity = {"authorization_id": row["authorization_id"], "image_hash": row["image_hash"]}
        try:
            envelope = row["encrypted_ticket"]
            if "key_id" in row and (
                not isinstance(envelope, dict) or envelope.get("key_id") != row["key_id"]
            ):
                raise ValueError("persisted media ticket envelope/key ID mismatch")
            ticket = cipher.decrypt(envelope, identity=identity)
        except Exception:
            # A missing/rotated key or corrupt envelope affects this ticket only.
            # Keep the batch moving, but make the scheduled job fail for review.
            result["poll_errors"] += 1
            continue
        try:
            poll_result = poll_fn(api_key, ticket)
        except Exception:
            result["poll_errors"] += 1
            continue

        image_url = None
        if isinstance(poll_result, MediaTicketPollResult):
            if poll_result.status == "COMPLETED":
                image_url = poll_result.image_url
            elif poll_result.status == "PENDING":
                result["pending"] += 1
                continue
            elif poll_result.status == "FAILED":
                try:
                    transitioned = store.mark_media_upload_failed(
                        authorization_id=row["authorization_id"],
                        image_hash=row["image_hash"],
                        owner_token=row["owner_token"],
                        fencing_token=row["fencing_token"],
                        failure_code=poll_result.reason_code or "PROVIDER_REPORTED_FAILURE",
                    )
                except Exception:
                    result["poll_errors"] += 1
                    continue
                if transitioned:
                    result["failed"] += 1
                else:
                    # A changed owner/fence or a concurrent state transition
                    # means this recovery worker no longer owns the row.
                    result["poll_errors"] += 1
                continue
            else:
                result["poll_errors"] += 1
                continue
        elif poll_result is None:
            # Backward compatibility for callers using the original Optional[str] contract.
            result["pending"] += 1
            continue
        elif isinstance(poll_result, str) and poll_result.strip():
            image_url = poll_result.strip()
        else:
            result["poll_errors"] += 1
            continue

        try:
            store.save_media_upload_receipt(
                authorization_id=row["authorization_id"],
                quota_reservation_id=row["quota_reservation_id"],
                draft_hash=row["draft_hash"], image_hash=row["image_hash"],
                image_url=image_url, intent_owner_token=row["owner_token"],
                fencing_token=row["fencing_token"],
            )
        except Exception:
            # Do not lose the rest of the bounded batch on one persistence fault.
            # The ticket remains durable/in-flight and can be reconciled next run.
            result["poll_errors"] += 1
            continue
        result["completed"] += 1
    return result
