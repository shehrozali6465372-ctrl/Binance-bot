"""Read-only reconciliation of per-archive HMAC receipts and B2 object versions."""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any

if __package__:
    from .backup_receipts import parse_receipt_keyring, reconcile_backup_receipts
else:
    from backup_receipts import parse_receipt_keyring, reconcile_backup_receipts

_ARCHIVE_NAME = re.compile(r"^binance_publisher_production-\d{8}T\d{6}Z\.dump\.age$")
_ARCHIVE_VERSION_NAME = re.compile(
    r"^(?P<base>binance_publisher_production-\d{8}T\d{6}Z\.dump)-v(?P<version>\d{4}-\d{2}-\d{2}-\d{6}-\d{3})\.age$"
)
_RECEIPT_VERSION_NAME = re.compile(
    r"^(?P<base>binance_publisher_production-\d{8}T\d{6}Z\.dump\.age\.receipt)-v(?P<version>\d{4}-\d{2}-\d{2}-\d{6}-\d{3})\.json$"
)
_RECEIPT_SUFFIX = ".receipt.json"


def _base_env(source: dict[str, str]) -> dict[str, str]:
    allowed = ("PATH", "HOME", "TMPDIR", "TEMP", "LANG", "LC_ALL", "TZ")
    env = {name: source[name] for name in allowed if name in source}
    env.update(
        RCLONE_CONFIG_B2_TYPE="b2",
        RCLONE_CONFIG_B2_ACCOUNT=source["B2_RECEIPT_VERIFY_APPLICATION_KEY_ID"],
        RCLONE_CONFIG_B2_KEY=source["B2_RECEIPT_VERIFY_APPLICATION_KEY"],
        RCLONE_B2_VERSIONS="true",
    )
    return env


def reconcile_b2_prefix(
    *, remote: str, rclone_env: dict[str, str], keyring: dict[str, str],
    trusted_key_ids: tuple[str, ...], expected_database: str, expected_host: str,
    legacy_manifest_hmac_key: str = "", now: datetime | None = None,
    expected_retention_days: int = 14,
) -> dict[str, Any]:
    """List all B2 versions and verify each in-retention receipt against its archive."""
    if (
        not isinstance(expected_retention_days, int)
        or isinstance(expected_retention_days, bool)
        or not 2 <= expected_retention_days <= 3650
    ):
        raise ValueError("expected backup retention is invalid")
    inventory_result = subprocess.run(
        ["rclone", "lsjson", remote, "--files-only", "--hash", "--hash-type", "SHA-1", "--no-modtime", "--no-mimetype", "--b2-versions"],
        check=True, env=rclone_env, capture_output=True, text=True,
    )
    try:
        inventory = json.loads(inventory_result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("B2 receipt reconciliation inventory is invalid JSON") from exc
    if not isinstance(inventory, list):
        raise ValueError("B2 receipt reconciliation inventory must be a JSON array")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("B2 receipt reconciliation clock must be timezone-aware")
    current = current.astimezone(timezone.utc)
    cutoff = current - timedelta(days=expected_retention_days)
    archive_objects: list[dict[str, Any]] = []
    receipt_names: list[str] = []
    versioned_archive_names: list[str] = []
    versioned_receipt_names: list[str] = []
    for item in inventory:
        if not isinstance(item, dict) or item.get("IsDir"):
            continue
        name = item.get("Name") or item.get("Path")
        if not isinstance(name, str):
            continue
        if _ARCHIVE_NAME.fullmatch(name):
            archive_objects.append(item)
        elif _ARCHIVE_VERSION_NAME.fullmatch(name):
            versioned_archive_names.append(name)
        elif name.endswith(_RECEIPT_SUFFIX):
            receipt_names.append(name)
        elif _RECEIPT_VERSION_NAME.fullmatch(name):
            versioned_receipt_names.append(name)

    # Download only current receipt objects inside the declared retention window.
    # Historical versions remain visible as duplicate names from the version-aware
    # inventory and make reconciliation fail closed; no version is rewritten.
    receipt_documents: list[tuple[str, str]] = []
    seen: set[str] = set()
    for receipt_name in receipt_names:
        archive_name = receipt_name[:-len(_RECEIPT_SUFFIX)]
        match = _ARCHIVE_NAME.fullmatch(archive_name)
        if match is None or receipt_name in seen:
            continue
        seen.add(receipt_name)
        snapshot = datetime.strptime(match.group(0).split("-")[-1].removesuffix(".dump.age"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if snapshot < cutoff:
            continue
        try:
            result = subprocess.run(
                ["rclone", "cat", f"{remote}/{receipt_name}"],
                check=True, env=rclone_env, capture_output=True, text=True,
            )
        except Exception as exc:
            raise ValueError(f"B2 receipt read failed (error_type={type(exc).__name__})") from None
        receipt_documents.append((receipt_name, result.stdout))

    manifest_name = "backup-rpo-manifest.json"
    manifest_json = ""
    if any((item.get("Name") or item.get("Path")) == manifest_name for item in inventory if isinstance(item, dict)):
        try:
            manifest_result = subprocess.run(
                ["rclone", "cat", f"{remote}/{manifest_name}"],
                check=True, env=rclone_env, capture_output=True, text=True,
            )
        except Exception as exc:
            raise ValueError(f"legacy backup manifest read failed (error_type={type(exc).__name__})") from None
        manifest_json = manifest_result.stdout

    return reconcile_backup_receipts(
        receipt_documents=receipt_documents,
        archive_objects=archive_objects,
        receipt_object_names=receipt_names,
        versioned_archive_object_names=versioned_archive_names,
        versioned_receipt_object_names=versioned_receipt_names,
        legacy_manifest_json=manifest_json,
        legacy_manifest_hmac_key=legacy_manifest_hmac_key,
        keyring=keyring,
        trusted_key_ids=trusted_key_ids,
        expected_database=expected_database,
        expected_host=expected_host,
        now=current,
        expected_retention_days=expected_retention_days,
        retention_grace_days=1,
    )


def main() -> int:
    source = dict(os.environ)
    bucket = source.get("B2_BUCKET_NAME", "").strip()
    prefix = source.get("B2_PREFIX", "postgres/daily").strip("/")
    account = source.get("B2_RECEIPT_VERIFY_APPLICATION_KEY_ID", "")
    key = source.get("B2_RECEIPT_VERIFY_APPLICATION_KEY", "")
    legacy_key = source.get("BACKUP_MANIFEST_HMAC_KEY", "")
    expected_database = source.get("BACKUP_EXPECTED_DATABASE", "").strip()
    expected_host = source.get("BACKUP_EXPECTED_HOST", "").strip()
    if not all((bucket, prefix, account, key, legacy_key, expected_database, expected_host)):
        raise SystemExit("read-only B2 receipt credentials, signing key and pinned database/host are required")
    keyring, _active_key_id, trusted = parse_receipt_keyring(
        legacy_hmac_key=legacy_key,
        keyring_json=source.get("BACKUP_RECEIPT_HMAC_KEYRING_JSON", ""),
        active_key_id=source.get("BACKUP_RECEIPT_ACTIVE_KEY_ID", ""),
        trusted_key_ids=source.get("BACKUP_RECEIPT_TRUSTED_KEY_IDS", ""),
    )
    report = reconcile_b2_prefix(
        remote=f"b2:{bucket}/{prefix}",
        rclone_env=_base_env(source),
        keyring=keyring,
        trusted_key_ids=trusted,
        expected_database=expected_database,
        expected_host=expected_host,
        legacy_manifest_hmac_key=legacy_key,
        expected_retention_days=int(source.get("BACKUP_RECEIPT_RETENTION_DAYS", "14")),
    )
    print(
        "BACKUP_RECEIPT_RECONCILIATION=" + ("PASS" if report["healthy"] else "FAIL") + " "
        f"checked_receipts={report['checked_receipts']} checked_archives={report['checked_archives']}"
    )
    for field in (
        "missing_receipts", "duplicate_receipts", "orphaned_receipts", "duplicate_archives",
        "altered_archives", "expired_archives", "expired_receipts", "retention_mismatches",
        "invalid_receipts", "orphaned_legacy_records", "versioned_archive_objects",
        "versioned_receipt_objects",
    ):
        if report[field]:
            print(f"BACKUP_RECEIPT_{field.upper()} count={len(report[field])} items={report[field]}")
    if report["empty_inventory"]:
        print("BACKUP_RECEIPT_EMPTY_INVENTORY=FAIL")
    if report["retention_grace_archives"] or report["retention_grace_receipts"]:
        print(
            "BACKUP_RECEIPT_RETENTION_GRACE "
            f"archives={len(report['retention_grace_archives'])} "
            f"receipts={len(report['retention_grace_receipts'])}"
        )
    if report["legacy_index_only"]:
        print(f"BACKUP_RECEIPT_LEGACY_INDEX_ONLY count={len(report['legacy_index_only'])}")
    if report["legacy_manifest_error"]:
        print("BACKUP_RECEIPT_LEGACY_MANIFEST_WARNING=INVALID; receipt-backed objects remain independently checked")
    return 0 if report["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
