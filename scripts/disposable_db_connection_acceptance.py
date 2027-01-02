"""Read-only external-runner acceptance for the pinned disposable restore target."""
from __future__ import annotations

import os
from urllib.parse import parse_qs, unquote, urlparse



def validate_target_config(config: dict[str, str]) -> None:
    dsn = config.get('dsn', '')
    parsed = urlparse(dsn)
    if parsed.scheme not in {'postgres', 'postgresql'} or not parsed.hostname:
        raise ValueError('a PostgreSQL DSN with a hostname is required')
    if parsed.password is None or not parsed.username:
        raise ValueError('DSN credentials are required')
    if parsed.hostname.lower() != config.get('expected_host', '').lower():
        raise ValueError('DSN host does not match the pinned disposable host')
    if unquote(parsed.path.lstrip('/')) != config.get('expected_database'):
        raise ValueError('DSN database does not match the pinned disposable database')
    if unquote(parsed.username) != config.get('expected_role') or config.get('expected_role') != 'binance_backup_restore':
        raise ValueError('DSN role does not match the dedicated restore role')
    query = parse_qs(parsed.query, keep_blank_values=True)
    if query.get('sslmode', []) != ['verify-full']:
        raise ValueError('DSN must specify sslmode=verify-full exactly once')
    if query.get('channel_binding', []) != ['require']:
        raise ValueError('DSN must specify channel_binding=require exactly once')
    if '-pooler.' in parsed.hostname.lower():
        raise ValueError('pooled Neon endpoints are not accepted for restore-target validation')


def validate_server_acceptance_row(row: tuple, expected_database: str, expected_role: str) -> None:
    if len(row) != 9:
        raise RuntimeError('database acceptance query returned an invalid result shape')
    database, role, relation_count = row[:3]
    if database != expected_database or role != expected_role:
        raise RuntimeError('connected database or role does not match pinned target')
    if relation_count != 0:
        raise RuntimeError('disposable restore target contains user relation objects; refusing acceptance')
    if tuple(row[3:8]) != (False, False, False, False, False):
        raise RuntimeError('restore role has elevated PostgreSQL role attributes')
    if row[8] is not True:
        raise RuntimeError('restore role has a sensitive role membership')


def validate_client_tls(connection) -> None:
    """Verify TLS on the actual libpq client connection, not the proxy backend."""
    if connection.pgconn.ssl_in_use is not True:
        raise RuntimeError('PostgreSQL client connection is not using TLS')


def connection_options() -> dict[str, str]:
    """Use Ubuntu's maintained CA bundle while retaining verify-full hostname checks."""
    return {'sslrootcert': '/etc/ssl/certs/ca-certificates.crt'}


def main() -> int:
    config = {
        'dsn': os.environ.get('BACKUP_RESTORE_POSTGRES_DSN', ''),
        'expected_host': os.environ.get('BACKUP_RESTORE_EXPECTED_HOST', ''),
        'expected_database': os.environ.get('BACKUP_RESTORE_EXPECTED_DATABASE', ''),
        'expected_role': os.environ.get('BACKUP_RESTORE_EXPECTED_ROLE', ''),
    }
    validate_target_config(config)
    import psycopg

    with psycopg.connect(config['dsn'], connect_timeout=15, **connection_options()) as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        row = connection.execute(
            """
            SELECT current_database(), current_user,
                   (SELECT count(*) FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
                      AND n.nspname NOT LIKE 'pg_toast%'),
                   r.rolsuper, r.rolcreatedb, r.rolcreaterole,
                   r.rolreplication, r.rolbypassrls,
                   NOT EXISTS (
                     SELECT 1 FROM pg_roles sensitive
                     WHERE (
                       sensitive.rolsuper OR sensitive.rolcreatedb OR
                       sensitive.rolcreaterole OR sensitive.rolreplication OR
                       sensitive.rolbypassrls OR sensitive.rolname = ANY(ARRAY[
                         'cloud_admin', 'neon_superuser', 'binance_publisher_owner',
                         'binance_publisher_migrator', 'binance_publisher_migration_login',
                         'binance_publisher_app', 'pg_read_all_data', 'pg_write_all_data',
                         'pg_read_all_settings', 'pg_read_all_stats', 'pg_monitor',
                         'pg_stat_scan_tables', 'pg_signal_backend', 'pg_checkpoint',
                         'pg_use_reserved_connections', 'pg_create_subscription',
                         'pg_execute_server_program', 'pg_read_server_files',
                         'pg_write_server_files', 'pg_maintain'
                       ])
                     ) AND pg_has_role(r.oid, sensitive.oid, 'MEMBER')
                   )
            FROM pg_roles r
            WHERE r.rolname = current_user
            """
        ).fetchone()
        if row is None:
            raise RuntimeError('database acceptance query returned no identity row')
        validate_server_acceptance_row(row, config['expected_database'], config['expected_role'])
        validate_client_tls(connection)
        print('DISPOSABLE_DATABASE_IDENTITY=PASS')
        print('DISPOSABLE_ROLE_ELEVATED_ROLE_MEMBERSHIP=PASS')
        print('DISPOSABLE_USER_RELATIONS_EMPTY=PASS')
        print('DISPOSABLE_POSTGRES_TLS=PASS; client_libpq_ssl_in_use=true; certificate_and_hostname_verification=verify-full')
        print('TRANSACTION_MODE=READ_ONLY')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
