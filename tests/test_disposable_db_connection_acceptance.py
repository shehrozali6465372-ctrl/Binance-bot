import unittest
from pathlib import Path

from scripts.disposable_db_connection_acceptance import validate_target_config, connection_options


class DisposableTargetValidationTests(unittest.TestCase):
    def config(self, **overrides):
        values = {
            'dsn': 'postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            'expected_host': 'restore-db.example.neon.tech',
            'expected_database': 'restore_lab',
            'expected_role': 'binance_backup_restore',
        }
        values.update(overrides)
        return values

    def test_accepts_only_pinned_direct_verified_connection(self):
        validate_target_config(self.config())

    def test_uses_system_ca_bundle_without_weakening_hostname_verification(self):
        options = connection_options()
        self.assertEqual(options, {'sslrootcert': '/etc/ssl/certs/ca-certificates.crt'})

    def test_rejects_wrong_host_database_or_role(self):
        cases = [
            self.config(dsn='postgresql://binance_backup_restore:pw@other.example/restore_lab?sslmode=verify-full&channel_binding=require'),
            self.config(dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/other?sslmode=verify-full&channel_binding=require'),
            self.config(dsn='postgresql://other_role:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require'),
        ]
        for config in cases:
            with self.subTest(config=config), self.assertRaises(ValueError):
                validate_target_config(config)

    def test_rejects_missing_verified_tls_or_channel_binding(self):
        for dsn in (
            'postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=require&channel_binding=require',
            'postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full',
        ):
            with self.subTest(dsn=dsn), self.assertRaises(ValueError):
                validate_target_config(self.config(dsn=dsn))

    def test_rejects_duplicate_tls_security_parameters(self):
        base = self.config()["dsn"].split("?")[0]
        for query in (
            "sslmode=verify-full&sslmode=disable&channel_binding=require",
            "sslmode=verify-full&channel_binding=require&channel_binding=disable",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_target_config(self.config(dsn=base + "?" + query))

    def test_workflow_is_manual_read_only_and_does_not_restore_or_download(self):
        workflow = Path('.github/workflows/disposable-db-connection-acceptance.yml').read_text()
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn('name: backup-restore', workflow)
        self.assertIn('BACKUP_RESTORE_POSTGRES_DSN', workflow)
        self.assertIn('sslmode=verify-full', Path('scripts/disposable_db_connection_acceptance.py').read_text())
        self.assertNotIn('pg_restore', workflow)
        self.assertNotIn('rclone', workflow)
        self.assertNotIn('age --decrypt', workflow)
        self.assertIn('SET TRANSACTION READ ONLY', Path('scripts/disposable_db_connection_acceptance.py').read_text())


if __name__ == '__main__':
    unittest.main()

class DisposableServerResultTests(unittest.TestCase):
    def test_accepts_boolean_role_flags_from_psycopg_row(self):
        from scripts.disposable_db_connection_acceptance import validate_server_acceptance_row
        row = ('restore_lab', 'binance_backup_restore', 0, False, False, False, False, False, True)
        validate_server_acceptance_row(row, 'restore_lab', 'binance_backup_restore')

    def test_rejects_elevated_role_or_sensitive_membership(self):
        from scripts.disposable_db_connection_acceptance import validate_server_acceptance_row
        base = ['restore_lab', 'binance_backup_restore', 0, False, False, False, False, False, True]
        elevated = list(base)
        elevated[3] = True
        sensitive = list(base)
        sensitive[8] = False
        for row in (elevated, sensitive):
            with self.subTest(row=row), self.assertRaises(RuntimeError):
                validate_server_acceptance_row(tuple(row), 'restore_lab', 'binance_backup_restore')

    def test_rejects_nonempty_target(self):
        from scripts.disposable_db_connection_acceptance import validate_server_acceptance_row
        base = ['restore_lab', 'binance_backup_restore', 0, False, False, False, False, False, True]
        nonempty = list(base)
        nonempty[2] = 1
        for row in (nonempty,):
            with self.subTest(row=row), self.assertRaises(RuntimeError):
                validate_server_acceptance_row(tuple(row), 'restore_lab', 'binance_backup_restore')

class DisposableClientTlsEvidenceTests(unittest.TestCase):
    def test_accepts_tls_reported_by_the_client_libpq_connection(self):
        from types import SimpleNamespace
        from scripts.disposable_db_connection_acceptance import validate_client_tls
        connection = SimpleNamespace(pgconn=SimpleNamespace(ssl_in_use=True))
        validate_client_tls(connection)

    def test_rejects_a_client_connection_without_tls(self):
        from types import SimpleNamespace
        from scripts.disposable_db_connection_acceptance import validate_client_tls
        connection = SimpleNamespace(pgconn=SimpleNamespace(ssl_in_use=False))
        with self.assertRaisesRegex(RuntimeError, 'client connection is not using TLS'):
            validate_client_tls(connection)

class ComprehensivePrivilegeAuditTests(unittest.TestCase):
    def test_privilege_query_covers_predefined_data_and_server_access_roles(self):
        source = Path('scripts/disposable_db_connection_acceptance.py').read_text()
        for role in (
            'pg_read_all_data', 'pg_write_all_data', 'pg_read_all_settings',
            'pg_read_all_stats', 'pg_monitor', 'pg_signal_backend',
            'pg_execute_server_program', 'pg_read_server_files',
            'pg_write_server_files', 'pg_create_subscription',
            'pg_use_reserved_connections', 'pg_checkpoint',
        ):
            with self.subTest(role=role):
                self.assertIn(role, source)

    def test_privilege_query_detects_membership_in_any_custom_elevated_role(self):
        source = Path('scripts/disposable_db_connection_acceptance.py').read_text()
        self.assertIn('sensitive.rolsuper', source)
        self.assertIn('sensitive.rolcreaterole', source)
        self.assertIn('sensitive.rolcreatedb', source)
        self.assertIn('sensitive.rolreplication', source)
        self.assertIn('sensitive.rolbypassrls', source)

class PrivilegeAuditLabelTests(unittest.TestCase):
    def test_report_names_the_specific_privilege_boundary_not_global_least_privilege(self):
        source = Path('scripts/disposable_db_connection_acceptance.py').read_text()
        self.assertIn('DISPOSABLE_ROLE_ELEVATED_ROLE_MEMBERSHIP=PASS', source)
        self.assertNotIn('DISPOSABLE_ROLE_LEAST_PRIVILEGE=PASS', source)

class DatabaseEmptinessLabelTests(unittest.TestCase):
    def test_report_names_the_relation_scope_instead_of_claiming_total_database_emptiness(self):
        source = Path('scripts/disposable_db_connection_acceptance.py').read_text()
        self.assertIn('DISPOSABLE_USER_RELATIONS_EMPTY=PASS', source)
        self.assertNotIn('DISPOSABLE_DATABASE_EMPTY=PASS', source)
