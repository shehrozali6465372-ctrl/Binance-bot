import unittest
from pathlib import Path

from scripts.disposable_db_connection_acceptance import validate_target_config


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
