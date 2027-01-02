"""Independently authenticated per-archive backup receipts and inventory reconciliation."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

if __package__:
    from .backup_manifest import extract_b2_archive_sha1, verify_backup_manifest_index, verify_backup_record_against_b2
else:
    from backup_manifest import extract_b2_archive_sha1, verify_backup_manifest_index, verify_backup_record_against_b2

_ARCHIVE_NAME = re.compile(
    r"^binance_publisher_production-(?P<timestamp>\d{8}T\d{6}Z)\.dump\.age$"
)
_HEX_256 = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RECEIPT_FIELDS = {
    "schema_version", "archive_name", "snapshot_at", "database", "host",
    "archive_size_bytes", "archive_sha256", "b2_file_id",
    "verification_outcome", "verified_at", "retention_days",
}
_SIGNATURE_FIELDS = {"algorithm", "key_id", "value"}
_DOMAIN = b"binance-square-write-to-earn:backup-archive-receipt:v1\x00"
LEGACY_RECEIPT_KEY_ID = "legacy-manifest-v1"


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _json_no_duplicates(raw: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("backup receipt JSON contains duplicate object keys")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs)


def _parse_utc(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"backup receipt {field} must be a UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(f"backup receipt {field} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"backup receipt {field} must be UTC")
    return parsed.astimezone(timezone.utc)


def _snapshot_from_name(name: Any) -> datetime:
    match = _ARCHIVE_NAME.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise ValueError("backup receipt archive name is invalid")
    try:
        return datetime.strptime(match.group("timestamp"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError("backup receipt archive timestamp is invalid") from exc


def _validate_keyring(keyring: Mapping[str, str]) -> dict[str, bytes]:
    if not isinstance(keyring, Mapping) or not keyring:
        raise ValueError("backup receipt signing keyring is required")
    decoded: dict[str, bytes] = {}
    for key_id, value in keyring.items():
        if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
            raise ValueError("backup receipt key ID is invalid")
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            raise ValueError("backup receipt HMAC keys must be 32 bytes encoded as 64 hex characters")
        decoded[key_id] = bytes.fromhex(value)
    return decoded


def parse_receipt_keyring(
    *,
    legacy_hmac_key: str,
    keyring_json: str = "",
    active_key_id: str = "",
    trusted_key_ids: str = "",
) -> tuple[dict[str, str], str, tuple[str, ...]]:
    """Resolve receipt keys, retaining the existing manifest key during rotation.

    The existing BACKUP_MANIFEST_HMAC_KEY remains available as a compatibility
    verification key. A new keyring may add a distinct active key; trusted IDs
    can overlap during rotation and old IDs can be retired only after their
    receipts have expired and been independently reconciled.
    """
    if not isinstance(legacy_hmac_key, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", legacy_hmac_key):
        raise ValueError("legacy backup manifest HMAC key is invalid")
    result = {LEGACY_RECEIPT_KEY_ID: legacy_hmac_key.lower()}
    if keyring_json.strip():
        try:
            supplied = _json_no_duplicates(keyring_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("backup receipt keyring is not valid JSON") from exc
        if not isinstance(supplied, dict):
            raise ValueError("backup receipt keyring must be a JSON object")
        for key_id, value in supplied.items():
            if key_id in result and result[key_id] != value:
                raise ValueError("backup receipt keyring conflicts with the legacy key ID")
            result[key_id] = value
    _validate_keyring(result)
    active = active_key_id.strip() if isinstance(active_key_id, str) else ""
    if not active:
        if keyring_json.strip():
            raise ValueError("active backup receipt key ID is required when a keyring is configured")
        active = LEGACY_RECEIPT_KEY_ID
    if active not in result:
        raise ValueError("active backup receipt key is unavailable")
    if trusted_key_ids.strip():
        trusted = tuple(part.strip() for part in trusted_key_ids.split(",") if part.strip())
    else:
        trusted = (active,)
    if not trusted or len(set(trusted)) != len(trusted):
        raise ValueError("trusted backup receipt key IDs are invalid")
    if active not in trusted:
        raise ValueError("active backup receipt key ID must also be trusted")
    if any(key_id not in result for key_id in trusted):
        raise ValueError("trusted backup receipt key is unavailable")
    return result, active, trusted


def _validate_payload(payload: Mapping[str, Any]) -> tuple[datetime, datetime]:
    if not isinstance(payload, Mapping) or set(payload) != _RECEIPT_FIELDS:
        raise ValueError("backup receipt payload has an invalid shape")
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        raise ValueError("backup receipt schema version is unsupported")
    snapshot = _snapshot_from_name(payload.get("archive_name"))
    snapshot_at = _parse_utc(payload.get("snapshot_at"), "snapshot_at")
    verified_at = _parse_utc(payload.get("verified_at"), "verified_at")
    if snapshot_at.replace(microsecond=0) != snapshot:
        raise ValueError("backup receipt snapshot timestamp does not match archive name")
    if verified_at < snapshot_at:
        raise ValueError("backup receipt verification time precedes the snapshot")
    if not isinstance(payload.get("database"), str) or not payload["database"].strip():
        raise ValueError("backup receipt database identity is required")
    host = payload.get("host")
    if not isinstance(host, str) or not host or host != host.lower():
        raise ValueError("backup receipt host identity must be lowercase")
    size = payload.get("archive_size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError("backup receipt archive size must be a positive integer")
    if not isinstance(payload.get("archive_sha256"), str) or not _HEX_256.fullmatch(payload["archive_sha256"]):
        raise ValueError("backup receipt archive SHA-256 digest is invalid")
    file_id = payload.get("b2_file_id")
    if not isinstance(file_id, str) or not file_id.strip() or len(file_id) > 200:
        raise ValueError("backup receipt B2 file ID is invalid")
    if payload.get("verification_outcome") != "VERIFIED":
        raise ValueError("backup receipt verification outcome is not VERIFIED")
    retention = payload.get("retention_days")
    if not isinstance(retention, int) or isinstance(retention, bool) or not 2 <= retention <= 3650:
        raise ValueError("backup receipt retention days are invalid")
    return snapshot, verified_at


def create_backup_receipt(
    *, archive_name: str, snapshot_at: str, database: str, host: str,
    archive_size_bytes: int, archive_sha256: str, b2_file_id: str,
    verification_outcome: str, verified_at: str, retention_days: int,
    keyring: Mapping[str, str], active_key_id: str,
) -> str:
    """Create a deterministic, domain-separated HMAC-SHA256 receipt."""
    decoded = _validate_keyring(keyring)
    if active_key_id not in decoded:
        raise ValueError("active backup receipt key is unavailable")
    payload = {
        "schema_version": 1,
        "archive_name": archive_name,
        "snapshot_at": snapshot_at,
        "database": database,
        "host": host.lower() if isinstance(host, str) else host,
        "archive_size_bytes": archive_size_bytes,
        "archive_sha256": archive_sha256,
        "b2_file_id": b2_file_id,
        "verification_outcome": verification_outcome,
        "verified_at": verified_at,
        "retention_days": retention_days,
    }
    _validate_payload(payload)
    signature = hmac.new(decoded[active_key_id], _DOMAIN + _canonical_json(payload), hashlib.sha256).hexdigest()
    envelope = {
        "payload": payload,
        "signature": {"algorithm": "hmac-sha256", "key_id": active_key_id, "value": signature},
    }
    return json.dumps(envelope, sort_keys=True, separators=(",", ":")) + "\n"


def verify_backup_receipt(
    *, receipt_json: str, keyring: Mapping[str, str], trusted_key_ids: Iterable[str],
    expected_database: str, expected_host: str, now: datetime | None = None,
    max_clock_skew_seconds: int = 300, expected_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify receipt signature, key trust, pinned target, timestamps and payload."""
    decoded = _validate_keyring(keyring)
    try:
        envelope = _json_no_duplicates(receipt_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("backup receipt is not valid JSON") from exc
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise ValueError("backup receipt envelope has an invalid shape")
    payload, signature = envelope.get("payload"), envelope.get("signature")
    if not isinstance(signature, dict) or set(signature) != _SIGNATURE_FIELDS:
        raise ValueError("backup receipt signature has an invalid shape")
    if signature.get("algorithm") != "hmac-sha256":
        raise ValueError("backup receipt signature algorithm is unsupported")
    key_id, value = signature.get("key_id"), signature.get("value")
    if isinstance(trusted_key_ids, str):
        raise ValueError("trusted backup receipt key IDs must be a sequence")
    trusted = tuple(trusted_key_ids)
    if not trusted or any(not isinstance(item, str) or not _KEY_ID.fullmatch(item) for item in trusted):
        raise ValueError("trusted backup receipt key IDs are invalid")
    if not isinstance(key_id, str) or key_id not in trusted:
        raise ValueError("backup receipt signing key is not trusted")
    if key_id not in decoded:
        raise ValueError("backup receipt signing key is unavailable")
    if not isinstance(value, str) or not _HEX_256.fullmatch(value):
        raise ValueError("backup receipt signature is invalid")
    snapshot, verified_at = _validate_payload(payload)
    expected = hmac.new(decoded[key_id], _DOMAIN + _canonical_json(payload), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(value, expected):
        raise ValueError("backup receipt signature verification failed")
    if payload["database"] != expected_database:
        raise ValueError("backup receipt database does not match the pinned target")
    if payload["host"] != expected_host.lower():
        raise ValueError("backup receipt host does not match the pinned target")
    if not isinstance(max_clock_skew_seconds, int) or isinstance(max_clock_skew_seconds, bool) or max_clock_skew_seconds < 0:
        raise ValueError("backup receipt clock-skew allowance is invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("backup receipt verification clock must be timezone-aware")
    current = current.astimezone(timezone.utc)
    if snapshot > current + timedelta(seconds=max_clock_skew_seconds) or verified_at > current + timedelta(seconds=max_clock_skew_seconds):
        raise ValueError("backup receipt timestamp is in the future")
    if expected_payload is not None and dict(payload) != dict(expected_payload):
        raise ValueError("conflicting authenticated backup receipt already exists")
    return dict(payload)


def reconcile_backup_receipts(
    *, receipt_documents: Iterable[str | tuple[str, str]], archive_objects: Iterable[Mapping[str, Any]],
    keyring: Mapping[str, str], trusted_key_ids: Iterable[str],
    expected_database: str, expected_host: str, now: datetime,
    expected_retention_days: int = 14, receipt_object_names: Iterable[str] = (),
    versioned_archive_object_names: Iterable[str] = (),
    versioned_receipt_object_names: Iterable[str] = (),
    legacy_manifest_json: str = "", legacy_manifest_hmac_key: str = "",
    retention_grace_days: int = 1,
) -> dict[str, Any]:
    """Reconcile signed per-archive receipts against current B2 object versions.

    A B2 version-ID or size mismatch is treated as altered/replaced evidence.
    Old objects still present after the declared retention window are surfaced
    rather than silently accepted. This function does not claim to inspect B2
    bucket lifecycle/Object Lock configuration; that requires the separate
    read-only B2 configuration audit.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("backup reconciliation clock must be timezone-aware")
    if not isinstance(expected_retention_days, int) or isinstance(expected_retention_days, bool) or not 2 <= expected_retention_days <= 3650:
        raise ValueError("expected backup retention is invalid")
    if not isinstance(retention_grace_days, int) or isinstance(retention_grace_days, bool) or not 0 <= retention_grace_days <= 3650:
        raise ValueError("backup retention grace is invalid")
    current = now.astimezone(timezone.utc)
    expiry_days = expected_retention_days + retention_grace_days
    report: dict[str, Any] = {
        "healthy": False,
        "missing_receipts": [],
        "duplicate_receipts": [],
        "orphaned_receipts": [],
        "duplicate_archives": [],
        "altered_archives": [],
        "expired_archives": [],
        "expired_receipts": [],
        "retention_grace_archives": [],
        "retention_grace_receipts": [],
        "versioned_archive_objects": list(versioned_archive_object_names),
        "versioned_receipt_objects": list(versioned_receipt_object_names),
        "retention_mismatches": [],
        "invalid_receipts": [],
        "legacy_index_only": [],
        "orphaned_legacy_records": [],
        "legacy_manifest_error": "",
        "checked_receipts": 0,
        "checked_archives": 0,
        "empty_inventory": False,
    }
    legacy_records: dict[str, dict[str, Any]] = {}
    if legacy_manifest_json:
        try:
            legacy_payload = verify_backup_manifest_index(
                manifest_json=legacy_manifest_json, hmac_key=legacy_manifest_hmac_key,
                expected_database=expected_database, expected_host=expected_host,
            )
            legacy_records = {record["archive_name"]: record for record in legacy_payload["backups"]}
        except (TypeError, ValueError) as exc:
            report["legacy_manifest_error"] = str(exc)
    receipt_names = list(receipt_object_names)
    receipt_archive_names: list[str] = []
    for receipt_name in receipt_names:
        if not isinstance(receipt_name, str) or not receipt_name.endswith(".receipt.json"):
            continue
        archive_name = receipt_name[:-len(".receipt.json")]
        try:
            snapshot = _snapshot_from_name(archive_name)
        except ValueError:
            report["invalid_receipts"].append({"index": -1, "reason": "B2 receipt object name is invalid"})
            continue
        receipt_archive_names.append(archive_name)
        age_limit = snapshot + timedelta(days=expected_retention_days)
        expiry_limit = snapshot + timedelta(days=expiry_days)
        if current > expiry_limit:
            report["expired_receipts"].append(archive_name)
        elif current > age_limit:
            report["retention_grace_receipts"].append(archive_name)
    for name in set(receipt_archive_names):
        if receipt_archive_names.count(name) > 1:
            report["duplicate_receipts"].append(name)

    receipts: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(receipt_documents):
        object_name = None
        document = entry
        if isinstance(entry, tuple) and len(entry) == 2:
            object_name, document = entry
        try:
            payload = verify_backup_receipt(
                receipt_json=document, keyring=keyring, trusted_key_ids=trusted_key_ids,
                expected_database=expected_database, expected_host=expected_host, now=current,
            )
            if object_name is not None and object_name != payload["archive_name"] + ".receipt.json":
                raise ValueError("receipt object name does not match its signed archive identity")
        except (TypeError, ValueError) as exc:
            report["invalid_receipts"].append({"index": index, "reason": str(exc)})
            continue
        report["checked_receipts"] += 1
        name = payload["archive_name"]
        if name in receipts:
            if name not in report["duplicate_receipts"]:
                report["duplicate_receipts"].append(name)
            continue
        receipts[name] = payload
        if payload["retention_days"] != expected_retention_days:
            report["retention_mismatches"].append(name)
        if current > _parse_utc(payload["verified_at"], "verified_at") + timedelta(days=payload["retention_days"] + retention_grace_days):
            report["expired_receipts"].append(name)
    objects: dict[str, Mapping[str, Any]] = {}
    for item in archive_objects:
        if not isinstance(item, Mapping):
            report["invalid_receipts"].append({"index": -1, "reason": "B2 archive inventory item is invalid"})
            continue
        name = item.get("Name")
        if not isinstance(name, str) or not _ARCHIVE_NAME.fullmatch(name):
            continue
        report["checked_archives"] += 1
        if name in objects:
            report["duplicate_archives"].append(name)
            continue
        objects[name] = item
        snapshot = _snapshot_from_name(name)
        age_limit = snapshot + timedelta(days=expected_retention_days)
        expiry_limit = snapshot + timedelta(days=expiry_days)
        if current > expiry_limit:
            report["expired_archives"].append(name)
        elif current > age_limit:
            report["retention_grace_archives"].append(name)
    for name, payload in receipts.items():
        item = objects.get(name)
        if item is None:
            if name not in report["expired_receipts"]:
                report["orphaned_receipts"].append(name)
            continue
        if item.get("ID") != payload["b2_file_id"] or item.get("Size") != payload["archive_size_bytes"]:
            report["altered_archives"].append(name)
        legacy = legacy_records.get(name)
        if legacy is not None:
            try:
                verify_backup_record_against_b2(
                    record=legacy, archive_name=name,
                    archive_sha1=extract_b2_archive_sha1(dict(item)),
                    archive_size_bytes=item.get("Size"), archive_file_id=item.get("ID", ""),
                )
                if (legacy["archive_file_id"] != payload["b2_file_id"]
                    or legacy["archive_size_bytes"] != payload["archive_size_bytes"]
                    or legacy["snapshot_at"] != payload["snapshot_at"]):
                    report["altered_archives"].append(name)
            except (TypeError, ValueError):
                report["altered_archives"].append(name)
    known_receipt_names = set(receipt_archive_names)
    for name, item in objects.items():
        if name in receipts or name in report["expired_archives"]:
            continue
        legacy = legacy_records.get(name)
        if legacy is not None:
            try:
                verify_backup_record_against_b2(
                    record=legacy, archive_name=name,
                    archive_sha1=extract_b2_archive_sha1(dict(item)),
                    archive_size_bytes=item.get("Size"), archive_file_id=item.get("ID", ""),
                )
                report["legacy_index_only"].append(name)
            except (TypeError, ValueError):
                report["altered_archives"].append(name)
        elif name not in known_receipt_names:
            report["missing_receipts"].append(name)
    for name in known_receipt_names:
        if (
            name not in objects
            and name not in report["expired_receipts"]
            and name not in report["orphaned_receipts"]
        ):
            report["orphaned_receipts"].append(name)
    for name in legacy_records:
        if (
            name not in objects
            and current <= _snapshot_from_name(name) + timedelta(days=expiry_days)
        ):
            report["orphaned_legacy_records"].append(name)
    for key in (
        "missing_receipts", "duplicate_receipts", "orphaned_receipts", "duplicate_archives",
        "altered_archives", "expired_archives", "expired_receipts", "retention_grace_archives",
        "retention_grace_receipts", "versioned_archive_objects", "versioned_receipt_objects",
        "retention_mismatches", "invalid_receipts", "legacy_index_only", "orphaned_legacy_records",
    ):
        report[key] = sorted(report[key], key=lambda item: str(item))
    report["empty_inventory"] = report["checked_archives"] == 0
    report["healthy"] = not report["empty_inventory"] and not any(report[key] for key in (
        "missing_receipts", "duplicate_receipts", "orphaned_receipts", "duplicate_archives",
        "altered_archives", "expired_archives", "expired_receipts", "versioned_archive_objects",
        "versioned_receipt_objects", "retention_mismatches", "invalid_receipts",
        "orphaned_legacy_records",
    ))
    return report
