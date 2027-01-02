"""Create an encrypted, target-pinned PostgreSQL logical backup in Backblaze B2."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import timedelta
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

if __package__:
    from .backup_manifest import (
        MANIFEST_INDEX_NAME, append_backup_manifest_index, extract_b2_archive_sha1, parse_manifest_hmac_key,
        verify_backup_manifest_index, verify_backup_record_against_b2,
    )
    from .backup_receipts import create_backup_receipt, parse_receipt_keyring
else:
    from backup_manifest import (
        MANIFEST_INDEX_NAME, append_backup_manifest_index, extract_b2_archive_sha1, parse_manifest_hmac_key,
        verify_backup_manifest_index, verify_backup_record_against_b2,
    )
    from backup_receipts import create_backup_receipt, parse_receipt_keyring


@dataclass(frozen=True)
class BackupConfig:
    dsn: str
    expected_database: str
    expected_host: str
    expected_role: str
    bucket: str
    prefix: str
    age_recipient: str
    b2_account: str
    b2_key: str
    manifest_hmac_key: str = ""
    receipt_hmac_keyring_json: str = ""
    receipt_active_key_id: str = ""
    receipt_trusted_key_ids: str = ""


@dataclass(frozen=True)
class BackupRunResult:
    filename: str
    slot_date: str
    uploaded: bool


def config_from_env(env: dict[str, str] | None = None) -> BackupConfig:
    source = os.environ if env is None else env
    return BackupConfig(
        dsn=source.get("BACKUP_POSTGRES_DSN", ""),
        expected_database=source.get("BACKUP_EXPECTED_DATABASE", ""),
        expected_host=source.get("BACKUP_EXPECTED_HOST", ""),
        expected_role=source.get("BACKUP_EXPECTED_ROLE", ""),
        bucket=source.get("B2_BUCKET_NAME", ""),
        prefix=source.get("B2_PREFIX", "postgres/daily"),
        age_recipient=source.get("BACKUP_AGE_RECIPIENT", ""),
        b2_account=source.get("B2_APPLICATION_KEY_ID", ""),
        b2_key=source.get("B2_APPLICATION_KEY", ""),
        manifest_hmac_key=source.get("BACKUP_MANIFEST_HMAC_KEY", ""),
        receipt_hmac_keyring_json=source.get("BACKUP_RECEIPT_HMAC_KEYRING_JSON", ""),
        receipt_active_key_id=source.get("BACKUP_RECEIPT_ACTIVE_KEY_ID", ""),
        receipt_trusted_key_ids=source.get("BACKUP_RECEIPT_TRUSTED_KEY_IDS", ""),
    )


def validate_config(cfg: BackupConfig) -> None:
    parsed = urlparse(cfg.dsn)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise ValueError("BACKUP_POSTGRES_DSN must be a PostgreSQL URI")
    if not parsed.username or parsed.password is None:
        raise ValueError("BACKUP_POSTGRES_DSN must include the dedicated role credentials")
    if not cfg.expected_database or unquote(parsed.path.lstrip("/")) != cfg.expected_database:
        raise ValueError("database does not match BACKUP_EXPECTED_DATABASE")
    if not cfg.expected_host or parsed.hostname.lower() != cfg.expected_host.lower():
        raise ValueError("host does not match BACKUP_EXPECTED_HOST")
    if unquote(parsed.username or "") != cfg.expected_role or cfg.expected_role != "binance_backup_reader":
        raise ValueError("role must be the dedicated binance_backup_reader")
    query = parse_qs(parsed.query)
    if query.get("sslmode", [""])[0] != "verify-full":
        raise ValueError("BACKUP_POSTGRES_DSN must enforce sslmode=verify-full")
    if query.get("channel_binding", [""])[0] != "require":
        raise ValueError("BACKUP_POSTGRES_DSN must enforce channel_binding=require")
    if not cfg.bucket or not isinstance(cfg.prefix, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]*(?:/[A-Za-z0-9][A-Za-z0-9_-]*)*",
        cfg.prefix,
    ):
        raise ValueError("B2 bucket and safe relative prefix are required")
    if not cfg.age_recipient.startswith("age1") or len(cfg.age_recipient) < 20:
        raise ValueError("BACKUP_AGE_RECIPIENT must be an age public recipient")
    if not cfg.b2_account or not cfg.b2_key:
        raise ValueError("bucket-scoped B2 application credentials are required")
    parse_manifest_hmac_key(cfg.manifest_hmac_key)
    parse_receipt_keyring(
        legacy_hmac_key=cfg.manifest_hmac_key,
        keyring_json=cfg.receipt_hmac_keyring_json,
        active_key_id=cfg.receipt_active_key_id,
        trusted_key_ids=cfg.receipt_trusted_key_ids,
    )


def _pgpass_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:").replace("*", "\\*")


def _write_pgpass(cfg: BackupConfig, path: Path) -> dict[str, str]:
    parsed = urlparse(cfg.dsn)
    password = unquote(parsed.password or "")
    port = parsed.port or 5432
    line = ":".join((
        _pgpass_escape(parsed.hostname or ""),
        str(port),
        _pgpass_escape(unquote(parsed.path.lstrip("/"))),
        _pgpass_escape(unquote(parsed.username or "")),
        _pgpass_escape(password),
    )) + "\n"
    path.write_text(line, encoding="utf-8")
    os.chmod(path, 0o600)
    query = parse_qs(parsed.query)
    return {
        "PGHOST": parsed.hostname or "",
        "PGPORT": str(port),
        "PGDATABASE": unquote(parsed.path.lstrip("/")),
        "PGUSER": unquote(parsed.username or ""),
        "PGPASSFILE": str(path),
        "PGSSLMODE": "verify-full",
        "PGCHANNELBINDING": "require",
        "PGSSLROOTCERT": query.get("sslrootcert", ["/etc/ssl/certs/ca-certificates.crt"])[0],
    }



def _base_command_env() -> dict[str, str]:
    """Pass only non-secret runtime variables to backup child processes."""
    allowed = ("PATH", "HOME", "TMPDIR", "TEMP", "LANG", "LC_ALL", "TZ")
    return {key: os.environ[key] for key in allowed if key in os.environ}


def backup_role_check_sql() -> str:
    """Return a server-side proof of the backup role's effective read-only boundary."""
    return """
    SELECT json_build_object(
        'current_user', current_user,
        'current_database', current_database(),
        'transaction_read_only', current_setting('transaction_read_only'),
        'rolcanlogin', role.rolcanlogin,
        'rolsuper', role.rolsuper,
        'rolcreatedb', role.rolcreatedb,
        'rolcreaterole', role.rolcreaterole,
        'rolreplication', role.rolreplication,
        'rolbypassrls', role.rolbypassrls,
        'database_create', has_database_privilege(current_user, current_database(), 'CREATE'),
        'schema_create', EXISTS (
            SELECT 1 FROM pg_namespace namespace
            WHERE namespace.nspname !~ '^pg_'
              AND namespace.nspname <> 'information_schema'
              AND has_schema_privilege(current_user, namespace.oid, 'CREATE')
        ),
        'data_write', EXISTS (
            SELECT 1 FROM pg_class relation
            JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname !~ '^pg_'
              AND namespace.nspname <> 'information_schema'
              AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND (
                has_any_column_privilege(current_user, relation.oid, 'INSERT') OR
                has_any_column_privilege(current_user, relation.oid, 'UPDATE') OR
                has_table_privilege(current_user, relation.oid, 'DELETE') OR
                has_table_privilege(current_user, relation.oid, 'TRUNCATE') OR
                has_table_privilege(current_user, relation.oid, 'TRIGGER')
              )
        ) OR EXISTS (
            SELECT 1 FROM pg_class sequence
            JOIN pg_namespace namespace ON namespace.oid = sequence.relnamespace
            WHERE sequence.relkind = 'S'
              AND namespace.nspname !~ '^pg_'
              AND namespace.nspname <> 'information_schema'
              AND (
                has_sequence_privilege(current_user, sequence.oid, 'USAGE') OR
                has_sequence_privilege(current_user, sequence.oid, 'UPDATE')
              )
        ) OR EXISTS (
            SELECT 1 FROM pg_largeobject_metadata large_object
            WHERE pg_has_role(current_user, large_object.lomowner, 'USAGE')
               OR EXISTS (
                    SELECT 1 FROM aclexplode(large_object.lomacl) acl
                    WHERE acl.privilege_type = 'UPDATE'
                      AND CASE
                          WHEN acl.grantee = 0 THEN true
                          ELSE pg_has_role(current_user, acl.grantee, 'USAGE')
                      END
               )
        ),
        'role_memberships', COALESCE((
            SELECT json_agg(granted.rolname)
            FROM pg_auth_members membership
            JOIN pg_roles granted ON granted.oid = membership.roleid
            WHERE membership.member = role.oid
        ), '[]'::json)
    )::text
    FROM pg_roles role
    WHERE role.rolname = current_user
    """


def _safe_psql_error_detail(exc: BaseException) -> str:
    detail = getattr(exc, "stderr", None) or getattr(exc, "output", None)
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", errors="replace")
    if not detail:
        return f"psql preflight exited without diagnostic output ({type(exc).__name__})"
    detail = str(detail)
    detail = re.sub(r"(?i)postgres(?:ql)?://[^\s\"'<>]+", "[REDACTED_DSN]", detail)
    detail = re.sub(
        r"(?i)(password|token|secret|credential|pgpassword|backup_postgres_dsn)\s*([:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        detail,
    )
    return " ".join(detail.split())[:500]


def _is_transient_psql_error(exc: BaseException) -> bool:
    if isinstance(exc, subprocess.TimeoutExpired):
        return True
    if isinstance(exc, OSError):
        return getattr(exc, "errno", None) in {
            errno.ETIMEDOUT, errno.ECONNRESET, errno.ECONNREFUSED,
            errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EPIPE,
        }
    detail = _safe_psql_error_detail(exc).lower()
    return any(marker in detail for marker in (
        "could not translate host name",
        "temporary failure in name resolution",
        "connection timed out",
        "timeout expired",
        "connection refused",
        "could not connect to server",
        "server closed the connection unexpectedly",
        "connection reset by peer",
        "ssl syscall error",
        "no route to host",
        "could not receive data from server",
        "connection to server was lost",
    ))


def _validate_live_backup_role(cfg: BackupConfig, pg_env: dict[str, str]) -> None:
    """Prove the connected PostgreSQL identity is the approved read-only role."""
    query = backup_role_check_sql()
    result = None
    for attempt in range(1, 4):
        try:
            result = subprocess.run(
                ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-c", query],
                check=True,
                env=pg_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            if attempt < 3 and _is_transient_psql_error(exc):
                time.sleep(attempt)
                continue
            raise ValueError(
                f"live database role preflight query failed: {_safe_psql_error_detail(exc)}"
            ) from None
    if result is None:
        raise ValueError("live database role preflight query did not return a result")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("live database role preflight returned an invalid identity record")
    try:
        identity = json.loads(lines[0])
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("live database role preflight returned invalid JSON") from exc
    memberships = identity.get("role_memberships")
    allowed_read_only_memberships = {
        "pg_read_all_data", "pg_read_all_settings", "pg_read_all_stats", "pg_monitor"
    }
    safe = (
        identity.get("current_user") == cfg.expected_role
        and identity.get("current_database") == cfg.expected_database
        and identity.get("transaction_read_only") == "on"
        and identity.get("rolcanlogin") is True
        and all(identity.get(flag) is False for flag in (
            "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls",
            "database_create", "schema_create", "data_write",
        ))
        and isinstance(memberships, list)
        and all(isinstance(name, str) and name in allowed_read_only_memberships for name in memberships)
    )
    if not safe:
        raise ValueError("live database role is not an approved read-only backup identity")


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_transient_rclone_error(exc: BaseException) -> bool:
    if isinstance(exc, OSError):
        return getattr(exc, "errno", None) in {
            errno.ETIMEDOUT, errno.ECONNRESET, errno.ECONNREFUSED,
            errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EPIPE,
        }
    if isinstance(exc, subprocess.TimeoutExpired):
        return True
    if isinstance(exc, subprocess.CalledProcessError):
        detail = exc.stderr or exc.output or ""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="ignore")
        lowered = str(detail).lower()
        return any(marker in lowered for marker in (
            "429", "500", "502", "503", "504", "timed out", "timeout",
            "connection reset", "connection refused", "temporary failure",
            "network is unreachable", "unexpected eof", "broken pipe",
        ))
    return False


def _run_rclone_read(
    command: list[str], env: dict[str, str], *, attempts: int = 3,
    base_delay_seconds: float = 0.5, timeout_seconds: int = 120,
    sleep=time.sleep, jitter=random.uniform,
):
    """Retry only read-only B2 operations with bounded exponential backoff+jitter."""
    if attempts < 1 or base_delay_seconds < 0 or timeout_seconds <= 0:
        raise ValueError("B2 read retry policy is invalid")
    for attempt in range(attempts):
        try:
            return subprocess.run(
                command, check=True, env=env, capture_output=True, text=True,
                timeout=timeout_seconds,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            if not _is_transient_rclone_error(exc) or attempt + 1 >= attempts:
                raise
            backoff = min(base_delay_seconds * (2 ** attempt), 4.0)
            sleep(backoff + jitter(0.0, backoff * 0.25))
    raise AssertionError("unreachable B2 read retry state")


def _run_rclone_write(command: list[str], env: dict[str, str]):
    """Run one B2 mutation without high-level retries that could create versions."""
    if not command or command[0] != "rclone" or command[1] not in {"copyto", "delete"}:
        raise ValueError("B2 write helper accepts only copyto or delete operations")
    if command[1] == "copyto":
        if len(command) != 4:
            raise ValueError("B2 copyto command shape is invalid")
        safe_command = command[:3] + ["--retries", "1", "--low-level-retries", "10"] + command[3:]
    else:
        safe_command = command[:2] + ["--retries", "1", "--low-level-retries", "10"] + command[2:]
    return subprocess.run(safe_command, check=True, env=env)


def _read_manifest_index(remote_dir: str, rclone_env: dict[str, str]) -> str | None:
    listing = _run_rclone_read(
        ["rclone", "lsf", remote_dir, "--files-only", "--include", MANIFEST_INDEX_NAME],
        rclone_env,
    ).stdout.splitlines()
    if MANIFEST_INDEX_NAME not in {line.strip() for line in listing}:
        return None
    return _run_rclone_read(
        ["rclone", "cat", f"{remote_dir}/{MANIFEST_INDEX_NAME}"], rclone_env,
    ).stdout


def _read_b2_archive_version(remote_dir: str, filename: str, rclone_env: dict[str, str]) -> dict:
    """Read the exact current B2 object and its immutable per-version file ID."""
    result = _run_rclone_read(
        ["rclone", "lsjson", remote_dir, "--files-only", "--no-modtime", "--no-mimetype", "--include", filename],
        rclone_env,
    )
    try:
        items = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("B2 archive listing returned invalid JSON") from exc
    matches = [item for item in items if isinstance(item, dict) and item.get("Name") == filename]
    if len(matches) != 1 or not isinstance(matches[0].get("ID"), str) or not matches[0]["ID"].strip():
        raise ValueError("uploaded B2 archive immutable file ID could not be established")
    if not isinstance(matches[0].get("Size"), int) or isinstance(matches[0].get("Size"), bool):
        raise ValueError("uploaded B2 archive size is unavailable")
    return matches[0]


def _b2_archive_metadata(remote_dir: str, filename: str, rclone_env: dict[str, str]) -> dict | None:
    result = _run_rclone_read(
        ["rclone", "lsjson", remote_dir, "--files-only", "--hash", "--hash-type", "SHA-1", "--include", filename],
        rclone_env,
    )
    try:
        items = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("B2 archive metadata returned invalid JSON") from exc
    if not isinstance(items, list):
        raise ValueError("B2 archive metadata must be a JSON array")
    matches = [item for item in items if isinstance(item, dict) and item.get("Name") == filename]
    if len(matches) > 1:
        raise ValueError("B2 archive metadata returned duplicate archive names")
    return matches[0] if matches else None


def build_backup_filename(now: datetime | None = None) -> str:
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"binance_publisher_production-{timestamp}.dump.age"


def run_backup(cfg: BackupConfig, *, now: datetime | None = None) -> BackupRunResult:
    validate_config(cfg)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recovery_dispatch = os.environ.get("BACKUP_RECOVERY_DISPATCH", "false").strip().lower() == "true"
    recovery_slot_utc = os.environ.get("BACKUP_RECOVERY_SLOT_UTC", "").strip()
    recovery_slot_required = os.environ.get("BACKUP_RECOVERY_SLOT_REQUIRED", "false").strip().lower() == "true"
    if recovery_slot_utc and not recovery_dispatch:
        raise ValueError("recovery slot cannot be supplied without recovery dispatch")
    if recovery_slot_utc:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T03:30:00Z", recovery_slot_utc):
            raise ValueError("recovery dispatch requires an exact UTC 03:30 backup slot")
        try:
            recovery_slot = datetime.strptime(recovery_slot_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ValueError("recovery dispatch slot is not a valid UTC date") from exc
        if recovery_slot.strftime("%Y-%m-%dT%H:%M:%SZ") != recovery_slot_utc or recovery_slot > current:
            raise ValueError("recovery dispatch slot is invalid or in the future")
        slot_date = recovery_slot.strftime("%Y%m%d")
    elif recovery_dispatch and recovery_slot_required:
        raise ValueError("recovery dispatch requires the original UTC backup slot")
    else:
        slot_date = current.strftime("%Y%m%d")
    marker_name = f"backup-complete-{slot_date}.txt"
    rclone_env = _base_command_env()
    rclone_env.update({
        "RCLONE_CONFIG_B2_TYPE": "b2",
        "RCLONE_CONFIG_B2_ACCOUNT": cfg.b2_account,
        "RCLONE_CONFIG_B2_KEY": cfg.b2_key,
        # Daily files have unique timestamped names; permanently delete current
        # objects after 14 days rather than hiding them and retaining them again.
        "RCLONE_B2_HARD_DELETE": "true",
    })
    remote_dir = f"b2:{cfg.bucket}/{cfg.prefix.strip('/')}"
    marker_remote = f"{remote_dir}/{marker_name}"
    marker_listing = []
    if not recovery_dispatch:
        marker_listing = _run_rclone_read(
            ["rclone", "lsf", remote_dir, "--files-only", "--include", marker_name],
            rclone_env,
        ).stdout.splitlines()
    if marker_name in {line.strip() for line in marker_listing}:
        existing_filename = _run_rclone_read(
            ["rclone", "cat", marker_remote], rclone_env,
        ).stdout.strip()
        if not existing_filename or not existing_filename.startswith(f"binance_publisher_production-{slot_date}T") or not existing_filename.endswith(".dump.age"):
            raise ValueError("verified backup slot marker contains an invalid filename")
        existing_item = _b2_archive_metadata(remote_dir, existing_filename, rclone_env)
        if existing_item is None:
            raise ValueError("verified backup slot marker references a missing B2 object")
        if existing_item is not None:
            existing_index = _read_manifest_index(remote_dir, rclone_env)
            if existing_index is not None:
                payload = verify_backup_manifest_index(
                    manifest_json=existing_index,
                    hmac_key=cfg.manifest_hmac_key,
                    expected_database=cfg.expected_database,
                    expected_host=cfg.expected_host,
                )
                records = {record["archive_name"]: record for record in payload["backups"]}
                record = records.get(existing_filename)
                if record is not None:
                    archive_sha1 = extract_b2_archive_sha1(existing_item)
                    verify_backup_record_against_b2(
                        record=record,
                        archive_name=existing_filename,
                        archive_sha1=archive_sha1,
                        archive_size_bytes=existing_item.get("Size"),
                        archive_file_id=existing_item.get("ID", ""),
                    )
                    return BackupRunResult(filename=existing_filename, slot_date=slot_date, uploaded=False)
        # A legacy marker or archive absent from the signed index must never
        # suppress a fresh encrypted backup after the authenticated-index rollout.

    filename = build_backup_filename(current)
    remote = f"{remote_dir}/{filename}"
    with tempfile.TemporaryDirectory(prefix="binance-db-backup-") as tmp:
        tmp_path = Path(tmp)
        dump_path = tmp_path / "database.dump"
        encrypted_path = tmp_path / filename
        pgpass_path = tmp_path / "pgpass"
        pg_env = _base_command_env()
        pg_env.update(_write_pgpass(cfg, pgpass_path))
        pg_env["PGOPTIONS"] = "-c default_transaction_read_only=on"
        _validate_live_backup_role(cfg, pg_env)
        subprocess.run([
            "pg_dump", "--format=custom", "--no-owner", "--no-acl",
            "--file", str(dump_path),
        ], check=True, env=pg_env)
        subprocess.run([
            "age", "--recipient", cfg.age_recipient,
            "--output", str(encrypted_path), str(dump_path),
        ], check=True, env=_base_command_env())
        dump_path.unlink(missing_ok=True)
        pgpass_path.unlink(missing_ok=True)
        archive_sha1 = _sha1_file(encrypted_path)
        archive_size = encrypted_path.stat().st_size
        existing_index = _read_manifest_index(remote_dir, rclone_env)
        _run_rclone_write(["rclone", "copyto", str(encrypted_path), remote], rclone_env)
        # B2 large-file SHA-1 is uploader-supplied metadata, not a server-verified
        # whole-object digest. Download this newly uploaded object once and hash
        # the returned bytes. Bind the signed receipt to the immutable B2 version
        # ID, checking that the version did not change during the read-back.
        before = _read_b2_archive_version(remote_dir, filename, rclone_env)
        if before["Size"] != archive_size:
            raise ValueError("uploaded B2 archive size does not match local encrypted artifact")
        verified_download_path = tmp_path / (filename + ".b2-readback")
        _run_rclone_read(
            ["rclone", "copyto", remote, str(verified_download_path)],
            rclone_env, timeout_seconds=900,
        )
        downloaded_sha1 = _sha1_file(verified_download_path)
        archive_sha256 = _sha256_file(encrypted_path)
        downloaded_sha256 = _sha256_file(verified_download_path)
        downloaded_size = verified_download_path.stat().st_size
        verified_download_path.unlink(missing_ok=True)
        if (
            downloaded_sha1 != archive_sha1
            or downloaded_sha256 != archive_sha256
            or downloaded_size != archive_size
        ):
            raise ValueError("downloaded B2 archive bytes do not match the locally encrypted artifact")
        after = _read_b2_archive_version(remote_dir, filename, rclone_env)
        if after["ID"] != before["ID"] or after["Size"] != archive_size:
            raise ValueError("B2 archive version changed during independent read-back verification")
        archive_file_id = before["ID"]
        receipt_keyring, receipt_active_key_id, _receipt_trusted_key_ids = parse_receipt_keyring(
            legacy_hmac_key=cfg.manifest_hmac_key,
            keyring_json=cfg.receipt_hmac_keyring_json,
            active_key_id=cfg.receipt_active_key_id,
            trusted_key_ids=cfg.receipt_trusted_key_ids,
        )
        receipt_name = filename + ".receipt.json"
        receipt_path = tmp_path / receipt_name
        receipt_verified_at = current if now is not None else datetime.now(timezone.utc)
        receipt_contents = create_backup_receipt(
            archive_name=filename,
            snapshot_at=current.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            database=cfg.expected_database,
            host=cfg.expected_host,
            archive_size_bytes=archive_size,
            archive_sha256=archive_sha256,
            b2_file_id=archive_file_id,
            verification_outcome="VERIFIED",
            verified_at=receipt_verified_at.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            retention_days=14,
            keyring=receipt_keyring,
            active_key_id=receipt_active_key_id,
        )
        receipt_path.write_text(receipt_contents, encoding="utf-8")
        _run_rclone_write(["rclone", "copyto", str(receipt_path), f"{remote_dir}/{receipt_name}"], rclone_env)
        new_record = {
            "archive_name": filename,
            "snapshot_at": current.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "archive_sha1": archive_sha1,
            "archive_size_bytes": archive_size,
            "archive_file_id": archive_file_id,
        }
        index_contents = append_backup_manifest_index(
            existing_manifest_json=existing_index,
            new_record=new_record,
            updated_at=current,
            database=cfg.expected_database,
            host=cfg.expected_host,
            hmac_key=cfg.manifest_hmac_key,
            retention_days=14,
        )
        index_path = tmp_path / MANIFEST_INDEX_NAME
        index_path.write_text(index_contents, encoding="utf-8")
        _run_rclone_write(["rclone", "copyto", str(index_path), f"{remote_dir}/{MANIFEST_INDEX_NAME}"], rclone_env)
        _run_rclone_read([
            "rclone", "check", str(tmp_path), remote_dir,
            "--include", filename, "--include", receipt_name, "--include", MANIFEST_INDEX_NAME, "--one-way",
        ], rclone_env, timeout_seconds=900)
        marker_path = tmp_path / marker_name
        marker_path.write_text(filename + "\n", encoding="utf-8")
        _run_rclone_write(["rclone", "copyto", str(marker_path), marker_remote], rclone_env)
        _run_rclone_write([
            "rclone", "delete", remote_dir,
            "--min-age", "14d",
        ], rclone_env)
    return BackupRunResult(filename=filename, slot_date=slot_date, uploaded=True)


def main() -> int:
    cfg = config_from_env()
    result = run_backup(cfg)
    if result.uploaded:
        print(f"Encrypted PostgreSQL backup uploaded and verified: {result.filename}")
    else:
        print(f"Verified backup already exists for UTC slot {result.slot_date}; duplicate export skipped: {result.filename}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
