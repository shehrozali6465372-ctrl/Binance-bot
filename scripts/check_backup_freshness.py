"""Fail closed unless authenticated encrypted backups prove the off-site RPO."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any

if __package__:
    from .backup_manifest import (
        MANIFEST_INDEX_NAME, parse_manifest_hmac_key,
        verify_backup_manifest_index, verify_backup_record_against_b2,
    )
else:
    from backup_manifest import (
        MANIFEST_INDEX_NAME, parse_manifest_hmac_key,
        verify_backup_manifest_index, verify_backup_record_against_b2,
    )

_BACKUP_NAME = re.compile(
    r"^binance_publisher_production-(?P<timestamp>\d{8}T\d{6}Z)\.dump\.age$"
)
_BACKUP_PREFIX = "binance_publisher_production-"


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("backup object has no modification timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("backup object modification timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _snapshot_from_name(name: str) -> datetime:
    match = _BACKUP_NAME.fullmatch(name)
    if match is None:
        raise ValueError("encrypted production backup has an invalid archive filename")
    return datetime.strptime(match.group("timestamp"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def evaluate_rpo_coverage(
    items: list[dict[str, Any]],
    *,
    manifest_index_json: str,
    manifest_hmac_key: str,
    expected_database: str,
    expected_host: str,
    now: datetime | None = None,
    window_hours: int = 24,
    max_gap_hours: float = 1,
    allowed_clock_skew_seconds: int = 300,
) -> dict[str, Any]:
    """Prove RPO from one HMAC-authenticated index bound to B2 object hashes/sizes.

    The index is a single signed object, avoiding a separate B2 GET for every
    archive on each monitor run. Filenames are candidate selectors only; the
    HMAC-authenticated index timestamp and B2 SHA-1/size establish evidence.
    """
    if window_hours <= 0 or max_gap_hours <= 0 or allowed_clock_skew_seconds < 0:
        raise ValueError("RPO window, maximum gap and clock-skew allowance must be valid")
    parse_manifest_hmac_key(manifest_hmac_key)
    if not expected_database or not expected_host:
        raise ValueError("expected production database and host are required for manifest verification")
    payload = verify_backup_manifest_index(
        manifest_json=manifest_index_json,
        hmac_key=manifest_hmac_key,
        expected_database=expected_database,
        expected_host=expected_host,
    )
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    window_start = current - timedelta(hours=window_hours)
    max_gap_seconds = int(max_gap_hours * 3600)
    candidate_start = window_start - timedelta(seconds=max_gap_seconds + allowed_clock_skew_seconds)

    inventory_by_name: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("IsDir"):
            continue
        name = item.get("Name") or item.get("Path")
        if not isinstance(name, str) or not name.startswith(_BACKUP_PREFIX) or not name.endswith(".dump.age"):
            continue
        name_snapshot = _snapshot_from_name(name)
        if name_snapshot > current + timedelta(seconds=allowed_clock_skew_seconds):
            raise ValueError("backup snapshot timestamp is in the future")
        if name_snapshot >= candidate_start:
            if name in inventory_by_name:
                raise ValueError("duplicate B2 backup archive names are not allowed")
            inventory_by_name[name] = item

    records_by_name = {record["archive_name"]: record for record in payload["backups"]}
    candidates: list[dict[str, Any]] = []
    for record in payload["backups"]:
        name = record["archive_name"]
        snapshot = _snapshot_from_name(name)
        if snapshot > current + timedelta(seconds=allowed_clock_skew_seconds):
            raise ValueError("authenticated backup snapshot timestamp is in the future")
        if snapshot < candidate_start:
            continue
        item = inventory_by_name.get(name)
        if item is None:
            raise ValueError(f"authenticated backup index references a missing B2 archive: {name}")
        hashes = item.get("Hashes")
        archive_sha1 = hashes.get("SHA-1") if isinstance(hashes, dict) else None
        size = item.get("Size")
        # B2 omits whole-object SHA-1 metadata for large-file versions. The
        # signed manifest digest was computed from a downloaded read-back and
        # is bound to this immutable file ID and size. When B2 metadata exists,
        # verify it; when absent, retain the signed digest and version binding.
        if archive_sha1 is not None and (
            not isinstance(archive_sha1, str)
            or not re.fullmatch(r"[0-9a-fA-F]{40}", archive_sha1)
        ):
            raise ValueError(f"B2 archive SHA-1 metadata is invalid for {name}")
        if not isinstance(item.get("ID"), str) or not item["ID"].strip():
            raise ValueError(f"B2 immutable file ID is unavailable for {name}")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError(f"B2 archive size is invalid for {name}")
        verified_snapshot = verify_backup_record_against_b2(
            record=record,
            archive_name=name,
            archive_sha1=archive_sha1,
            archive_size_bytes=size,
            archive_file_id=item.get("ID", ""),
        )
        candidates.append({"snapshot": verified_snapshot, "name": name, "modified_at": item.get("ModTime")})

    for name in inventory_by_name:
        if name not in records_by_name:
            raise ValueError(f"B2 backup archive has no authenticated index record: {name}")
    if not candidates:
        raise ValueError("no authenticated encrypted production backups available to prove RPO coverage")
    candidates.sort(key=lambda entry: (entry["snapshot"], entry["name"]))
    snapshots = [entry["snapshot"] for entry in candidates]
    if len(snapshots) != len(set(snapshots)):
        raise ValueError("duplicate authenticated backup snapshot timestamps are not allowed")

    before_window = [entry for entry in candidates if entry["snapshot"] <= window_start]
    if not before_window:
        raise ValueError("cannot prove full RPO window: no authenticated backup anchor exists at or before the window start")
    anchor = before_window[-1]
    anchor_age = (window_start - anchor["snapshot"]).total_seconds()
    if anchor_age > max_gap_seconds:
        raise ValueError(
            f"cannot prove full RPO window: authenticated backup anchor is {int(anchor_age)}s before the window start "
            f"(maximum allowed gap {max_gap_seconds}s)"
        )

    coverage = [anchor] + [
        entry for entry in candidates if window_start < entry["snapshot"] <= current
    ]
    gaps = [
        (int((right["snapshot"] - left["snapshot"]).total_seconds()), left, right)
        for left, right in zip(coverage, coverage[1:])
    ]
    if gaps:
        largest_gap, left, right = max(gaps, key=lambda entry: entry[0])
        if largest_gap > max_gap_seconds:
            raise ValueError(
                f"backup RPO gap exceeded ({largest_gap}s > {max_gap_seconds}s) "
                f"between {left['name']} and {right['name']}"
            )
    else:
        largest_gap = 0

    trailing_gap = int((current - coverage[-1]["snapshot"]).total_seconds())
    if trailing_gap > max_gap_seconds:
        raise ValueError(
            f"backup RPO trailing gap exceeded ({trailing_gap}s > {max_gap_seconds}s) "
            f"since {coverage[-1]['name']}"
        )
    largest_gap = max(largest_gap, trailing_gap)
    return {
        "window_hours": window_hours,
        "max_gap_seconds": largest_gap,
        "checked_backups": len(coverage),
        "window_start": window_start.isoformat().replace("+00:00", "Z"),
        "latest_snapshot": coverage[-1]["snapshot"].isoformat().replace("+00:00", "Z"),
        "latest_archive_name": coverage[-1]["name"],
        "latest_b2_modified_at": coverage[-1]["modified_at"],
    }


def evaluate_inventory(
    items: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    max_age_hours: int = 1,
    allowed_clock_skew_seconds: int = 300,
    max_gap_hours: float | None = None,
    rpo_window_hours: int = 24,
    manifest_index_json: str = "",
    manifest_hmac_key: str = "",
    expected_database: str = "",
    expected_host: str = "",
) -> dict[str, Any]:
    """Return the newest backup; production mode measures age from signed snapshot time."""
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

    rpo = None
    if max_gap_hours is not None:
        rpo = evaluate_rpo_coverage(
            items,
            manifest_index_json=manifest_index_json,
            manifest_hmac_key=manifest_hmac_key,
            expected_database=expected_database,
            expected_host=expected_host,
            now=current,
            window_hours=rpo_window_hours,
            max_gap_hours=max_gap_hours,
            allowed_clock_skew_seconds=allowed_clock_skew_seconds,
        )
        name = rpo["latest_archive_name"]
        modified = _parse_timestamp(rpo["latest_b2_modified_at"])
        snapshot = _parse_timestamp(rpo["latest_snapshot"])
        age_seconds = (current - snapshot).total_seconds()
    else:
        modified, name = max(backups, key=lambda entry: entry[0])
        age_seconds = (current - modified).total_seconds()

    if age_seconds < -allowed_clock_skew_seconds:
        raise ValueError("latest verified encrypted production backup has a future snapshot timestamp")
    age_seconds = max(0, int(age_seconds))
    if age_seconds > max_age_hours * 3600:
        raise ValueError(
            f"latest verified encrypted production backup is stale ({age_seconds}s > {max_age_hours}h)"
        )
    result = {
        "name": name,
        "modified_at": modified.isoformat().replace("+00:00", "Z"),
        "age_seconds": age_seconds,
    }
    if rpo is not None:
        result["rpo"] = rpo
    return result


def evaluate_inventory_with_retry(
    fetch_inventory,
    *,
    now: datetime | None = None,
    attempts: int = 5,
    delay_seconds: int = 30,
    sleep=time.sleep,
    max_gap_hours: float | None = None,
    rpo_window_hours: int = 24,
    manifest_index_json: str = "",
    manifest_hmac_key: str = "",
    expected_database: str = "",
    expected_host: str = "",
    fetch_manifest_index=None,
) -> dict[str, Any]:
    """Retry transient inventory/index visibility races; integrity failures are fatal."""
    if attempts < 1 or delay_seconds < 0:
        raise ValueError("retry attempts and delay must be valid")
    for attempt in range(attempts):
        try:
            current_index = fetch_manifest_index() if callable(fetch_manifest_index) else manifest_index_json
            return evaluate_inventory(
                fetch_inventory(),
                now=now,
                max_gap_hours=max_gap_hours,
                rpo_window_hours=rpo_window_hours,
                manifest_index_json=current_index,
                manifest_hmac_key=manifest_hmac_key,
                expected_database=expected_database,
                expected_host=expected_host,
            )
        except ValueError as exc:
            transient = (
                "latest verified encrypted production backup is stale" in str(exc)
                or "no encrypted production backups found" in str(exc)
                or "authenticated backup index references a missing B2 archive" in str(exc)
                or "B2 backup archive has no authenticated index record" in str(exc)
            )
            if not transient or attempt == attempts - 1:
                raise
            sleep(delay_seconds)
    raise AssertionError("unreachable freshness retry state")


def _rclone_environment(source: dict[str, str]) -> dict[str, str]:
    """Pass B2 credentials to rclone without exposing the manifest HMAC key."""
    allowed = ("PATH", "HOME", "TMPDIR", "TEMP", "LANG", "LC_ALL", "TZ")
    env = {name: source[name] for name in allowed if name in source}
    env.update(
        RCLONE_CONFIG_B2_TYPE="b2",
        RCLONE_CONFIG_B2_ACCOUNT=source["B2_APPLICATION_KEY_ID"],
        RCLONE_CONFIG_B2_KEY=source["B2_APPLICATION_KEY"],
    )
    return env


def main() -> int:
    bucket = os.environ.get("B2_BUCKET_NAME", "").strip()
    prefix = os.environ.get("B2_PREFIX", "postgres/daily").strip("/")
    account = os.environ.get("B2_APPLICATION_KEY_ID", "")
    key = os.environ.get("B2_APPLICATION_KEY", "")
    manifest_key = os.environ.get("BACKUP_MANIFEST_HMAC_KEY", "")
    expected_database = os.environ.get("BACKUP_EXPECTED_DATABASE", "").strip()
    expected_host = os.environ.get("BACKUP_EXPECTED_HOST", "").strip()
    if not bucket or not prefix or not account or not key or not manifest_key or not expected_database or not expected_host:
        raise SystemExit("B2 credentials, manifest HMAC key and pinned database/host are required")
    parse_manifest_hmac_key(manifest_key)
    remote = f"b2:{bucket}/{prefix}"
    env = _rclone_environment(os.environ)

    def fetch_inventory() -> list[dict[str, Any]]:
        result = subprocess.run(
            ["rclone", "lsjson", remote, "--files-only", "--hash", "--hash-type", "SHA-1"],
            check=True, capture_output=True, text=True, env=env,
        )
        try:
            items = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise SystemExit("B2 inventory returned invalid JSON") from exc
        if not isinstance(items, list):
            raise SystemExit("B2 inventory must be a JSON array")
        return items

    def fetch_manifest_index() -> str:
        result = subprocess.run(
            ["rclone", "cat", f"{remote}/{MANIFEST_INDEX_NAME}"],
            check=True, capture_output=True, text=True, env=env,
        )
        return result.stdout

    status = evaluate_inventory_with_retry(
        fetch_inventory,
        max_gap_hours=1,
        rpo_window_hours=24,
        fetch_manifest_index=fetch_manifest_index,
        manifest_hmac_key=manifest_key,
        expected_database=expected_database,
        expected_host=expected_host,
    )
    age_hours = status["age_seconds"] / 3600
    rpo = status["rpo"]
    print(
        "BACKUP_RPO=PASS "
        f"window_hours={rpo['window_hours']} "
        f"max_gap_seconds={rpo['max_gap_seconds']} "
        f"checked_backups={rpo['checked_backups']}"
    )
    print(
        "BACKUP_FRESHNESS=PASS "
        f"object={status['name']} "
        f"modified_at={status['modified_at']} "
        f"age_hours={age_hours:.2f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
