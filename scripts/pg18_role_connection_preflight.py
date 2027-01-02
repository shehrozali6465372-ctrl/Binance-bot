"""Read-only authentication and role-boundary check for the isolated PG18 restore target."""
from __future__ import annotations

import os
from urllib.parse import parse_qs, unquote, urlparse

EXPECTED_HOST = 'ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech'
EXPECTED_DATABASE = 'binance_pg18_role_restore_acceptance_20261230'
EXPECTED_ROLE = 'binance_publisher_migration_login'


def validate_config(config: dict[str, str]) -> None:
    parsed = urlparse(config.get('dsn', ''))
    if parsed.scheme not in {'postgres', 'postgresql'} or not parsed.hostname:
        raise ValueError('a PostgreSQL DSN with a hostname is required')
    if parsed.password is None or not parsed.username:
        raise ValueError('DSN credentials are required')
    if parsed.hostname.lower() != EXPECTED_HOST:
        raise ValueError('DSN host does not match the pinned isolated PG18 endpoint')
    if unquote(parsed.path.lstrip('/')) != EXPECTED_DATABASE:
        raise ValueError('DSN database does not match the pinned isolated PG18 database')
    if unquote(parsed.username) != EXPECTED_ROLE:
        raise ValueError('DSN role does not match the dedicated migration login')
    query = parse_qs(parsed.query, keep_blank_values=True)
    sslmode_values = query.get('sslmode', [])
    channel_binding_values = query.get('channel_binding', [])
    if sslmode_values != ['verify-full']:
        raise ValueError('DSN must specify sslmode=verify-full exactly once')
    if channel_binding_values != ['require']:
        raise ValueError('DSN must specify channel_binding=require exactly once')
    if '-pooler.' in parsed.hostname.lower():
        raise ValueError('pooled Neon endpoints are not accepted for role-aware restore validation')


def validate_acceptance_row(row: dict) -> None:
    if row['database_name'] != EXPECTED_DATABASE or row['role_name'] != EXPECTED_ROLE:
        raise RuntimeError('connected database or role does not match the pinned isolated target')
    if not 180000 <= row['server_version_num'] < 190000:
        raise RuntimeError('target PostgreSQL server is not version 18')
    if row['user_object_count'] != 0:
        raise RuntimeError('isolated PG18 target is not empty; refusing acceptance')
    for key in ('login', 'migrator_login', 'migrator_inherit', 'app_login', 'app_inherit',
                'migration_set_membership_exact', 'owner_admin_membership_exact', 'migrator_public_create',
                'app_elevated', 'login_membership_free_except_migrator', 'app_membership_free',
                'migrator_membership_exact', 'database_owner_correct', 'migration_can_set_migrator'):
        if row[key] is not True:
            raise RuntimeError(f'PG18 role acceptance check failed: {key}')
    for key in ('inherit', 'superuser', 'createdb', 'createrole', 'replication', 'bypassrls',
                'app_is_migrator_member', 'app_public_create'):
        if row[key] is not False:
            raise RuntimeError(f'PG18 role acceptance check failed: {key}')


def acceptance_sql() -> str:
    return """
    SELECT current_database() AS database_name,
           current_setting('server_version_num')::integer AS server_version_num,
           current_user AS role_name,
           (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname NOT IN ('pg_catalog','information_schema')
              AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%') AS user_object_count,
           login_role.rolcanlogin AS login,
           login_role.rolinherit AS inherit,
           login_role.rolsuper AS superuser,
           login_role.rolcreatedb AS createdb,
           login_role.rolcreaterole AS createrole,
           login_role.rolreplication AS replication,
           login_role.rolbypassrls AS bypassrls,
           (NOT migrator.rolcanlogin) AS migrator_login,
           (NOT migrator.rolinherit) AS migrator_inherit,
           (app.rolcanlogin) AS app_login,
           (NOT app.rolinherit) AS app_inherit,
           (NOT app.rolsuper AND NOT app.rolcreatedb AND NOT app.rolcreaterole
             AND NOT app.rolreplication AND NOT app.rolbypassrls) AS app_elevated,
           (SELECT count(*)=1 AND bool_and(g.rolname='binance_publisher_owner'
                    AND NOT m.admin_option AND NOT m.inherit_option AND m.set_option)
            FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.grantor
            WHERE m.roleid='binance_publisher_migrator'::regrole
              AND m.member='binance_publisher_migration_login'::regrole) AS migration_set_membership_exact,
           (NOT EXISTS (SELECT 1 FROM pg_auth_members x
             WHERE x.member='binance_publisher_migration_login'::regrole
               AND x.roleid <> 'binance_publisher_migrator'::regrole)) AS login_membership_free_except_migrator,
           (NOT EXISTS (SELECT 1 FROM pg_auth_members x
             WHERE x.member='binance_publisher_app'::regrole)) AS app_membership_free,
           ((SELECT count(*)=2 AND bool_and(
                     (g.rolname='cloud_admin' AND m.member='binance_publisher_owner'::regrole
                       AND m.admin_option AND NOT m.inherit_option AND NOT m.set_option)
                     OR (g.rolname='binance_publisher_owner' AND m.member='binance_publisher_migration_login'::regrole
                       AND NOT m.admin_option AND NOT m.inherit_option AND m.set_option))
             FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.grantor
             WHERE m.roleid='binance_publisher_migrator'::regrole)) AS migrator_membership_exact,
           ((SELECT datdba FROM pg_database WHERE datname=current_database())='binance_publisher_owner'::regrole) AS database_owner_correct,
           pg_has_role(current_user,'binance_publisher_migrator','SET') AS migration_can_set_migrator,
           (SELECT count(*)=1 AND bool_and(g.rolname='cloud_admin'
                    AND m.admin_option AND NOT m.inherit_option AND NOT m.set_option)
            FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.grantor
            WHERE m.roleid='binance_publisher_migrator'::regrole
              AND m.member='binance_publisher_owner'::regrole) AS owner_admin_membership_exact,
           pg_has_role('binance_publisher_app','binance_publisher_migrator','MEMBER') AS app_is_migrator_member,
           has_schema_privilege('binance_publisher_migrator','public','CREATE') AS migrator_public_create,
           has_schema_privilege('binance_publisher_app','public','CREATE') AS app_public_create
    FROM pg_roles login_role
    CROSS JOIN pg_roles migrator
    CROSS JOIN pg_roles app
    WHERE login_role.rolname=current_user
      AND migrator.rolname='binance_publisher_migrator'
      AND app.rolname='binance_publisher_app'
    """


def main() -> int:
    config = {'dsn': os.environ.get('BACKUP_RESTORE_POSTGRES_DSN', '')}
    validate_config(config)
    import psycopg
    from psycopg.rows import dict_row

    try:
        with psycopg.connect(
            config['dsn'], connect_timeout=15,
            sslrootcert='/etc/ssl/certs/ca-certificates.crt', row_factory=dict_row,
        ) as connection:
            connection.execute('SET TRANSACTION READ ONLY')
            row = connection.execute(acceptance_sql()).fetchone()
            if row is None:
                raise RuntimeError('PG18 role acceptance query returned no identity row')
            validate_acceptance_row(row)
            if connection.pgconn.ssl_in_use is not True:
                raise RuntimeError('PostgreSQL client connection is not using TLS')
    except RuntimeError:
        raise
    except Exception:
        # Never print driver exceptions: they may contain connection details.
        raise RuntimeError('PG18 database authentication or verified-TLS connection failed; credential and DSN details suppressed') from None

    print('PG18_DATABASE_IDENTITY=PASS; server_version=18')
    print('PG18_MIGRATION_LOGIN_AUTHENTICATION=PASS')
    print('PG18_ROLE_ATTRIBUTES_AND_MEMBERSHIPS=PASS')
    print('PG18_TARGET_EMPTY=PASS')
    print('PG18_TLS_VERIFY_FULL_AND_CHANNEL_BINDING=PASS')
    print('TRANSACTION_MODE=READ_ONLY')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
