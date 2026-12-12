"""Read-only aggregate monitoring for persisted media-upload intents.

This module reports counts and ages only. It never reads ticket envelopes,
owner tokens, provider credentials, or per-ticket identities.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping


_MEDIA_STATES = ("CLAIMED", "TICKET_ISSUED", "UPLOAD_IN_FLIGHT", "COMPLETED", "FAILED")
_PENDING_STATES = frozenset(("CLAIMED", "TICKET_ISSUED", "UPLOAD_IN_FLIGHT"))


def _nonnegative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"media monitoring aggregate count is invalid: {label}")
    return value


def _age_seconds(now: datetime, timestamp: Any, label: str) -> int | None:
    if timestamp is None:
        return None
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError(f"media monitoring timestamp is invalid: {label}")
    return max(0, int((now - timestamp).total_seconds()))


def monitor_media_upload_backlog(connection, *, now: datetime | None = None) -> dict:
    """Return aggregate state/backlog/age metrics from one SELECT-only query."""
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("media monitoring reference time must be timezone-aware")

    rows = connection.execute(
        """
        SELECT
            state,
            COUNT(*) AS count,
            MIN(
                CASE
                    WHEN state = 'TICKET_ISSUED' THEN ticket_issued_at
                    WHEN state = 'UPLOAD_IN_FLIGHT'
                        THEN COALESCE(put_acknowledged_at, upload_started_at, ticket_issued_at, updated_at)
                    WHEN state = 'FAILED' THEN failed_at
                    ELSE updated_at
                END
            ) AS oldest_activity_at,
            COUNT(*) FILTER (
                WHERE state IN ('CLAIMED', 'TICKET_ISSUED') AND lease_expires_at <= %s
            ) AS expired_lease_count,
            MIN(lease_expires_at) FILTER (
                WHERE state IN ('CLAIMED', 'TICKET_ISSUED') AND lease_expires_at <= %s
            ) AS oldest_expired_lease_at,
            COUNT(*) FILTER (
                WHERE state = 'UPLOAD_IN_FLIGHT' AND put_acknowledged_at IS NULL
            ) AS unacknowledged_upload_count
        FROM publication_media_upload_intents
        GROUP BY state
        ORDER BY state
        """,
        (current, current),
    ).fetchall()

    state_counts = {state: 0 for state in _MEDIA_STATES}
    state_ages: dict[str, int | None] = {state: None for state in _MEDIA_STATES}
    pending_ages: list[int] = []
    failed_ages: list[int] = []
    expired_lease_ages: list[int] = []
    expired_lease_count = 0
    unacknowledged_upload_count = 0
    seen_states: set[str] = set()

    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("media monitoring database row is invalid")
        state = row.get("state")
        if state not in state_counts:
            raise ValueError("unknown media upload state in monitoring snapshot")
        if state in seen_states:
            raise ValueError("duplicate media upload state in monitoring snapshot")
        seen_states.add(state)

        count = _nonnegative_int(row.get("count"), f"{state}.count")
        state_counts[state] = count
        expired = _nonnegative_int(row.get("expired_lease_count"), f"{state}.expired_lease_count")
        unacknowledged = _nonnegative_int(
            row.get("unacknowledged_upload_count"), f"{state}.unacknowledged_upload_count"
        )
        expired_lease_count += expired
        unacknowledged_upload_count += unacknowledged

        age = _age_seconds(current, row.get("oldest_activity_at"), f"{state}.oldest_activity_at")
        if count and age is None:
            raise ValueError(f"media monitoring oldest activity is missing: {state}")
        state_ages[state] = age
        if state in _PENDING_STATES and age is not None:
            pending_ages.append(age)
        if state == "FAILED" and age is not None:
            failed_ages.append(age)

        expired_at = _age_seconds(
            current, row.get("oldest_expired_lease_at"), f"{state}.oldest_expired_lease_at"
        )
        if expired and expired_at is None:
            raise ValueError(f"media monitoring expired lease timestamp is missing: {state}")
        if expired_at is not None:
            expired_lease_ages.append(expired_at)

        if state != "UPLOAD_IN_FLIGHT" and unacknowledged:
            raise ValueError("unacknowledged upload count is inconsistent with persisted state")

    return {
        "state_counts": state_counts,
        "state_oldest_age_seconds": state_ages,
        "pending_count": sum(state_counts[state] for state in _PENDING_STATES),
        "failed_count": state_counts["FAILED"],
        "expired_lease_count": expired_lease_count,
        "unacknowledged_upload_count": unacknowledged_upload_count,
        "oldest_pending_age_seconds": max(pending_ages) if pending_ages else None,
        "oldest_failed_age_seconds": max(failed_ages) if failed_ages else None,
        "oldest_expired_lease_age_seconds": max(expired_lease_ages) if expired_lease_ages else None,
    }
