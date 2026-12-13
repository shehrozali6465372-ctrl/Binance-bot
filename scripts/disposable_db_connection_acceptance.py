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
    query = parse_qs(parsed.query)
    if query.get('sslmode', [''])[0] != 'verify-full':
        raise ValueError('DSN must require sslmode=verify-full')
    if query.get('channel_binding', [''])[0] != 'require':
        raise ValueError('DSN must require channel_binding=require')
    if '-pooler.' in parsed.hostname.lower():
        raise ValueError('pooled Neon endpoints are not accepted for restore-target validation')


def main() -> int:
    config = {
        'dsn': os.environ.get('BACKUP_RESTORE_POSTGRES_DSN', ''),
        'expected_host': os.environ.get('BACKUP_RESTORE_EXPECTED_HOST', ''),
        'expected_database': os.environ.get('BACKUP_RESTORE_EXPECTED_DATABASE', ''),
        'expected_role': os.environ.get('BACKUP_RESTORE_EXPECTED_ROLE', ''),
    }
    validate_target_config(config)
    import psycopg

    with psycopg.connect(config['dsn'], connect_timeout=15) as connection:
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
                     WHERE sensitive.rolname IN (
                       'cloud_admin', 'neon_superuser', 'binance_publisher_owner',
                       'binance_publisher_migrator', 'binance_publisher_migration_login',
                       'binance_publisher_app'
                     ) AND pg_has_role(r.oid, sensitive.oid, 'MEMBER')
                   ),
                   s.ssl, s.version, s.cipher
            FROM pg_roles r
            JOIN pg_stat_activity a ON a.pid = pg_backend_pid()
            JOIN pg_stat_ssl s ON s.pid = a.pid
            WHERE r.rolname = current_user
            """
        ).fetchone()
        if row is None:
            raise RuntimeError('database acceptance query returned no identity row')
        database, role, relation_count, *checks = row
        if database != config['expected_database'] or role != config['expected_role']:
            raise RuntimeError('connected database or role does not match pinned target')
        if relation_count != 0:
            raise RuntimeError('disposable restore target is not empty; refusing acceptance')
        if checks[:5] != (False, False, False, False, False):
            raise RuntimeError('restore role has elevated PostgreSQL role attributes')
        if checks[5] is not True:
            raise RuntimeError('restore role has a sensitive role membership')
        ssl, tls_version, cipher = checks[6:]
        if ssl is not True or not tls_version or not cipher:
            raise RuntimeError('PostgreSQL session is not protected by verified TLS')
        print('DISPOSABLE_DATABASE_IDENTITY=PASS')
        print('DISPOSABLE_ROLE_LEAST_PRIVILEGE=PASS')
        print('DISPOSABLE_DATABASE_EMPTY=PASS')
        print(f'DISPOSABLE_POSTGRES_TLS=PASS; protocol={tls_version}; cipher={cipher}')
        print('TRANSACTION_MODE=READ_ONLY')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
