"""Least-privilege runtime grants for the production-only CMS importer role."""
from __future__ import annotations
import re
import unittest
from pathlib import Path
from layer1.onchain_postgres import _split_sql_statements

ROOT = Path(__file__).resolve().parents[1]
GRANTS_SQL = ROOT / "scripts" / "production" / "announcement_importer_prod_runtime_grants.sql"


class ProductionAnnouncementImporterGrantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = GRANTS_SQL.read_text(encoding="utf-8")
        # The generic migration splitter intentionally rejects procedural DO blocks.
        # Parse the ordinary transaction statements separately and assert the DO guard
        # directly against the raw SQL source in its dedicated test.
        ordinary_sql = re.sub(r"(?is)\bDO\s+\$\$.*?\$\$\s*;", "", cls.source)
        cls.statements = [" ".join(item.split()).upper() for item in _split_sql_statements(ordinary_sql)]

    def test_uses_migrator_owner_boundary_and_transaction(self):
        self.assertEqual(self.statements[0], "BEGIN")
        self.assertIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO NEONDB_OWNER WITH SET TRUE, INHERIT FALSE", self.statements)
        self.assertIn("SET LOCAL ROLE BINANCE_PUBLISHER_MIGRATOR", self.statements)
        self.assertIn("REVOKE BINANCE_PUBLISHER_MIGRATOR FROM NEONDB_OWNER", self.statements)
        self.assertEqual(self.statements[-1], "COMMIT")

    def test_revokes_broad_existing_importer_rights_before_granting_curated_reads(self):
        self.assertTrue(any("REVOKE ALL PRIVILEGES ON SCHEMA PUBLIC FROM BINANCE_ANNOUNCEMENT_IMPORTER_PROD" in item for item in self.statements))
        self.assertTrue(any("REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA PUBLIC FROM BINANCE_ANNOUNCEMENT_IMPORTER_PROD" in item for item in self.statements))
        self.assertTrue(any("REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA PUBLIC FROM BINANCE_ANNOUNCEMENT_IMPORTER_PROD" in item for item in self.statements))
        self.assertTrue(any("GRANT USAGE ON SCHEMA PUBLIC TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD" in item for item in self.statements))

    def test_schema_acl_changes_run_as_database_owner_before_switching_to_migrator(self):
        schema_revoke = self.statements.index(
            "REVOKE ALL PRIVILEGES ON SCHEMA PUBLIC FROM BINANCE_ANNOUNCEMENT_IMPORTER_PROD"
        )
        schema_grant = self.statements.index(
            "GRANT USAGE ON SCHEMA PUBLIC TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD"
        )
        set_migrator = self.statements.index("SET LOCAL ROLE BINANCE_PUBLISHER_MIGRATOR")
        table_revoke = self.statements.index(
            "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA PUBLIC FROM BINANCE_ANNOUNCEMENT_IMPORTER_PROD"
        )
        self.assertLess(schema_revoke, set_migrator)
        self.assertLess(schema_grant, set_migrator)
        self.assertLess(set_migrator, table_revoke)

    def test_bootstrap_admin_only_membership_is_retained_without_owner_set_or_inherit(self):
        normalized = " ".join(self.source.upper().split())
        compact = "".join(normalized.split())
        revoke = normalized.index("REVOKE BINANCE_PUBLISHER_MIGRATOR FROM NEONDB_OWNER")
        guard = normalized.index("DO $$")
        commit = normalized.rindex("COMMIT;")
        self.assertIn("FROM PG_AUTH_MEMBERS", normalized[guard:commit])
        self.assertIn("GRANTOR.ROLNAME='CLOUD_ADMIN'", compact)
        self.assertIn("ADMIN_OPTIONISTRUE", compact)
        self.assertIn("INHERIT_OPTIONISFALSE", compact)
        self.assertIn("SET_OPTIONISFALSE", compact)
        self.assertIn("PG_HAS_ROLE('NEONDB_OWNER','BINANCE_PUBLISHER_MIGRATOR','SET')", compact)
        self.assertIn("PG_HAS_ROLE('NEONDB_OWNER','BINANCE_PUBLISHER_MIGRATOR','USAGE')", compact)
        self.assertNotIn("PG_HAS_ROLE('NEONDB_OWNER','BINANCE_PUBLISHER_MIGRATOR','MEMBER')", compact)
        self.assertIn("RAISE EXCEPTION", normalized[guard:commit])
        self.assertLess(revoke, guard)
        self.assertLess(guard, commit)

    def test_only_grants_select_on_the_two_cms_importer_ledgers(self):
        grants = [item for item in self.statements if item.startswith("GRANT ") and "TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD" in item]
        self.assertEqual(grants, [
            "GRANT USAGE ON SCHEMA PUBLIC TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD",
            "GRANT SELECT ON TABLE PUBLIC.BINANCE_ANNOUNCEMENT_EVENTS, PUBLIC.BINANCE_ANNOUNCEMENT_RECEIPT_OBSERVATIONS TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD",
        ])
        self.assertNotIn("PASSWORD", self.source.upper())
        self.assertNotIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_ANNOUNCEMENT_IMPORTER_PROD", "\n".join(self.statements))


if __name__ == "__main__":
    unittest.main()
