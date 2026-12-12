"""Least-privilege runtime grants for fresh migrator-owned PostgreSQL schemas."""
from __future__ import annotations
import re
import unittest
from pathlib import Path
from scripts.audit_onchain_postgres_roles import AUDIT_SEQUENCES, REQUIRED_TABLE_PRIVILEGES
from layer1.onchain_postgres import _split_sql_statements

ROOT = Path(__file__).resolve().parents[1]
GRANTS_SQL = ROOT / "scripts" / "production" / "fresh_migration_runtime_grants.sql"

class FreshMigrationRuntimeGrantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = GRANTS_SQL.read_text(encoding="utf-8")
        cls.statements = _split_sql_statements(cls.source)

    def test_table_grants_exactly_match_read_only_role_audit_contract(self):
        actual = {}
        for statement in self.statements:
            match = re.fullmatch(r'GRANT (.+) ON TABLE public\."([^"]+)" TO binance_publisher_app', statement, re.I)
            if match:
                actual[match.group(2)] = {p.strip().upper() for p in match.group(1).split(',')}
        expected = {table: set(privileges) for table, privileges in REQUIRED_TABLE_PRIVILEGES.items()}
        self.assertEqual(actual, expected)

    def test_sequence_grants_exactly_match_role_audit_contract(self):
        rows = [s for s in self.statements if s.upper().startswith('GRANT SELECT, USAGE ON SEQUENCE ')]
        self.assertEqual(len(rows), 1)
        match = re.fullmatch(r'GRANT SELECT, USAGE ON SEQUENCE (.+) TO binance_publisher_app', rows[0], re.I)
        self.assertIsNotNone(match)
        actual = {x.strip().removeprefix('public.').strip('"') for x in match.group(1).split(',')}
        self.assertEqual(actual, set(AUDIT_SEQUENCES))

    def test_backup_reader_gets_read_only_default_privileges_for_migrator_owned_objects(self):
        normalized = "\n".join(" ".join(statement.split()) for statement in self.statements).upper()
        self.assertIn(
            "ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_MIGRATOR IN SCHEMA PUBLIC "
            "GRANT SELECT ON TABLES TO BINANCE_BACKUP_READER",
            normalized,
        )
        self.assertIn(
            "ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_MIGRATOR IN SCHEMA PUBLIC "
            "GRANT SELECT ON SEQUENCES TO BINANCE_BACKUP_READER",
            normalized,
        )
        self.assertNotIn("GRANT INSERT ON TABLES TO BINANCE_BACKUP_READER", normalized)
        self.assertNotIn("GRANT UPDATE ON TABLES TO BINANCE_BACKUP_READER", normalized)
        self.assertNotIn("GRANT USAGE ON SEQUENCES TO BINANCE_BACKUP_READER", normalized)
        self.assertIn("GRANT SELECT ON ALL TABLES IN SCHEMA PUBLIC TO BINANCE_BACKUP_READER", normalized)
        self.assertIn("GRANT SELECT ON ALL SEQUENCES IN SCHEMA PUBLIC TO BINANCE_BACKUP_READER", normalized)

    def test_role_switch_and_all_grants_are_enclosed_in_one_explicit_transaction(self):
        self.assertEqual(self.statements[0].upper(), "BEGIN")
        self.assertEqual(self.statements[-1].upper(), "COMMIT")
        role_switch = self.statements.index("SET LOCAL ROLE binance_publisher_migrator")
        self.assertGreater(role_switch, 0)
        self.assertLess(role_switch, len(self.statements) - 1)
        self.assertTrue(all(
            index > role_switch and index < len(self.statements) - 1
            for index, statement in enumerate(self.statements)
            if statement.upper().startswith(("GRANT ", "ALTER DEFAULT PRIVILEGES "))
        ))

    def test_script_is_safe_for_fresh_migrator_owned_layout(self):
        upper = '\\n'.join(self.statements).upper()
        self.assertIn('SET LOCAL ROLE BINANCE_PUBLISHER_MIGRATOR', upper)
        self.assertNotIn('ALTER TABLE', upper)
        self.assertNotIn('ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_MIGRATOR IN SCHEMA PUBLIC GRANT ALL', upper)
        self.assertNotIn('ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_MIGRATOR IN SCHEMA PUBLIC GRANT INSERT', upper)
        self.assertNotIn('GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_PUBLISHER_OWNER', upper)
        self.assertNotIn('REVOKE SET OPTION', upper)
        self.assertNotIn('PASSWORD', upper)

if __name__ == '__main__':
    unittest.main()
