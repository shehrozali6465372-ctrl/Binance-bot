import os
import shutil
import subprocess
import unittest
from pathlib import Path

from scripts.verify_age_identity import verify_identity


class VerifyAgeIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path('/tmp') / f'age-verify-test-{os.getpid()}'
        self.temp.mkdir(exist_ok=True)
        self.identity = self.temp / 'identity.txt'
        self.identity.write_text('not-an-age-identity\n', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def test_rejects_missing_private_identity_without_echoing_value(self):
        with self.assertRaisesRegex(ValueError, 'private identity') as caught:
            verify_identity('', 'age1' + 'a' * 58)
        self.assertNotIn('AGE-SECRET', str(caught.exception))

    def test_rejects_invalid_identity_without_echoing_secret_or_stderr(self):
        with self.assertRaisesRegex(ValueError, 'not a valid complete AGE private identity') as caught:
            verify_identity('not-an-age-identity', 'age1' + 'a' * 58)
        self.assertNotIn('not-an-age-identity', str(caught.exception))

    def test_rejects_valid_private_identity_when_recipient_does_not_match(self):
        if not shutil.which('age-keygen'):
            self.skipTest('age-keygen is not installed')
        generated = subprocess.run(['age-keygen'], check=True, capture_output=True, text=True)
        identity = generated.stdout
        with self.assertRaisesRegex(ValueError, 'does not match'):
            verify_identity(identity, 'age1' + 'a' * 58)

    def test_accepts_valid_identity_when_public_recipient_matches(self):
        if not shutil.which('age-keygen'):
            self.skipTest('age-keygen is not installed')
        generated = subprocess.run(['age-keygen'], check=True, capture_output=True, text=True)
        identity = generated.stdout
        with self.temp.joinpath('generated-identity.txt').open('w', encoding='utf-8') as handle:
            handle.write(identity)
        derived = subprocess.run(['age-keygen', '-y', str(self.temp / 'generated-identity.txt')], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(verify_identity(identity, derived), derived)


class VerifyWorkflowSafetyTests(unittest.TestCase):
    def test_workflow_is_manual_protected_and_does_not_download_or_restore_backup(self):
        workflow = Path('.github/workflows/manual-verify-age-identity.yml').read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn('name: backup-restore', workflow)
        self.assertIn('BACKUP_AGE_IDENTITY_PROTECTED', workflow)
        self.assertIn('BACKUP_AGE_RECIPIENT', workflow)
        self.assertIn('python scripts/verify_age_identity.py', workflow)
        self.assertNotIn('B2_RESTORE_APPLICATION_KEY', workflow)
        self.assertNotIn('BACKUP_RESTORE_POSTGRES_DSN', workflow)
        self.assertNotIn('rclone', workflow)
        self.assertNotIn('pg_restore', workflow)
        self.assertNotIn('age --decrypt', workflow)


if __name__ == '__main__':
    unittest.main()
