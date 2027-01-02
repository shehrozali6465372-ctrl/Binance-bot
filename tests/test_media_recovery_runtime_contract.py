import unittest
from pathlib import Path


class MediaRecoveryRuntimeContractTests(unittest.TestCase):
    def test_recovery_script_uses_short_budget_status_only_poller(self):
        script = Path('scripts/recover_media_upload_tickets.py').read_text()
        self.assertIn('poll_fn=ImageUploader().poll_media_upload_ticket_for_recovery', script)
        self.assertIn('reconcile_in_flight_media_uploads', script)
        self.assertIn('verify_production_publication_migrations', script)
        self.assertIn('allowed_host=allowed_host', script)
        self.assertNotIn('verify_publication_postgres_migrations(dsn)', script)

    def test_b2_key_provisioning_uses_patched_cryptography(self):
        workflow = Path('.github/workflows/provision-b2-readonly-verifier-key.yml').read_text()
        self.assertIn("cryptography==51.0.1", workflow)
        self.assertNotIn("cryptography==44.0.2", workflow)

    def test_runtime_dependencies_cover_psycopg_crypto_and_image_engine(self):
        requirements = Path('requirements-onchain-postgres.txt').read_text()
        self.assertIn('-r requirements-announcement-importer.txt', requirements)
        self.assertRegex(requirements, r'(?m)^Pillow>=13\.0\.0,<14$')
        base = Path('requirements-announcement-importer.txt').read_text()
        self.assertRegex(base, r'(?m)^psycopg\[binary\]')
        patched_crypto_constraint = r'(?m)^cryptography>=50\.0\.0,<52$'
        self.assertRegex(base, patched_crypto_constraint)
        self.assertRegex(requirements, patched_crypto_constraint)
