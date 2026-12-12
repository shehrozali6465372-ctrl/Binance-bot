"""Fail-closed production migration profile for publication/media persistence.

The disposable integration profile intentionally retains migration 0007. Production
uses the separately reviewed forward migration 0011 for the minimal acceptance
receipt schema, and never executes the explicitly disposable-only 0007 migration.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .onchain_postgres import apply_postgres_migrations, verify_postgres_migrations

PRODUCTION_DATABASE = "binance_publisher_production"
PRODUCTION_MIGRATOR_ROLE = "binance_publisher_migrator"
_EXPECTED_MIGRATIONS = (
    "0001_publication_storage.sql",
    "0002_claim_verification_runs.sql",
    "0003_layer1_run_lease.sql",
    "0004_layer1_discovery_store.sql",
    "0005_validation_chronology.sql",
    "0006_media_upload_receipts.sql",
    "0008_media_upload_intents.sql",
    "0009_durable_media_ticket_recovery.sql",
    "0010_media_upload_terminal_failure.sql",
    "0011_production_acceptance_receipts.sql",
    "0012_publication_media_runtime_grants.sql",
    "0013_publication_migration_ledger_runtime_readonly.sql",
    "0014_validation_results_runtime_grants.sql",
)
_MIGRATION_DIR = Path(__file__).resolve().parent / "migrations" / "publication_postgresql_production"


def production_migration_names() -> tuple[str, ...]:
    actual = tuple(path.name for path in sorted(_MIGRATION_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql")))
    if actual != _EXPECTED_MIGRATIONS:
        raise RuntimeError("production publication migration manifest does not match the reviewed allowlist")
    return actual


def _connect_readonly(dsn: str):
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError('PostgreSQL support requires psycopg[binary]>=3.2,<4') from exc
    return psycopg.connect(
        dsn, autocommit=True,
        options="-c default_transaction_read_only=on",
        application_name="publication_production_migration_preflight",
    )


def _validate_target(dsn: str, expected_database: str, allowed_host: str) -> None:
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("an explicit PostgreSQL DSN is required")
    if expected_database != PRODUCTION_DATABASE:
        raise ValueError("expected database must be the owner-approved production database")
    if not isinstance(allowed_host, str) or not allowed_host.strip():
        raise ValueError("an exact production database host allowlist is required")
    try:
        from psycopg.conninfo import conninfo_to_dict
        info = conninfo_to_dict(dsn)
    except Exception:
        raise ValueError("production database connection settings are invalid") from None
    if info.get("dbname") != PRODUCTION_DATABASE:
        raise RuntimeError("production database DSN does not match the approved database")
    if info.get("host") != allowed_host:
        raise RuntimeError("production database host allowlist mismatch")
    if info.get("hostaddr") or info.get("service"):
        raise RuntimeError("production DSN hostaddr/service overrides are not permitted")
    if info.get("sslmode") != "verify-full" or info.get("channel_binding") != "require":
        raise RuntimeError("production migrations require sslmode=verify-full and channel_binding=require")
    conn = _connect_readonly(dsn)
    try:
        if not conn.pgconn.ssl_in_use:
            raise RuntimeError("production migration client TLS is not active")
        row = conn.execute("SELECT current_database()").fetchone()
        if not row or row[0] != PRODUCTION_DATABASE:
            raise RuntimeError("connected database identity does not match the approved production target")
    finally:
        conn.close()


def _reject_disposable_only_migration(conn) -> None:
    ledger = conn.execute("SELECT to_regclass('public.layer1_schema_migrations')").fetchone()
    if ledger is None or ledger[0] is None:
        return
    row = conn.execute(
        "SELECT 1 FROM layer1_schema_migrations WHERE version=%s",
        ("0007_publication_acceptance_receipts.sql",),
    ).fetchone()
    if row is not None:
        raise RuntimeError("disposable-only publication migration 0007 is recorded on the production target")


def _validate_production_migration_authority(
    dsn: str, expected_database: str, allowed_host: str, migration_role: str,
) -> None:
    _validate_target(dsn, expected_database, allowed_host)
    if migration_role != PRODUCTION_MIGRATOR_ROLE:
        raise ValueError("production migrations require the dedicated binance_publisher_migrator role")
    conn = _connect_readonly(dsn)
    try:
        row = conn.execute(
            "SELECT current_user, r.rolcanlogin, r.rolsuper, r.rolcreatedb, "
            "r.rolcreaterole, r.rolreplication, r.rolbypassrls, pg_has_role(current_user,r.rolname,'SET'), "
            "u.rolcanlogin, u.rolsuper, u.rolcreatedb, u.rolcreaterole, u.rolreplication, u.rolbypassrls, u.rolinherit, "
            "has_schema_privilege(r.rolname,'public','USAGE'), "
            "has_schema_privilege(r.rolname,'public','CREATE'), "
            "CASE WHEN legacy_owner.oid IS NULL THEN FALSE "
            "ELSE pg_has_role(r.oid,legacy_owner.oid,'MEMBER') END, "
            "CASE WHEN legacy_owner.oid IS NULL THEN FALSE "
            "ELSE pg_has_role(legacy_owner.oid,r.oid,'MEMBER') END, "
            "EXISTS (SELECT 1 FROM pg_roles member_role WHERE member_role.oid<>r.oid "
            "AND pg_has_role(r.oid,member_role.oid,'MEMBER')), "
            "EXISTS (SELECT 1 FROM pg_roles member_role WHERE member_role.oid<>r.oid "
            "AND pg_has_role(u.oid,member_role.oid,'MEMBER')) "
            "FROM pg_roles r JOIN pg_roles u ON u.rolname=current_user "
            "LEFT JOIN pg_roles legacy_owner ON legacy_owner.rolname='binance_publisher_owner' "
            "WHERE r.rolname=%s",
            (migration_role,),
        ).fetchone()
        if row is None:
            raise RuntimeError("dedicated production migration role is absent")
        (current_user, can_login, superuser, createdb, createrole, replication, bypassrls,
         can_set_role, login_can_login, login_superuser, login_createdb, login_createrole, login_replication, login_bypassrls, login_inherit,
         schema_usage, schema_create, member_of_legacy_owner,
         legacy_owner_is_member_of_migrator, migrator_has_other_memberships,
         login_has_other_memberships) = row
        if can_login or superuser or createdb or createrole or replication or bypassrls:
            raise RuntimeError("production migrator must be NOLOGIN and hold no elevated cluster attributes")
        if not can_set_role:
            raise RuntimeError("connection role cannot SET ROLE to the dedicated migrator")
        if current_user != "binance_publisher_migration_login" or current_user == migration_role or not login_can_login:
            raise RuntimeError("connect only with the dedicated binance_publisher_migration_login role")
        if login_superuser or login_createdb or login_createrole or login_replication or login_bypassrls:
            raise RuntimeError("production migration login role must not have elevated cluster privileges")
        if login_inherit:
            raise RuntimeError("production migration login role must be NOINHERIT and SET ROLE explicitly")
        if member_of_legacy_owner:
            raise RuntimeError("production migrator must not inherit the elevated legacy owner role")
        if legacy_owner_is_member_of_migrator:
            raise RuntimeError("elevated legacy owner must not be a member of the production migrator")
        if migrator_has_other_memberships:
            raise RuntimeError("production migrator must not be a member of any other role")
        if login_has_other_memberships:
            raise RuntimeError("production migration login must not have other role memberships")
        if not (schema_usage and schema_create):
            raise RuntimeError("production migrator is missing schema USAGE or CREATE privileges")
        _reject_disposable_only_migration(conn)
    finally:
        conn.close()


def _validate_migration_postconditions(dsn: str) -> None:
    """Verify ownership and FK-reference authority after the migrations create tables."""
    conn = _connect_readonly(dsn)
    try:
        row = conn.execute(
            "SELECT "
            "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_roles r ON r.oid=c.relowner WHERE n.nspname='public' "
            "AND c.relname='content_draft_validation_results' AND r.rolname=%s), "
            "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_roles r ON r.oid=c.relowner WHERE n.nspname='public' "
            "AND c.relname='visual_validation_results' AND r.rolname=%s), "
            "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_roles r ON r.oid=c.relowner WHERE n.nspname='public' "
            "AND c.relname='layer1_schema_migrations' AND r.rolname=%s), "
            "has_table_privilege(%s,'publication_authorizations','REFERENCES'), "
            "has_table_privilege(%s,'publication_quota_reservations','REFERENCES'), "
            "has_table_privilege(%s,'publication_attempts','REFERENCES')",
            (PRODUCTION_MIGRATOR_ROLE, PRODUCTION_MIGRATOR_ROLE, PRODUCTION_MIGRATOR_ROLE,
             PRODUCTION_MIGRATOR_ROLE, PRODUCTION_MIGRATOR_ROLE, PRODUCTION_MIGRATOR_ROLE),
        ).fetchone()
        if row is None or not all(row):
            raise RuntimeError("production migration postconditions failed: migrator ownership or REFERENCES privileges are incomplete")
    finally:
        conn.close()


def verify_production_publication_migrations(
    dsn: str, *, expected_database: str, allowed_host: str,
) -> tuple[str, ...]:
    _validate_target(dsn, expected_database, allowed_host)
    conn = _connect_readonly(dsn)
    try:
        _reject_disposable_only_migration(conn)
    finally:
        conn.close()
    return verify_postgres_migrations(dsn, migrations_dir=str(_MIGRATION_DIR))


def apply_production_publication_migrations(
    dsn: str, *, expected_database: str, allowed_host: str, migration_role: str,
) -> tuple[str, ...]:
    _validate_production_migration_authority(dsn, expected_database, allowed_host, migration_role)
    applied = apply_postgres_migrations(
        dsn, migrations_dir=str(_MIGRATION_DIR), migration_role=migration_role,
    )
    _validate_migration_postconditions(dsn)
    return applied
