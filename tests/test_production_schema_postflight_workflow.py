from pathlib import Path
import os
import subprocess
import sys
import unittest


class ProductionSchemaPostflightWorkflowTests(unittest.TestCase):
    def test_manual_workflow_is_default_branch_only_and_read_only(self):
        path = Path(".github/workflows/production-schema-postflight-audit.yml")
        self.assertTrue(path.is_file())
        source = path.read_text()
        self.assertIn("workflow_dispatch:", source)
        self.assertIn("refs/heads/$DEFAULT_BRANCH", source)
        self.assertIn("POSTGRES_DSN: ${{ secrets.POSTGRES_DSN }}", source)
        self.assertIn("PGSSLROOTCERT: /etc/ssl/certs/ca-certificates.crt", source)
        self.assertIn("scripts/audit_postgres_schema_postflight.py", source)
        self.assertIn("persist-credentials: false", source)
        self.assertNotIn("--apply", source)
        self.assertNotIn("DATABASE_URL:", source)
        self.assertNotIn("workflow_run:", source)

    def test_schema_audit_validates_exact_production_dsn_and_live_connection_identity(self):
        source = Path("scripts/audit_postgres_schema_postflight.py").read_text()
        self.assertIn("validate_dsn_metadata(\"POSTGRES_DSN\", args.postgres_dsn)", source)
        self.assertIn("assert_production_connection_identity(connection, metadata)", source)
        self.assertIn("current_database()", source)
        self.assertIn("current_user", source)
        self.assertIn("transaction_read_only", source)
        self.assertIn("ssl_in_use", source)
        self.assertIn("pg_class", source)
        self.assertIn("pg_attribute", source)
        self.assertNotIn("information_schema.tables", source)
        self.assertNotIn("information_schema.columns", source)
        self.assertNotIn("information_schema.sequences", source)

    def test_schema_audit_uses_strict_read_only_connection_helper(self):
        source = Path("scripts/audit_postgres_schema_postflight.py").read_text()
        self.assertIn("open_postgres_readonly", source)
        self.assertIn("PRODUCTION_MIGRATION_DIRS", source)
        self.assertIn("READ_ONLY_SCHEMA_POSTFLIGHT_OBJECT_PRESENCE", source)
        self.assertNotIn("ALTER TABLE", source)
        self.assertNotIn("CREATE INDEX", source)
        self.assertNotIn("DROP TABLE", source)

    def test_direct_script_execution_uses_local_import_fallback(self):
        env = os.environ.copy()
        env.pop("POSTGRES_DSN", None)
        result = subprocess.run(
            [sys.executable, "scripts/audit_postgres_schema_postflight.py"],
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertNotIn("No module named 'scripts'", result.stderr)
        self.assertIn("required production PostgreSQL DSN is missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
