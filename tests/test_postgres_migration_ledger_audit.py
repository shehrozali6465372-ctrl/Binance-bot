import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.audit_postgres_migration_ledger import audit_migration_ledger


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def execute(self, query, params=()):
        self.queries.append((query, params))
        return FakeResult(self.rows)


class PostgresMigrationLedgerAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.onchain = self.root / "onchain"
        self.publication = self.root / "publication"
        self.onchain.mkdir()
        self.publication.mkdir()
        self.files = {
            self.onchain / "0001_onchain.sql": "CREATE TABLE onchain_items(id TEXT);\n",
            self.onchain / "0002_associations.sql": "CREATE TABLE associations(id TEXT);\n",
            self.publication / "0001_publication.sql": "CREATE TABLE publication_items(id TEXT);\n",
        }
        for path, content in self.files.items():
            path.write_text(content, encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def _ledger(self, files=None):
        selected = files if files is not None else self.files
        return [
            {"version": path.name, "checksum": hashlib.sha256(content.encode()).hexdigest()}
            for path, content in selected.items()
        ]

    def test_passes_when_all_source_and_ledger_checksums_match(self):
        connection = FakeConnection(self._ledger())
        report = audit_migration_ledger(connection, (self.onchain, self.publication))
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["source_migration_count"], 3)
        self.assertEqual(report["ledger_migration_count"], 3)
        self.assertEqual(connection.queries[0][0].split()[0:2], ["SELECT", "version,"])

    def test_fails_for_source_migration_missing_from_database_ledger(self):
        ledger = self._ledger()
        ledger.pop()
        report = audit_migration_ledger(FakeConnection(ledger), (self.onchain, self.publication))
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["missing_applied"], ["0001_publication.sql"])

    def test_fails_for_applied_ledger_entry_missing_from_source(self):
        ledger = self._ledger() + [{"version": "0002_removed_legacy.sql", "checksum": "a" * 64}]
        report = audit_migration_ledger(FakeConnection(ledger), (self.onchain, self.publication))
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["orphaned_ledger_entries"], ["0002_removed_legacy.sql"])

    def test_fails_for_checksum_mismatch(self):
        ledger = self._ledger()
        ledger[0]["checksum"] = "0" * 64
        report = audit_migration_ledger(FakeConnection(ledger), (self.onchain, self.publication))
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["checksum_mismatches"], ["0001_onchain.sql"])

    def test_rejects_duplicate_source_migration_names(self):
        duplicate = self.root / "duplicate"
        duplicate.mkdir()
        (duplicate / "0001_onchain.sql").write_text("different", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate migration filename"):
            audit_migration_ledger(FakeConnection(self._ledger()), (self.onchain, duplicate))


if __name__ == "__main__":
    unittest.main()
