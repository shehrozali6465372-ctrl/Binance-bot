"""Fail closed when the off-site encrypted production backup is not fresh."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from typing import Any

_BACKUP_NAME = re.compile(
    r"^binance_publisher_production-\d{8}T\d{6}Z\.dump\.age$"
)


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("backup object has no modification timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("backup object modification timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def evaluate_inventory(
    items: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    max_age_hours: int = 1,
    allowed_clock_skew_seconds: int = 300,
) -> dict[str, Any]:
    """Return the newest encrypted production backup or fail closed."""
    if max_age_hours <= 0 or allowed_clock_skew_seconds < 0:
        raise ValueError("freshness window and clock-skew allowance must be valid")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    backups: list[tuple[datetime, str]] = []
    for item in items:
        if item.get("IsDir"):
            continue
        name = item.get("Name") or item.get("Path")
        if not isinstance(name, str) or not _BACKUP_NAME.fullmatch(name):
            continue
        modified = _parse_timestamp(item.get("ModTime"))
        backups.append((modified, name))
    if not backups:
        raise ValueError("no encrypted production backups found in B2 inventory")
    modified, name = max(backups, key=lambda entry: entry[0])
    age_seconds = (current - modified).total_seconds()
    if age_seconds < -allowed_clock_skew_seconds:
        raise ValueError("latest encrypted production backup has a future modification timestamp")
    age_seconds = max(0, int(age_seconds))
    if age_seconds > max_age_hours * 3600:
        raise ValueError(
            f"latest encrypted production backup is stale ({age_seconds}s > {max_age_hours}h)"
        )
    return {
        "name": name,
        "modified_at": modified.isoformat().replace("+00:00", "Z"),
        "age_seconds": age_seconds,
    }


def evaluate_inventory_with_retry(
    fetch_inventory,
    *,
    now: datetime | None = None,
    attempts: int = 5,
    delay_seconds: int = 30,
    sleep=time.sleep,
) -> dict[str, Any]:
    """Recheck transient stale/empty inventories while a scheduled backup uploads.

    GitHub schedules the backup and freshness monitor independently. A monitor
    can therefore observe the previous object while a valid backup is still
    being uploaded. Retry only those transient inventory states; malformed
    metadata, future timestamps and all other validation failures remain fatal.
    """
    if attempts < 1 or delay_seconds < 0:
        raise ValueError("retry attempts and delay must be valid")
    for attempt in range(attempts):
        try:
            return evaluate_inventory(fetch_inventory(), now=now)
        except ValueError as exc:
            transient = (
                "latest encrypted production backup is stale" in str(exc)
                or "no encrypted production backups found" in str(exc)
            )
            if not transient or attempt == attempts - 1:
                raise
            sleep(delay_seconds)
    raise AssertionError("unreachable freshness retry state")


def main() -> int:
    bucket = os.environ.get("B2_BUCKET_NAME", "").strip()
    prefix = os.environ.get("B2_PREFIX", "postgres/daily").strip("/")
    account = os.environ.get("B2_APPLICATION_KEY_ID", "")
    key = os.environ.get("B2_APPLICATION_KEY", "")
    if not bucket or not prefix or not account or not key:
        raise SystemExit("B2 bucket, prefix and scoped credentials are required")
    remote = f"b2:{bucket}/{prefix}"
    env = os.environ.copy()
    env.update(
        RCLONE_CONFIG_B2_TYPE="b2",
        RCLONE_CONFIG_B2_ACCOUNT=account,
        RCLONE_CONFIG_B2_KEY=key,
    )
    def fetch_inventory() -> list[dict[str, Any]]:
        result = subprocess.run(
            ["rclone", "lsjson", remote, "--files-only"],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        try:
            items = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise SystemExit("B2 inventory returned invalid JSON") from exc
        if not isinstance(items, list):
            raise SystemExit("B2 inventory must be a JSON array")
        return items

    status = evaluate_inventory_with_retry(fetch_inventory)
    age_hours = status["age_seconds"] / 3600
    print(
        "BACKUP_FRESHNESS=PASS "
        f"object={status['name']} "
        f"modified_at={status['modified_at']} "
        f"age_hours={age_hours:.2f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
