"""Create an encrypted, target-pinned PostgreSQL logical backup in Backblaze B2."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs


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


def _validate_live_backup_role(cfg: BackupConfig, pg_env: dict[str, str]) -> None:
    """Prove the connected PostgreSQL identity is the approved read-only role."""
    query = backup_role_check_sql()
    result = subprocess.run(
        ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-c", query],
        check=True,
        env=pg_env,
        capture_output=True,
        text=True,
    )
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


def build_backup_filename(now: datetime | None = None) -> str:
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"binance_publisher_production-{timestamp}.dump.age"


def run_backup(cfg: BackupConfig, *, now: datetime | None = None) -> BackupRunResult:
    validate_config(cfg)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slot_date = current.strftime("%Y%m%d")
    marker_name = f"backup-complete-{slot_date}.txt"
    recovery_dispatch = os.environ.get("BACKUP_RECOVERY_DISPATCH", "false").strip().lower() == "true"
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
    marker_listing = subprocess.run(
        ["rclone", "lsf", remote_dir, "--files-only", "--include", marker_name],
        check=True, env=rclone_env, capture_output=True, text=True,
    ).stdout.splitlines()
    if marker_name in {line.strip() for line in marker_listing} and not recovery_dispatch:
        existing_filename = subprocess.run(
            ["rclone", "cat", marker_remote], check=True, env=rclone_env,
            capture_output=True, text=True,
        ).stdout.strip()
        if not existing_filename or not existing_filename.startswith(f"binance_publisher_production-{slot_date}T") or not existing_filename.endswith(".dump.age"):
            raise ValueError("verified backup slot marker contains an invalid filename")
        existing_objects = subprocess.run(
            ["rclone", "lsf", remote_dir, "--files-only", "--include", existing_filename],
            check=True, env=rclone_env, capture_output=True, text=True,
        ).stdout.splitlines()
        if existing_filename not in {line.strip() for line in existing_objects}:
            raise ValueError("verified backup slot marker references a missing B2 object")
        return BackupRunResult(filename=existing_filename, slot_date=slot_date, uploaded=False)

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
        subprocess.run(["rclone", "copyto", str(encrypted_path), remote], check=True, env=rclone_env)
        subprocess.run(["rclone", "check", str(tmp_path), remote_dir, "--include", filename, "--one-way"], check=True, env=rclone_env)
        marker_path = tmp_path / marker_name
        marker_path.write_text(filename + "\n", encoding="utf-8")
        subprocess.run(["rclone", "copyto", str(marker_path), marker_remote], check=True, env=rclone_env)
        subprocess.run([
            "rclone", "delete", remote_dir,
            "--min-age", "14d",
        ], check=True, env=rclone_env)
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
