"""Read-only authentication acceptance for the isolated PG18 application role."""
from __future__ import annotations

import os
from urllib.parse import parse_qs, unquote, urlparse

EXPECTED_HOST = "ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech"
EXPECTED_DATABASE = "binance_pg18_role_restore_acceptance_20261230"
EXPECTED_ROLE = "binance_publisher_app"


def validate_config(config: dict[str, str]) -> None:
    parsed = urlparse(config.get("dsn", ""))
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise ValueError("a PostgreSQL DSN with a hostname is required")
    if parsed.password is None or not parsed.username:
        raise ValueError("DSN credentials are required")
    if parsed.hostname.lower() != EXPECTED_HOST:
        raise ValueError("DSN host does not match the pinned isolated PG18 endpoint")
    if unquote(parsed.path.lstrip("/")) != EXPECTED_DATABASE:
        raise ValueError("DSN database does not match the pinned isolated PG18 database")
    if unquote(parsed.username) != EXPECTED_ROLE:
        raise ValueError("DSN role does not match the dedicated application role")
    query = parse_qs(parsed.query, keep_blank_values=True)
    if query.get("sslmode", []) != ["verify-full"]:
        raise ValueError("DSN must specify sslmode=verify-full exactly once")
    if query.get("channel_binding", []) != ["require"]:
        raise ValueError("DSN must specify channel_binding=require exactly once")
    if "-pooler." in parsed.hostname.lower():
        raise ValueError("pooled Neon endpoints are not accepted for role-aware acceptance")


def validate_acceptance_row(row: dict) -> None:
    if row["database_name"] != EXPECTED_DATABASE or row["role_name"] != EXPECTED_ROLE:
        raise RuntimeError("connected database or role does not match the pinned isolated target")
    if not 180000 <= row["server_version_num"] < 190000:
        raise RuntimeError("target PostgreSQL server is not version 18")
    for key in ("login", "schema_usage"):
        if row[key] is not True:
            raise RuntimeError(f"PG18 application acceptance check failed: {key}")
    for key in ("superuser", "createdb", "createrole", "replication", "bypassrls",
                "inherit", "app_is_migrator_member", "schema_create"):
        if row[key] is not False:
            raise RuntimeError(f"PG18 application acceptance check failed: {key}")


def acceptance_sql() -> str:
    return """
    SELECT current_database() AS database_name,
           current_setting('server_version_num')::integer AS server_version_num,
           current_user AS role_name,
           r.rolcanlogin AS login,
           r.rolsuper AS superuser,
           r.rolcreatedb AS createdb,
           r.rolcreaterole AS createrole,
           r.rolreplication AS replication,
           r.rolbypassrls AS bypassrls,
           r.rolinherit AS inherit,
           pg_has_role(current_user, 'binance_publisher_migrator', 'MEMBER') AS app_is_migrator_member,
           has_schema_privilege(current_user, current_schema(), 'USAGE') AS schema_usage,
           has_schema_privilege(current_user, current_schema(), 'CREATE') AS schema_create
    FROM pg_roles r
    WHERE r.rolname = current_user
    """


def main() -> int:
    dsn = os.environ.get("PG18_APPLICATION_ACCEPTANCE_DSN", "")
    validate_config({"dsn": dsn})
    import psycopg
    from psycopg.rows import dict_row

    try:
        with psycopg.connect(
            dsn, connect_timeout=15,
            sslrootcert="/etc/ssl/certs/ca-certificates.crt",
            row_factory=dict_row,
        ) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            row = connection.execute(acceptance_sql()).fetchone()
            if row is None:
                raise RuntimeError("PG18 application acceptance query returned no identity row")
            validate_acceptance_row(row)
            if connection.pgconn.ssl_in_use is not True:
                raise RuntimeError("PostgreSQL client connection is not using TLS")
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError(
            "PG18 application-role authentication or verified-TLS connection failed; "
            "credential and DSN details suppressed"
        ) from None

    print("PG18_DATABASE_IDENTITY=PASS; server_version=18")
    print("PG18_APPLICATION_ROLE_AUTHENTICATION=PASS")
    print("PG18_APPLICATION_ROLE_BOUNDARIES=PASS")
    print("PG18_TLS_VERIFY_FULL_AND_CHANNEL_BINDING=PASS")
    print("TRANSACTION_MODE=READ_ONLY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
