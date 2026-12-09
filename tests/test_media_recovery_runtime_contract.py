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

    def test_runtime_dependencies_cover_psycopg_crypto_and_image_engine(self):
        requirements = Path('requirements-onchain-postgres.txt').read_text()
        self.assertIn('-r requirements-announcement-importer.txt', requirements)
        self.assertRegex(requirements, r'(?m)^Pillow(?:[<=>!~].*)?$')
        base = Path('requirements-announcement-importer.txt').read_text()
        self.assertRegex(base, r'(?m)^psycopg\[binary\]')
        self.assertRegex(requirements, r'(?m)^cryptography')
