"""Authenticated rolling index binding backup snapshots to B2 object bytes."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

_ARCHIVE_NAME = re.compile(
    r"^binance_publisher_production-(?P<timestamp>\d{8}T\d{6}Z)\.dump\.age$"
)
_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_INDEX_KEYS = {"schema_version", "database", "host", "updated_at", "backups"}
_RECORD_KEYS = {"archive_name", "snapshot_at", "archive_sha1", "archive_size_bytes", "archive_file_id"}
MANIFEST_INDEX_NAME = "backup-rpo-manifest.json"


def parse_manifest_hmac_key(value: str) -> bytes:
    """Decode the independent 256-bit HMAC key from a 64-character hex secret."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("backup manifest HMAC key must be exactly 32 bytes encoded as 64 hex characters")
    return bytes.fromhex(value)


def extract_b2_archive_sha1(item: dict[str, Any]) -> str | None:
    """Return optional SHA-1 only when B2 hash metadata has a valid shape.

    Large-file uploads may omit the SHA-1 key entirely. A missing Hashes
    object, non-object Hashes value, explicit null digest, or malformed digest
    is not equivalent to an omitted SHA-1 and must fail closed.
    """
    if not isinstance(item, dict):
        raise ValueError("B2 hash metadata is invalid")
    hashes = item.get("Hashes")
    if not isinstance(hashes, dict):
        raise ValueError("B2 hash metadata is invalid")
    if "SHA-1" not in hashes:
        return None
    digest = hashes["SHA-1"]
    if not isinstance(digest, str) or not _SHA1.fullmatch(digest.lower()):
        raise ValueError("B2 hash metadata is invalid")
    return digest.lower()


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _snapshot_from_archive_name(name: str) -> datetime:
    match = _ARCHIVE_NAME.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise ValueError("backup manifest archive name is invalid")
    return datetime.strptime(match.group("timestamp"), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _validate_record(record: dict[str, Any]) -> datetime:
    if not isinstance(record, dict) or set(record) != _RECORD_KEYS:
        raise ValueError("backup manifest record has an invalid shape")
    name = record.get("archive_name")
    snapshot = _snapshot_from_archive_name(name)
    timestamp = record.get("snapshot_at")
    if not isinstance(timestamp, str) or not timestamp.endswith("Z"):
        raise ValueError("backup manifest snapshot timestamp must be UTC")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("backup manifest snapshot timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.astimezone(timezone.utc).replace(microsecond=0) != snapshot:
        raise ValueError("snapshot timestamp does not match archive name")
    digest = record.get("archive_sha1")
    if not isinstance(digest, str) or not _SHA1.fullmatch(digest):
        raise ValueError("backup archive SHA-1 must be a 40-character lowercase hexadecimal digest")
    size = record.get("archive_size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError("backup archive size must be a positive integer")
    file_id = record.get("archive_file_id")
    if not isinstance(file_id, str) or not file_id.strip() or len(file_id) > 200:
        raise ValueError("backup archive B2 file ID is invalid")
    return snapshot


def create_backup_manifest_index(
    *,
    backups: list[dict[str, Any]],
    updated_at: datetime,
    database: str,
    host: str,
    hmac_key: str,
) -> str:
    """Create a canonical HMAC-SHA256 index of archive metadata records."""
    key = parse_manifest_hmac_key(hmac_key)
    if not isinstance(updated_at, datetime) or updated_at.tzinfo is None:
        raise ValueError("manifest index update timestamp must be timezone-aware")
    if not isinstance(database, str) or not database.strip() or not isinstance(host, str) or not host.strip():
        raise ValueError("manifest index database and host identities are required")
    if not isinstance(backups, list):
        raise ValueError("manifest index backups must be a list")
    normalized = sorted(backups, key=lambda item: item.get("snapshot_at", "") if isinstance(item, dict) else "")
    seen_names: set[str] = set()
    seen_snapshots: set[datetime] = set()
    for record in normalized:
        snapshot = _validate_record(record)
        if record["archive_name"] in seen_names or snapshot in seen_snapshots:
            raise ValueError("duplicate backup archive names or snapshot timestamps are not allowed")
        seen_names.add(record["archive_name"])
        seen_snapshots.add(snapshot)
    payload = {
        "schema_version": 2,
        "database": database,
        "host": host.lower(),
        "updated_at": updated_at.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "backups": normalized,
    }
    signature = hmac.new(key, _canonical_json(payload), hashlib.sha256).hexdigest()
    return json.dumps({"payload": payload, "hmac_sha256": signature}, sort_keys=True, separators=(",", ":")) + "\n"


def verify_backup_manifest_index(
    *,
    manifest_json: str,
    hmac_key: str,
    expected_database: str,
    expected_host: str,
) -> dict[str, Any]:
    """Verify index signature, target identity, record schema and timestamp/name binding."""
    key = parse_manifest_hmac_key(hmac_key)
    try:
        envelope = json.loads(manifest_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("backup manifest index is not valid JSON") from exc
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "hmac_sha256"}:
        raise ValueError("backup manifest index envelope has an invalid shape")
    payload = envelope.get("payload")
    signature = envelope.get("hmac_sha256")
    if not isinstance(payload, dict) or set(payload) != _INDEX_KEYS:
        raise ValueError("backup manifest index payload has an invalid shape")
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        raise ValueError("backup manifest index HMAC signature is invalid")
    expected = hmac.new(key, _canonical_json(payload), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("backup manifest index HMAC verification failed")
    if payload.get("schema_version") != 2:
        raise ValueError("backup manifest index schema version is unsupported")
    if payload.get("database") != expected_database:
        raise ValueError("database does not match signed backup manifest index")
    if payload.get("host") != expected_host.lower():
        raise ValueError("host does not match signed backup manifest index")
    if not isinstance(payload.get("updated_at"), str) or not payload["updated_at"].endswith("Z"):
        raise ValueError("backup manifest index update timestamp must be UTC")
    try:
        datetime.fromisoformat(payload["updated_at"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("backup manifest index update timestamp is invalid") from exc
    backups = payload.get("backups")
    if not isinstance(backups, list):
        raise ValueError("backup manifest index backups must be a list")
    seen_names: set[str] = set()
    seen_snapshots: set[datetime] = set()
    for record in backups:
        snapshot = _validate_record(record)
        if record["archive_name"] in seen_names or snapshot in seen_snapshots:
            raise ValueError("duplicate backup archive names or snapshot timestamps are not allowed")
        seen_names.add(record["archive_name"])
        seen_snapshots.add(snapshot)
    return payload


def append_backup_manifest_index(
    *,
    existing_manifest_json: str | None,
    new_record: dict[str, Any],
    updated_at: datetime,
    database: str,
    host: str,
    hmac_key: str,
    retention_days: int = 15,
) -> str:
    """Verify and append one record, retaining a bounded signed history."""
    if retention_days < 2:
        raise ValueError("manifest index retention must cover the RPO window")
    if not isinstance(updated_at, datetime) or updated_at.tzinfo is None:
        raise ValueError("manifest index update timestamp must be timezone-aware")
    now = updated_at.astimezone(timezone.utc)
    new_snapshot = _validate_record(new_record)
    if new_snapshot > now + timedelta(minutes=5):
        raise ValueError("new backup snapshot timestamp is in the future")
    records: list[dict[str, Any]] = []
    if existing_manifest_json is not None:
        payload = verify_backup_manifest_index(
            manifest_json=existing_manifest_json,
            hmac_key=hmac_key,
            expected_database=database,
            expected_host=host,
        )
        records = list(payload["backups"])
        if any(_validate_record(record) > now + timedelta(minutes=5) for record in records):
            raise ValueError("existing backup manifest index contains a future snapshot")
    by_name = {record["archive_name"]: record for record in records}
    existing = by_name.get(new_record["archive_name"])
    if existing is not None and existing != new_record:
        raise ValueError("existing backup archive name has conflicting authenticated metadata")
    if existing is None:
        records.append(new_record)
    cutoff = now - timedelta(days=retention_days)
    records = [record for record in records if _validate_record(record) >= cutoff]
    return create_backup_manifest_index(
        backups=records,
        updated_at=now,
        database=database,
        host=host,
        hmac_key=hmac_key,
    )


def verify_backup_record_against_b2(
    *,
    record: dict[str, Any],
    archive_name: str,
    archive_sha1: str | None,
    archive_size_bytes: int,
    archive_file_id: str,
) -> datetime:
    """Bind a signed read-back hash to an immutable B2 version.

    B2 does not expose whole-object SHA-1 metadata for every large-file upload.
    The HMAC-authenticated record contains the SHA-1 computed from an independent
    download/read-back at upload time; the immutable B2 file ID and size bind that
    verified digest to the exact stored version. If B2 does expose SHA-1 metadata,
    it must still match the signed digest.
    """
    snapshot = _validate_record(record)
    if record.get("archive_name") != archive_name:
        raise ValueError("archive name does not match authenticated backup index")
    if record.get("archive_file_id") != archive_file_id:
        raise ValueError("B2 file ID does not match authenticated backup index")
    if archive_sha1 is not None:
        if not isinstance(archive_sha1, str) or not _SHA1.fullmatch(archive_sha1.lower()):
            raise ValueError("B2 archive SHA-1 metadata is invalid")
        if record.get("archive_sha1") != archive_sha1.lower():
            raise ValueError("archive SHA-1 does not match authenticated backup index")
    if record.get("archive_size_bytes") != archive_size_bytes:
        raise ValueError("archive size does not match authenticated backup index")
    return snapshot
