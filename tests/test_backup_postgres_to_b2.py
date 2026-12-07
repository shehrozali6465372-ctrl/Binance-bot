import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.backup_postgres_to_b2 import BackupConfig, build_backup_filename, validate_config


class BackupConfigTests(unittest.TestCase):
    def test_accepts_only_pinned_readonly_database_target(self):
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production',
            expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader',
            bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily',
            age_recipient='age1' + 'a' * 58,
            b2_account='account-id',
            b2_key='key-secret',
        )
        validate_config(cfg)

    def test_rejects_unpinned_database_or_host(self):
        cfg = BackupConfig('postgresql://binance_backup_reader:pw@other.example/db', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret')
        with self.assertRaisesRegex(ValueError, 'database'):
            validate_config(cfg)

    def test_rejects_non_readonly_role(self):
        cfg = BackupConfig('postgresql://binance_publisher_app@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret')
        with self.assertRaisesRegex(ValueError, 'role'):
            validate_config(cfg)

    def test_requires_verified_tls(self):
        cfg = BackupConfig('postgresql://binance_backup_reader:pw@db.example.neon.tech/binance_publisher_production?sslmode=require', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret')
        with self.assertRaisesRegex(ValueError, 'verify-full'):
            validate_config(cfg)

    def test_filename_is_utc_timestamped_and_custom_format(self):
        self.assertRegex(build_backup_filename(), r'^binance_publisher_production-\d{8}T\d{6}Z\.dump\.age$')

    def test_pgpass_escapes_wildcard_password_characters(self):
        from scripts.backup_postgres_to_b2 import _pgpass_escape
        self.assertEqual(_pgpass_escape('a*b\\c:d'), r'a\*b\\c\:d')


class BackupWorkflowSafetyTests(unittest.TestCase):
    def test_backup_workflow_is_schedule_and_manual_only_with_least_privilege(self):
        workflow = Path(".github/workflows/daily-database-backup.yml").read_text()
        self.assertIn("schedule:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("BACKUP_EXPECTED_ROLE: binance_backup_reader", workflow)
        self.assertIn("BACKUP_AGE_RECIPIENT:", workflow)
        self.assertIn("B2_APPLICATION_KEY_ID:", workflow)
        self.assertIn("B2_APPLICATION_KEY:", workflow)


class BackupCredentialHandlingTests(unittest.TestCase):
    def test_pg_dump_receives_credentials_via_private_pgpass_not_process_arguments(self):
        from scripts.backup_postgres_to_b2 import run_backup
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:p%40ss%3Aword@db.example.neon.tech:5432/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production',
            expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader',
            bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily',
            age_recipient='age1' + 'a' * 58,
            b2_account='account-id',
            b2_key='key-secret',
        )
        calls = []
        def fake_run(command, check, env):
            calls.append((command, env.copy()))
            if command[0] == 'rclone':
                self.assertEqual(env.get('RCLONE_B2_HARD_DELETE'), 'true')
            if command[0] == 'pg_dump':
                self.assertNotIn(cfg.dsn, command)
                self.assertNotIn('p@ss:word', str(command))
                passfile = Path(env['PGPASSFILE'])
                self.assertEqual(passfile.stat().st_mode & 0o777, 0o600)
                self.assertEqual(passfile.read_text(), r'db.example.neon.tech:5432:binance_publisher_production:binance_backup_reader:p@ss\:word' + '\n')
                self.assertEqual(env['PGSSLMODE'], 'verify-full')
                self.assertEqual(env['PGCHANNELBINDING'], 'require')
        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            run_backup(cfg)
        self.assertEqual([call[0][0] for call in calls], ['pg_dump', 'age', 'rclone', 'rclone', 'rclone'])
        self.assertEqual(calls[3][0][1], 'check')
        self.assertIn('--one-way', calls[3][0])
        self.assertIn('--include', calls[3][0])
        self.assertTrue(Path(calls[3][0][2]).name.startswith('binance-db-backup-'))
        self.assertNotIn(cfg.dsn, str(calls[0][0]))


if __name__ == '__main__':
    unittest.main()
