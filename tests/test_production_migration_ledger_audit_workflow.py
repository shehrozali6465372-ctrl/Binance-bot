from pathlib import Path
import unittest


class ProductionMigrationLedgerAuditWorkflowTests(unittest.TestCase):
    def test_manual_workflow_runs_read_only_production_profile_against_production_dsn(self):
        path = Path('.github/workflows/production-migration-ledger-audit.yml')
        self.assertTrue(path.is_file(), 'dedicated production ledger audit workflow must exist')
        source = path.read_text()
        self.assertIn('workflow_dispatch:', source)
        self.assertIn('POSTGRES_DSN: ${{ secrets.POSTGRES_DSN }}', source)
        self.assertIn('PGSSLROOTCERT: /etc/ssl/certs/ca-certificates.crt', source)
        self.assertIn('scripts/audit_postgres_migration_ledger.py --profile production', source)
        self.assertIn('persist-credentials: false', source)
        self.assertNotIn('--apply', source)
        self.assertNotIn('DATABASE_URL:', source)

    def test_ledger_audit_script_uses_read_only_connection_helper(self):
        source = Path('scripts/audit_postgres_migration_ledger.py').read_text()
        self.assertIn('open_postgres_readonly', source)
        self.assertIn('PRODUCTION_MIGRATION_DIRS', source)


if __name__ == '__main__':
    unittest.main()
