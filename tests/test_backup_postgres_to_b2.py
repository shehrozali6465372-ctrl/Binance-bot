import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.backup_postgres_to_b2 import BackupConfig, build_backup_filename, validate_config


def valid_live_backup_role_json(**overrides):
    row = {
        "current_user": "binance_backup_reader",
        "current_database": "binance_publisher_production",
        "transaction_read_only": "on",
        "rolcanlogin": True,
        "rolsuper": False,
        "rolcreatedb": False,
        "rolcreaterole": False,
        "rolreplication": False,
        "rolbypassrls": False,
        "database_create": False,
        "schema_create": False,
        "data_write": False,
        "role_memberships": [],
    }
    row.update(overrides)
    return json.dumps(row) + "\n"


class BackupScriptEntrypointTests(unittest.TestCase):
    def test_backup_script_direct_execution_imports_manifest_module(self):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": ""}
        result = subprocess.run([sys.executable, "scripts/backup_postgres_to_b2.py"], cwd=root, env=env, capture_output=True, text=True)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertIn("BACKUP_POSTGRES_DSN", result.stderr)

    def test_receipt_reconciliation_script_direct_execution_requires_readonly_credentials(self):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": ""}
        result = subprocess.run([sys.executable, "scripts/reconcile_backup_receipts.py"], cwd=root, env=env, capture_output=True, text=True)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertIn("read-only B2 receipt credentials", result.stderr)

    def test_freshness_script_direct_execution_imports_manifest_module(self):
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": ""}
        result = subprocess.run([sys.executable, "scripts/check_backup_freshness.py"], cwd=root, env=env, capture_output=True, text=True)
        self.assertNotIn("ModuleNotFoundError", result.stderr)
        self.assertIn("B2 credentials", result.stderr)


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
            manifest_hmac_key='ab' * 32,
        )
        validate_config(cfg)

    def test_rejects_unpinned_database_or_host(self):
        cfg = BackupConfig('postgresql://binance_backup_reader:pw@other.example/db', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret', 'ab' * 32)
        with self.assertRaisesRegex(ValueError, 'database'):
            validate_config(cfg)

    def test_rejects_non_readonly_role(self):
        cfg = BackupConfig('postgresql://binance_publisher_app@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret', 'ab' * 32)
        with self.assertRaisesRegex(ValueError, 'role'):
            validate_config(cfg)

    def test_requires_verified_tls(self):
        cfg = BackupConfig('postgresql://binance_backup_reader:pw@db.example.neon.tech/binance_publisher_production?sslmode=require', 'binance_publisher_production', 'db.example.neon.tech', 'binance_backup_reader', 'bucket-name', 'postgres/daily', 'age1'+'a'*58, 'account-id', 'key-secret', 'ab' * 32)
        with self.assertRaisesRegex(ValueError, 'verify-full'):
            validate_config(cfg)

    def test_requires_independent_256_bit_manifest_signing_key(self):
        from dataclasses import replace
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret', manifest_hmac_key='ab' * 32,
        )
        for key in ('', 'weak', 'zz' * 32, 'ab' * 31):
            with self.subTest(key=key[:8]), self.assertRaisesRegex(ValueError, 'manifest HMAC key'):
                validate_config(replace(cfg, manifest_hmac_key=key))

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
        self.assertIn("BACKUP_MANIFEST_HMAC_KEY: ${{ secrets.BACKUP_MANIFEST_HMAC_KEY }}", workflow)
        hourly = Path(".github/workflows/hourly-database-backup.yml").read_text()
        self.assertIn("BACKUP_MANIFEST_HMAC_KEY: ${{ secrets.BACKUP_MANIFEST_HMAC_KEY }}", hourly)
        self.assertNotIn("BACKUP_AGE_IDENTITY", workflow)

    def test_backup_workflow_exposes_explicit_manual_recovery_override_only(self):
        workflow = Path(".github/workflows/daily-database-backup.yml").read_text()
        self.assertIn("recovery_run:", workflow)
        self.assertIn("type: boolean", workflow)
        self.assertIn("default: false", workflow)
        self.assertIn("BACKUP_RECOVERY_DISPATCH: ${{ inputs.recovery_run }}", workflow)
        self.assertIn("BACKUP_RECOVERY_SLOT_UTC: ${{ inputs.recovery_slot_utc }}", workflow)
        self.assertIn('BACKUP_RECOVERY_SLOT_REQUIRED: "true"', workflow)
        hourly_workflow = Path(".github/workflows/hourly-database-backup.yml").read_text()
        self.assertIn('BACKUP_RECOVERY_DISPATCH: "true"', hourly_workflow)
        self.assertNotIn("BACKUP_RECOVERY_SLOT_REQUIRED", hourly_workflow)

    def test_backup_workflow_respects_explicit_enable_flag(self):
        workflow = Path(".github/workflows/daily-database-backup.yml").read_text()
        self.assertIn("if: vars.BINANCE_BACKUP_ENABLED == 'true'", workflow)

    def test_restore_identity_policy_is_manual_restore_only_and_requires_protected_environment(self):
        policy = Path("BACKBLAZE_BACKUP_SETUP.md").read_text()
        self.assertIn("BACKUP_AGE_IDENTITY", policy)
        self.assertIn("manual-only", policy)
        self.assertIn("protected GitHub Environment", policy)
        self.assertIn("must not be exposed in logs", policy)
        self.assertIn("not in scheduled backup", policy)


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
            manifest_hmac_key='ab' * 32,
        )
        from types import SimpleNamespace
        calls = []
        receipt_documents = []
        def fake_run(command, check, env, **kwargs):
            calls.append((command, env.copy()))
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.receipt.json'):
                receipt_documents.append(Path(command[2]).read_text())
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone':
                self.assertEqual(env.get('RCLONE_B2_HARD_DELETE'), 'true')
                if command[1] == 'copyto' and command[-1].endswith('.b2-readback'):
                    Path(command[-1]).write_bytes(b'encrypted-backup')
                    return SimpleNamespace(stdout='')
                if command[1] == 'lsf':
                    return SimpleNamespace(stdout='')
                if command[1] == 'lsjson':
                    return SimpleNamespace(stdout=json.dumps([{
                        "Name": command[command.index("--include") + 1],
                        "Size": len(b"encrypted-backup"),
                        "ID": "4_test_b2_immutable_file_version_id",
                    }]))
                if command[1] == 'lsjson':
                    return SimpleNamespace(stdout=json.dumps([{
                        "Name": "binance_publisher_production-20261221T120000Z.dump.age",
                        "Size": len(b"encrypted-backup"),
                        "ID": "4_test_b2_immutable_file_version_id",
                    }]))
            if command[0] == 'psql':
                self.assertEqual(env["PGOPTIONS"], "-c default_transaction_read_only=on")
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                self.assertEqual(env["PGOPTIONS"], "-c default_transaction_read_only=on")
                self.assertNotIn(cfg.dsn, command)
                self.assertNotIn('p@ss:word', str(command))
                passfile = Path(env['PGPASSFILE'])
                self.assertEqual(passfile.stat().st_mode & 0o777, 0o600)
                self.assertEqual(passfile.read_text(), r'db.example.neon.tech:5432:binance_publisher_production:binance_backup_reader:p@ss\:word' + '\n')
                self.assertEqual(env['PGSSLMODE'], 'verify-full')
                self.assertEqual(env['PGCHANNELBINDING'], 'require')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-backup')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('backup-rpo-manifest.json'):
                from scripts.backup_manifest import verify_backup_manifest_index, verify_backup_record_against_b2
                import hashlib
                index_path = Path(command[2])
                payload = verify_backup_manifest_index(manifest_json=index_path.read_text(), hmac_key='ab' * 32, expected_database='binance_publisher_production', expected_host='db.example.neon.tech')
                record = payload['backups'][-1]
                archive_path = index_path.with_name(record['archive_name'])
                verify_backup_record_against_b2(record=record, archive_name=archive_path.name, archive_sha1=hashlib.sha1(archive_path.read_bytes()).hexdigest(), archive_size_bytes=archive_path.stat().st_size, archive_file_id="4_test_b2_immutable_file_version_id")
        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            run_backup(cfg)
        self.assertEqual([call[0][0] for call in calls], ['rclone', 'psql', 'pg_dump', 'age', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone', 'rclone'])
        self.assertEqual(calls[0][0][1], 'lsf')
        self.assertEqual(calls[4][0][1], 'lsf')
        self.assertEqual(calls[5][0][1], 'copyto')
        self.assertTrue(calls[5][0][-1].endswith('.dump.age'))
        self.assertEqual(calls[6][0][1], 'lsjson')
        self.assertIn('--include', calls[6][0])
        self.assertEqual(calls[7][0][1], 'copyto')
        self.assertTrue(calls[7][0][-1].endswith('.b2-readback'))
        self.assertEqual(calls[8][0][1], 'lsjson')
        self.assertEqual(calls[9][0][1], 'copyto')
        self.assertTrue(calls[9][0][-1].endswith('.dump.age.receipt.json'))
        self.assertEqual(calls[5][0][calls[5][0].index('--retries') + 1], '1')
        self.assertEqual(calls[5][0][calls[5][0].index('--low-level-retries') + 1], '10')
        from scripts.backup_receipts import verify_backup_receipt
        receipt = json.loads(receipt_documents[0])
        self.assertEqual(receipt['payload']['archive_sha256'], __import__('hashlib').sha256(b'encrypted-backup').hexdigest())
        self.assertEqual(receipt['payload']['b2_file_id'], '4_test_b2_immutable_file_version_id')
        self.assertEqual(calls[10][0][1], 'copyto')
        self.assertTrue(calls[10][0][-1].endswith('backup-rpo-manifest.json'))
        self.assertEqual(calls[11][0][1], 'check')
        self.assertIn('--one-way', calls[11][0])
        self.assertIn('--include', calls[11][0])
        self.assertTrue(any(arg.endswith('.receipt.json') for arg in calls[11][0]))
        self.assertTrue(Path(calls[11][0][2]).name.startswith('binance-db-backup-'))
        self.assertEqual(calls[12][0][1], 'copyto')
        self.assertIn('backup-complete-', calls[12][0][-1])
        self.assertNotIn(cfg.dsn, str(calls[2][0]))


class BackupSlotIdempotencyTests(unittest.TestCase):
    def test_verified_daily_slot_marker_skips_a_duplicate_database_export(self):
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        calls = []
        from scripts.backup_manifest import create_backup_manifest_index
        existing_name = "binance_publisher_production-20261208T214500Z.dump.age"
        existing_sha1 = "0123456789abcdef0123456789abcdef01234567"
        record = {"archive_name": existing_name, "snapshot_at": "2026-12-08T21:45:00Z", "archive_sha1": existing_sha1, "archive_size_bytes": 123, "archive_file_id": "4_existing_daily_backup_file_id"}
        manifest = create_backup_manifest_index(backups=[record], updated_at=datetime(2026, 12, 8, 21, 50, tzinfo=timezone.utc), database="binance_publisher_production", host="db.example.neon.tech", hmac_key="ab" * 32)
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == "rclone" and command[1] == "lsf":
                if "backup-complete-20261208.txt" in command:
                    return SimpleNamespace(stdout="backup-complete-20261208.txt\n")
                if "backup-rpo-manifest.json" in command:
                    return SimpleNamespace(stdout="backup-rpo-manifest.json\n")
                return SimpleNamespace(stdout=existing_name + "\n")
            if command[0] == "rclone" and command[1] == "cat":
                if command[-1].endswith("backup-rpo-manifest.json"):
                    return SimpleNamespace(stdout=manifest)
                return SimpleNamespace(stdout=existing_name + "\n")
            if command[0] == "rclone" and command[1] == "lsjson":
                return SimpleNamespace(stdout=json.dumps([{
                    "Name": existing_name, "Size": 123, "ID": "4_existing_daily_backup_file_id", "Hashes": {}
                }]))
            raise AssertionError("a verified daily marker must prevent pg_dump and upload")

        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=fake_run):
            result = run_backup(cfg, now=datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc))

        self.assertFalse(result.uploaded)
        self.assertEqual(result.slot_date, "20261208")
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0][1], "lsf")
        self.assertEqual(calls[2][1], "lsjson")
        self.assertIn("backup-complete-20261208.txt", calls[0])

    def test_verified_daily_slot_marker_rejects_malformed_b2_hash_metadata(self):
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup
        from scripts.backup_manifest import create_backup_manifest_index

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        existing_name = "binance_publisher_production-20261208T214500Z.dump.age"
        record = {
            "archive_name": existing_name,
            "snapshot_at": "2026-12-08T21:45:00Z",
            "archive_sha1": "0123456789abcdef0123456789abcdef01234567",
            "archive_size_bytes": 123,
            "archive_file_id": "4_existing_daily_backup_file_id",
        }
        manifest = create_backup_manifest_index(
            backups=[record],
            updated_at=datetime(2026, 12, 8, 21, 50, tzinfo=timezone.utc),
            database="binance_publisher_production",
            host="db.example.neon.tech",
            hmac_key="ab" * 32,
        )

        def fake_run(command, check, env, **kwargs):
            if command[0] == "rclone" and command[1] == "lsf":
                if "backup-complete-20261208.txt" in command:
                    return SimpleNamespace(stdout="backup-complete-20261208.txt\n")
                if "backup-rpo-manifest.json" in command:
                    return SimpleNamespace(stdout="backup-rpo-manifest.json\n")
                return SimpleNamespace(stdout=existing_name + "\n")
            if command[0] == "rclone" and command[1] == "cat":
                return SimpleNamespace(stdout=manifest if command[-1].endswith("backup-rpo-manifest.json") else existing_name + "\n")
            if command[0] == "rclone" and command[1] == "lsjson":
                return SimpleNamespace(stdout=json.dumps([{
                    "Name": existing_name,
                    "Size": 123,
                    "ID": "4_existing_daily_backup_file_id",
                    "Hashes": None,
                }]))
            raise AssertionError("malformed B2 hash metadata must fail before a duplicate is accepted")

        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "B2 hash metadata is invalid"):
                run_backup(cfg, now=datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc))

    def test_explicit_recovery_dispatch_uses_original_slot_date_across_midnight(self):
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[0] == 'rclone' and command[1] == 'lsf':
                if '--include' in command and any(x.startswith('backup-complete-') for x in command):
                    return SimpleNamespace(stdout='backup-complete-20261208.txt\n')
                return SimpleNamespace(stdout='')
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                Path(command[command.index('--file') + 1]).write_bytes(b'dump')
            elif command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.b2-readback'):
                Path(command[-1]).write_bytes(b'encrypted')
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'lsjson':
                return SimpleNamespace(stdout=json.dumps([{
                    "Name": command[command.index("--include") + 1],
                    "Size": len(b"encrypted"),
                    "ID": "4_explicit_recovery_test_file_id",
                }]))
            return SimpleNamespace(stdout='')

        with patch.dict(os.environ, {
            'BACKUP_RECOVERY_DISPATCH': 'true',
            'BACKUP_RECOVERY_SLOT_REQUIRED': 'true',
            'BACKUP_RECOVERY_SLOT_UTC': '',
        }):
            with self.assertRaisesRegex(ValueError, "requires the original UTC backup slot"):
                run_backup(cfg, now=datetime(2026, 12, 9, 0, 15, tzinfo=timezone.utc))

        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run), \\
             patch.dict(os.environ, {
                 'BACKUP_RECOVERY_DISPATCH': 'true',
                 'BACKUP_RECOVERY_SLOT_REQUIRED': 'true',
                 'BACKUP_RECOVERY_SLOT_UTC': '2026-12-08T03:30:00Z',
             }):
            result = run_backup(cfg, now=datetime(2026, 12, 9, 0, 15, tzinfo=timezone.utc))

        self.assertTrue(result.uploaded)
        self.assertEqual(result.slot_date, '20261208')
        self.assertTrue(any(command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('backup-complete-20261208.txt') for command in commands))
        self.assertEqual(result.filename, 'binance_publisher_production-20261209T001500Z.dump.age')
        self.assertIn('pg_dump', [command[0] for command in commands])
        self.assertIn('age', [command[0] for command in commands])
        self.assertFalse(
            any(
                command[0] == 'rclone'
                and command[1] == 'lsf'
                and any(arg.startswith('backup-complete-') for arg in command)
                for command in commands
            ),
            'recovery mode must not query the daily completion marker',
        )

    def test_completion_marker_for_missing_backup_object_fails_closed(self):
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[1] == "lsf" and "backup-complete-20261208.txt" in command:
                return SimpleNamespace(stdout="backup-complete-20261208.txt\n")
            if command[1] == "cat":
                return SimpleNamespace(stdout="binance_publisher_production-20261208T214500Z.dump.age\n")
            if command[1] == "lsf":
                return SimpleNamespace(stdout="")
            if command[1] == "lsjson":
                return SimpleNamespace(stdout="[]")
            raise AssertionError("missing marked object must fail before pg_dump")

        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "references a missing B2 object"):
                run_backup(cfg, now=datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc))
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(command[0] == "rclone" for command in calls))

    def test_b2_marker_listing_failure_fails_closed_before_database_export(self):
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            raise RuntimeError("B2 listing unavailable")

        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(RuntimeError, "B2 listing unavailable"):
                run_backup(cfg, now=datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc))

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], "lsf")


class BackupPrefixAndSubprocessIsolationRegressionTests(unittest.TestCase):
    def test_rejects_bucket_root_and_noncanonical_prefixes(self):
        from dataclasses import replace
        base = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        for unsafe in ('/', '.', './', '../daily', 'postgres/..', 'postgres//daily', '/postgres/daily', 'postgres/daily/', r'postgres\\daily'):
            with self.subTest(prefix=unsafe), self.assertRaisesRegex(ValueError, 'safe relative prefix'):
                validate_config(replace(base, prefix=unsafe))

    def test_backup_subprocesses_receive_only_their_required_credentials(self):
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from scripts.backup_postgres_to_b2 import run_backup
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:p%40ss%3Aword@db.example.neon.tech:5432/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append((command, env.copy()))
            if command[0] == 'rclone' and command[1] == 'lsf':
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.b2-readback'):
                Path(command[-1]).write_bytes(b'encrypted-backup')
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'lsjson':
                return SimpleNamespace(stdout=json.dumps([{
                    "Name": command[command.index("--include") + 1],
                    "Size": len(b"encrypted-backup"),
                    "ID": "4_isolated_subprocess_test_file_id",
                }]))
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-backup')
            return SimpleNamespace(stdout='')
        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            run_backup(cfg, now=datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc))
        by_command = {command[0]: env for command, env in calls if command[0] in {'rclone', 'psql', 'pg_dump', 'age'}}
        self.assertNotIn('BACKUP_POSTGRES_DSN', by_command['pg_dump'])
        self.assertNotIn('RCLONE_CONFIG_B2_KEY', by_command['pg_dump'])
        self.assertNotIn('RCLONE_CONFIG_B2_KEY', by_command['psql'])
        self.assertEqual(by_command['psql']['PGOPTIONS'], '-c default_transaction_read_only=on')
        self.assertNotIn('B2_APPLICATION_KEY', by_command['pg_dump'])
        self.assertNotIn('PGPASSFILE', by_command['age'])
        self.assertNotIn('PGHOST', by_command['age'])
        self.assertNotIn('RCLONE_CONFIG_B2_KEY', by_command['age'])
        self.assertNotIn('BACKUP_POSTGRES_DSN', by_command['rclone'])
        self.assertNotIn('PGPASSFILE', by_command['rclone'])
        self.assertEqual(by_command['rclone']['RCLONE_CONFIG_B2_KEY'], 'key-secret')
        for child_env in by_command.values():
            self.assertNotIn('BACKUP_MANIFEST_HMAC_KEY', child_env)
        self.assertEqual(by_command['pg_dump']['PGUSER'], 'binance_backup_reader')
        self.assertEqual(by_command['psql']['PGUSER'], 'binance_backup_reader')

class LiveBackupRolePreflightRegressionTests(unittest.TestCase):
    def test_rejects_live_elevated_role_before_dump_or_upload(self):
        import json
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import run_backup
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append((command, env.copy()))
            if command[0] == "rclone" and command[1] == "lsf":
                return SimpleNamespace(stdout="")
            if command[0] == "psql":
                return SimpleNamespace(stdout=json.dumps({
                    "current_user": "binance_backup_reader",
                    "current_database": "binance_publisher_production",
                    "transaction_read_only": "on",
                    "rolsuper": True,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolreplication": False,
                    "rolbypassrls": False,
                    "database_create": False,
                    "role_memberships": [],
                }) + "\n")
            raise AssertionError("elevated live role must stop before dump/upload")
        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, "live database role is not an approved read-only backup identity"):
                run_backup(cfg, now=datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc))
        self.assertEqual([call[0][0] for call in calls], ["rclone", "psql"])
        self.assertEqual(calls[1][1]["PGOPTIONS"], "-c default_transaction_read_only=on")
        self.assertNotIn("RCLONE_CONFIG_B2_KEY", calls[1][1])

    def test_live_role_preflight_retries_transient_psql_connection_failures(self):
        import subprocess
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import _validate_live_backup_role
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:fixture@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='fixture', manifest_hmac_key='ab' * 32,
        )
        calls = []
        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            if len(calls) == 1:
                raise subprocess.CalledProcessError(
                    2, command, stderr='psql: error: connection to server failed: Connection timed out'
                )
            return SimpleNamespace(stdout=valid_live_backup_role_json())
        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run), \
             patch('scripts.backup_postgres_to_b2.time.sleep') as sleep:
            _validate_live_backup_role(cfg, {'PATH': '/usr/bin'})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1]['timeout'], 30)
        sleep.assert_called_once_with(1)

    def test_live_role_preflight_surfaces_sanitized_nontransient_psql_error(self):
        import subprocess
        from scripts.backup_postgres_to_b2 import _validate_live_backup_role
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:fixture@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='fixture', manifest_hmac_key='ab' * 32,
        )
        failure = subprocess.CalledProcessError(
            2, ['psql'], stderr='ERROR: permission denied for table pg_largeobject_metadata'
        )
        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=failure), \
             patch('scripts.backup_postgres_to_b2.time.sleep') as sleep:
            with self.assertRaisesRegex(ValueError, 'permission denied'):
                _validate_live_backup_role(cfg, {'PATH': '/usr/bin'})
        sleep.assert_not_called()

    def test_live_role_preflight_requires_expected_database_and_safe_memberships(self):
        import json
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import _validate_live_backup_role
        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret',
            manifest_hmac_key='ab' * 32,
        )
        row = {
            "current_user": "binance_backup_reader",
            "current_database": "other_database",
            "transaction_read_only": "on",
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
            "rolreplication": False,
            "rolbypassrls": False,
            "database_create": False,
            "role_memberships": ["cloud_admin"],
        }
        with patch("scripts.backup_postgres_to_b2.subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(row))):
            with self.assertRaisesRegex(ValueError, "live database role is not an approved read-only backup identity"):
                _validate_live_backup_role(cfg, {"PATH": "/usr/bin"})


class BackupRoleSqlCoverageTests(unittest.TestCase):
    def test_live_role_sql_detects_column_and_large_object_write_privileges(self):
        from scripts.backup_postgres_to_b2 import backup_role_check_sql
        query = backup_role_check_sql()
        self.assertIn("has_any_column_privilege(current_user, relation.oid, 'INSERT')", query)
        self.assertIn("has_any_column_privilege(current_user, relation.oid, 'UPDATE')", query)
        self.assertIn("pg_largeobject_metadata", query)
        self.assertIn("aclexplode(large_object.lomacl)", query)
        self.assertIn("acl.privilege_type = 'UPDATE'", query)


if __name__ == "__main__":
    unittest.main()


class BackupReceiptFailureSafetyTests(unittest.TestCase):
    def test_receipt_upload_failure_never_writes_manifest_or_completion_marker(self):
        import subprocess
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import BackupConfig, run_backup

        cfg = BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret', manifest_hmac_key='ab' * 32,
        )
        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[0] == 'rclone' and command[1] == 'lsf':
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'lsjson':
                name = command[command.index('--include') + 1]
                return SimpleNamespace(stdout=json.dumps([{
                    'Name': name, 'Size': len(b'encrypted-bytes'), 'ID': '4_receipt_failure_test_version_id'
                }]))
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.b2-readback'):
                Path(command[-1]).write_bytes(b'encrypted-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.receipt.json'):
                raise subprocess.CalledProcessError(1, command)
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                Path(command[command.index('--file') + 1]).write_bytes(b'dump')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-bytes')
            return SimpleNamespace(stdout='')

        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaises(subprocess.CalledProcessError):
                run_backup(cfg, now=datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc))

        destinations = [command[-1] for command in commands if command[0] == 'rclone' and command[1] == 'copyto']
        self.assertTrue(any(destination.endswith('.receipt.json') for destination in destinations))
        self.assertFalse(any(destination.endswith('backup-rpo-manifest.json') for destination in destinations))
        self.assertFalse(any('backup-complete-' in destination for destination in destinations))


class BackupArchiveUploadFailureInjectionTests(unittest.TestCase):
    def _config(self):
        return BackupConfig(
            dsn='postgresql://binance_backup_reader:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require',
            expected_database='binance_publisher_production', expected_host='db.example.neon.tech',
            expected_role='binance_backup_reader', bucket='binance-w2e-db-backups-2026',
            prefix='postgres/daily', age_recipient='age1' + 'a' * 58,
            b2_account='account-id', b2_key='key-secret', manifest_hmac_key='ab' * 32,
        )

    def test_archive_upload_failure_never_writes_receipt_manifest_or_completion_marker(self):
        import subprocess
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import run_backup

        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[0] == 'rclone' and command[1] == 'lsf':
                return SimpleNamespace(stdout='')
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                Path(command[command.index('--file') + 1]).write_bytes(b'dump-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.dump.age'):
                raise subprocess.CalledProcessError(1, command)
            return SimpleNamespace(stdout='')

        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaises(subprocess.CalledProcessError):
                run_backup(self._config(), now=datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc))

        destinations = [command[-1] for command in commands if command[0] == 'rclone' and command[1] == 'copyto']
        self.assertTrue(any(destination.endswith('.dump.age') for destination in destinations))
        self.assertFalse(any(destination.endswith('.receipt.json') for destination in destinations))
        self.assertFalse(any(destination.endswith('backup-rpo-manifest.json') for destination in destinations))
        self.assertFalse(any('backup-complete-' in destination for destination in destinations))

    def test_corrupted_b2_readback_never_writes_receipt_manifest_or_completion_marker(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import run_backup

        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[0] == 'rclone' and command[1] == 'lsf':
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'lsjson':
                name = command[command.index('--include') + 1]
                return SimpleNamespace(stdout=json.dumps([{
                    'Name': name, 'Size': len(b'encrypted-bytes'), 'ID': '4_corrupt_readback_test_version'
                }]))
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.b2-readback'):
                Path(command[-1]).write_bytes(b'corrupted-encrypted-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                Path(command[command.index('--file') + 1]).write_bytes(b'dump-bytes')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-bytes')
            return SimpleNamespace(stdout='')

        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'downloaded B2 archive bytes do not match'):
                run_backup(self._config(), now=datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc))

        destinations = [command[-1] for command in commands if command[0] == 'rclone' and command[1] == 'copyto']
        self.assertTrue(any(destination.endswith('.dump.age') for destination in destinations))
        self.assertTrue(any(destination.endswith('.b2-readback') for destination in destinations))
        self.assertFalse(any(destination.endswith('.receipt.json') for destination in destinations))
        self.assertFalse(any(destination.endswith('backup-rpo-manifest.json') for destination in destinations))
        self.assertFalse(any('backup-complete-' in destination for destination in destinations))


    def test_interrupted_archive_upload_never_writes_receipt_manifest_or_completion_marker(self):
        import subprocess
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from scripts.backup_postgres_to_b2 import run_backup

        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[0] == 'rclone' and command[1] == 'lsf':
                return SimpleNamespace(stdout='')
            if command[0] == 'psql':
                return SimpleNamespace(stdout=valid_live_backup_role_json())
            if command[0] == 'pg_dump':
                Path(command[command.index('--file') + 1]).write_bytes(b'dump-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'encrypted-bytes')
                return SimpleNamespace(stdout='')
            if command[0] == 'rclone' and command[1] == 'copyto' and command[-1].endswith('.dump.age'):
                raise subprocess.TimeoutExpired(command, timeout=900)
            return SimpleNamespace(stdout='')

        with patch('scripts.backup_postgres_to_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaises(subprocess.TimeoutExpired):
                run_backup(self._config(), now=datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc))

        destinations = [command[-1] for command in commands if command[0] == 'rclone' and command[1] == 'copyto']
        self.assertTrue(any(destination.endswith('.dump.age') for destination in destinations))
        self.assertFalse(any(destination.endswith('.receipt.json') for destination in destinations))
        self.assertFalse(any(destination.endswith('backup-rpo-manifest.json') for destination in destinations))
        self.assertFalse(any('backup-complete-' in destination for destination in destinations))
