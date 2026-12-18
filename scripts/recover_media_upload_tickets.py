#!/usr/bin/env python3
"""Scheduled, bounded status-only reconciliation of in-flight Binance media uploads."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row
from psycopg.conninfo import conninfo_to_dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from image_engine import ImageUploader
from layer1.media_ticket_crypto import media_ticket_cipher_from_env
from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads
from layer1.media_ticket_monitoring import monitor_media_upload_backlog
from layer1.publication_postgres import PostgresPublicationStore
from layer1.publication_postgres_production import verify_production_publication_migrations


_MEDIA_MONITOR_RUNTIME_ERROR_CODES = {
    "production database connection settings are invalid": "database_connection_settings_invalid",
    "media recovery database allowlist is required": "database_allowlist_missing",
    "media recovery database allowlist mismatch": "database_allowlist_mismatch",
    "media recovery database host allowlist mismatch": "database_host_allowlist_mismatch",
    "media recovery DSN hostaddr/service overrides are not permitted": "dsn_host_override_forbidden",
    "media recovery requires sslmode=verify-full": "sslmode_not_verify_full",
    "media recovery requires channel_binding=require": "channel_binding_not_required",
    "media recovery client TLS is not active": "client_tls_inactive",
    "connected database identity does not match the configured allowlist": "database_identity_mismatch",
}


def media_monitor_failure_reason_code(exc: BaseException) -> str:
    """Return a fixed, non-sensitive failure code; never include exception text."""
    if isinstance(exc, RuntimeError):
        return _MEDIA_MONITOR_RUNTIME_ERROR_CODES.get(str(exc), "monitor_runtime_error")
    if exc.__class__.__module__.startswith("psycopg"):
        return "database_driver_error"
    if isinstance(exc, TimeoutError):
        return "database_connection_timeout"
    return "monitor_exception"


def connect_read_only_media_recovery_target(
    dsn: str, allowed_host: str, allowed_database: str,
    *, application_name: str = "binance_media_ticket_recovery_target_guard",
    expected_role: str | None = None,
):
    """Open an allowlisted PostgreSQL connection with server-enforced read-only defaults."""
    if not isinstance(dsn, str):
        raise RuntimeError("production database connection settings are invalid")
    dsn = dsn.strip()
    if not dsn:
        raise RuntimeError("production database connection settings are invalid")
    try:
        info = conninfo_to_dict(dsn)
    except Exception:
        raise RuntimeError("production database connection settings are invalid") from None
    if not isinstance(allowed_database, str) or not allowed_database.strip():
        raise RuntimeError("media recovery database allowlist is required")
    if info.get("dbname") != allowed_database:
        raise RuntimeError("media recovery database allowlist mismatch")
    host = info.get("host", "")
    if not allowed_host or host != allowed_host:
        raise RuntimeError("media recovery database host allowlist mismatch")
    if info.get("hostaddr") or info.get("service"):
        raise RuntimeError("media recovery DSN hostaddr/service overrides are not permitted")
    if info.get("sslmode") != "verify-full":
        raise RuntimeError("media recovery requires sslmode=verify-full")
    if info.get("channel_binding") != "require":
        raise RuntimeError("media recovery requires channel_binding=require")
    if expected_role is not None and (not isinstance(expected_role, str) or not expected_role.strip()):
        raise RuntimeError("media recovery expected database role is invalid")
    conn = connect(
        dsn, connect_timeout=15,
        options="-c default_transaction_read_only=on",
        application_name=application_name, row_factory=dict_row,
    )
    try:
        if not conn.pgconn.ssl_in_use:
            raise RuntimeError("media recovery client TLS is not active")
        if expected_role is None:
            row = conn.execute("SELECT current_database() AS current_database").fetchone()
            database = row.get("current_database") if isinstance(row, dict) else (row[0] if row else None)
            if database != allowed_database:
                raise RuntimeError("connected database identity does not match the configured allowlist")
        else:
            row = conn.execute(
                """
                SELECT current_database() AS current_database,
                       current_user AS current_user,
                       current_setting('transaction_read_only') AS transaction_read_only,
                       r.rolsuper AS is_superuser,
                       r.rolcreaterole AS can_create_roles,
                       r.rolcreatedb AS can_create_databases,
                       r.rolreplication AS can_replicate,
                       r.rolbypassrls AS bypasses_rls
                FROM pg_roles AS r
                WHERE r.rolname = current_user
                """
            ).fetchone()
            if not isinstance(row, dict):
                raise RuntimeError("media recovery database role identity is unavailable")
            if row.get("current_database") != allowed_database:
                raise RuntimeError("connected database identity does not match the configured allowlist")
            if row.get("current_user") != expected_role:
                raise RuntimeError("media recovery database role identity mismatch")
            if str(row.get("transaction_read_only", "")).lower() != "on":
                raise RuntimeError("media recovery read-only transaction mode is not active")
            privileged_flags = (
                "is_superuser", "can_create_roles", "can_create_databases",
                "can_replicate", "bypasses_rls",
            )
            if any(row.get(flag) is not False for flag in privileged_flags):
                raise RuntimeError("media recovery database role is not least-privilege")
    except Exception:
        conn.close()
        raise
    return conn


def validate_media_recovery_target(dsn: str, allowed_host: str, allowed_database: str) -> None:
    """Validate the allowlisted production target without permitting database writes."""
    conn = connect_read_only_media_recovery_target(dsn, allowed_host, allowed_database)
    conn.close()


def collect_media_recovery_monitoring(dsn: str, allowed_host: str, allowed_database: str) -> dict:
    """Collect aggregate media backlog metrics without ticket secrets or provider access."""
    conn = connect_read_only_media_recovery_target(
        dsn, allowed_host, allowed_database,
        application_name="binance_media_ticket_backlog_monitor",
        expected_role="binance_backup_reader",
    )
    try:
        metrics = dict(monitor_media_upload_backlog(conn))
        metrics["database_host"] = allowed_host
        metrics["database_name"] = allowed_database
        metrics["database_role"] = "binance_backup_reader"
        metrics["database_read_only"] = True
        return metrics
    finally:
        conn.close()


def recovery_result_exit_code(result: dict) -> int:
    """Surface terminal provider failures and poll errors as failed job outcomes."""
    if not isinstance(result, dict):
        return 1
    for key in ("failed", "poll_errors"):
        value = result.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return 1
        if value:
            return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument(
        "--monitor-only", action="store_true",
        help="report read-only aggregate media-upload backlog metrics; never poll providers or mutate tickets",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 25:
        parser.error("--limit must be between 1 and 25")

    dsn = os.environ.get("POSTGRES_DSN", "")
    allowed_host = os.environ.get("POSTGRES_ALLOWED_HOST", "")
    allowed_database = os.environ.get("POSTGRES_ALLOWED_DATABASE", "")

    if args.monitor_only:
        if not dsn.strip() or not allowed_host.strip() or not allowed_database.strip():
            print(
                "media monitoring blocked: POSTGRES_DSN, POSTGRES_ALLOWED_HOST and POSTGRES_ALLOWED_DATABASE are required",
                file=sys.stderr,
            )
            return 2
        try:
            metrics = collect_media_recovery_monitoring(dsn, allowed_host, allowed_database)
        except Exception as exc:
            print(
                f"media monitoring failed closed: error_type={type(exc).__name__} "
                f"reason_code={media_monitor_failure_reason_code(exc)}",
                file=sys.stderr,
            )
            return 1
        print("media recovery monitoring: " + ", ".join(f"{key}={value}" for key, value in metrics.items()))
        return 0

    if os.environ.get("MEDIA_RECOVERY_ENABLED", "").strip().lower() != "true":
        if dsn.strip() and allowed_host.strip() and allowed_database.strip():
            try:
                metrics = collect_media_recovery_monitoring(dsn, allowed_host, allowed_database)
            except Exception as exc:
                print(
                    f"media monitoring failed closed: error_type={type(exc).__name__} "
                    f"reason_code={media_monitor_failure_reason_code(exc)}",
                    file=sys.stderr,
                )
                return 1
            print("media recovery monitoring: " + ", ".join(f"{key}={value}" for key, value in metrics.items()))
        else:
            print(
                "media recovery monitoring skipped: read-only database target settings are not configured",
                file=sys.stderr,
            )
        print("media recovery disabled: MEDIA_RECOVERY_ENABLED is not true", file=sys.stderr)
        return 0

    api_key = os.environ.get("SQUARE_API_KEY", "")
    if not dsn.strip() or not api_key.strip() or not allowed_host.strip() or not allowed_database.strip():
        print("media recovery blocked: POSTGRES_DSN, POSTGRES_ALLOWED_HOST, POSTGRES_ALLOWED_DATABASE and SQUARE_API_KEY are required", file=sys.stderr)
        return 2
    try:
        validate_media_recovery_target(dsn, allowed_host, allowed_database)
        cipher = media_ticket_cipher_from_env()
        verify_production_publication_migrations(dsn, expected_database=allowed_database, allowed_host=allowed_host)
        store = PostgresPublicationStore(dsn)
        try:
            result = reconcile_in_flight_media_uploads(
                store=store, cipher=cipher, api_key=api_key,
                poll_fn=ImageUploader().poll_media_upload_ticket_for_recovery, limit=args.limit,
            )
        finally:
            store.conn.close()
    except Exception as exc:
        print(f"media recovery failed closed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("media recovery: " + ", ".join(f"{key}={value}" for key, value in result.items()))
    # A terminal provider failure is durably fenced in PostgreSQL; terminal
    # failures and unresolved polling errors also fail the job for operator review.
    return recovery_result_exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
