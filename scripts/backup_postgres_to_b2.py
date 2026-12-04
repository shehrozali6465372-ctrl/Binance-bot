"""Create an encrypted, target-pinned PostgreSQL logical backup in Backblaze B2."""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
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
    if not cfg.bucket or not cfg.prefix or ".." in cfg.prefix.split("/"):
        raise ValueError("B2 bucket and safe prefix are required")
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


def build_backup_filename(now: datetime | None = None) -> str:
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"binance_publisher_production-{timestamp}.dump.age"


def run_backup(cfg: BackupConfig) -> str:
    validate_config(cfg)
    env = os.environ.copy()
    env.update({
        "RCLONE_CONFIG_B2_TYPE": "b2",
        "RCLONE_CONFIG_B2_ACCOUNT": cfg.b2_account,
        "RCLONE_CONFIG_B2_KEY": cfg.b2_key,
        # Daily files have unique timestamped names; permanently delete current
        # objects after 14 days rather than hiding them and retaining them again.
        "RCLONE_B2_HARD_DELETE": "true",
    })
    filename = build_backup_filename()
    remote = f"b2:{cfg.bucket}/{cfg.prefix.strip('/')}/{filename}"
    with tempfile.TemporaryDirectory(prefix="binance-db-backup-") as tmp:
        tmp_path = Path(tmp)
        dump_path = tmp_path / "database.dump"
        encrypted_path = tmp_path / filename
        pgpass_path = tmp_path / "pgpass"
        env.update(_write_pgpass(cfg, pgpass_path))
        subprocess.run([
            "pg_dump", "--format=custom", "--no-owner", "--no-acl",
            "--file", str(dump_path),
        ], check=True, env=env)
        subprocess.run([
            "age", "--recipient", cfg.age_recipient,
            "--output", str(encrypted_path), str(dump_path),
        ], check=True, env=env)
        dump_path.unlink(missing_ok=True)
        pgpass_path.unlink(missing_ok=True)
        subprocess.run(["rclone", "copyto", str(encrypted_path), remote], check=True, env=env)
        remote_dir = f"b2:{cfg.bucket}/{cfg.prefix.strip('/')}"
        subprocess.run(["rclone", "check", str(encrypted_path), remote_dir, "--include", filename, "--one-way"], check=True, env=env)
        subprocess.run([
            "rclone", "delete", f"b2:{cfg.bucket}/{cfg.prefix.strip('/')}",
            "--min-age", "14d",
        ], check=True, env=env)
    return filename


def main() -> int:
    cfg = config_from_env()
    filename = run_backup(cfg)
    print(f"Encrypted PostgreSQL backup uploaded: {filename}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
