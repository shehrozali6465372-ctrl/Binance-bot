import json
import sqlite3
import tempfile
import unittest
import sys
import types
from unittest.mock import patch
from pathlib import Path

from scripts.audit_publication_projections import (
    audit_publication_projections, open_postgres_readonly, open_sqlite_readonly,
)


class PublicationProjectionAuditTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            CREATE TABLE publication_attempts (
                id INTEGER PRIMARY KEY, coin_symbol TEXT, status TEXT,
                remote_post_id TEXT
            );
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY, coin_symbol TEXT, metadata TEXT
            );
            CREATE TABLE post_analytics (
                id INTEGER PRIMARY KEY, remote_post_id TEXT
            );
        """)
        self.connection.executemany(
            "INSERT INTO publication_attempts VALUES (?,?,?,?)",
            [(1, "AAA", "PUBLISHED_CONFIRMED", "remote-aaa"),
             (2, "BBB", "PUBLISHED_CONFIRMED", "remote-bbb")],
        )
        self.connection.executemany(
            "INSERT INTO posts VALUES (?,?,?)",
            [(1, "AAA", json.dumps({"remote_post_id": "remote-aaa"})),
             (2, "AAA", json.dumps({"remote_post_id": "remote-aaa"}))],
        )
        self.connection.execute(
            "INSERT INTO post_analytics VALUES (1, 'remote-aaa')"
        )
        self.connection.commit()
        self.tmp = tempfile.TemporaryDirectory()
        self.history_path = Path(self.tmp.name) / "published_posts.jsonl"
        self.history_path.write_text(
            json.dumps({"symbol": "AAA", "remote_post_id": "remote-aaa"}) + "\n"
            + json.dumps({"symbol": "AAA", "remote_post_id": "remote-aaa"}) + "\n"
            + "{malformed\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.connection.close()
        self.tmp.cleanup()

    def test_sqlite_open_helper_enforces_read_only_connection(self):
        database_path = Path(self.tmp.name) / "read-only.db"
        writable = sqlite3.connect(database_path)
        writable.execute("CREATE TABLE probe(value TEXT)")
        writable.commit()
        writable.close()
        readonly = open_sqlite_readonly(database_path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                readonly.execute("INSERT INTO probe(value) VALUES ('mutation')")
        finally:
            readonly.close()

    def test_missing_projection_schema_is_reported_not_created(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE publication_attempts (
                id INTEGER PRIMARY KEY, coin_symbol TEXT, status TEXT,
                remote_post_id TEXT
            );
            INSERT INTO publication_attempts VALUES (1,'AAA','PUBLISHED_CONFIRMED','remote-aaa');
        """)
        try:
            before = connection.total_changes
            report = audit_publication_projections(
                connection, backend="sqlite", history_path=Path(self.tmp.name) / "missing.jsonl",
            )
            self.assertEqual(connection.total_changes, before)
            self.assertEqual(report["schema"]["posts"], "UNAVAILABLE")
            self.assertEqual(report["schema"]["post_analytics"], "UNAVAILABLE")
            self.assertEqual(report["attempts"][0]["posts"], "UNAVAILABLE_SCHEMA")
        finally:
            connection.close()

    def test_postgres_audit_uses_read_only_projection_queries(self):
        class FakeCursor(list):
            def fetchall(self):
                return list(self)

        class FakePostgresConnection:
            def __init__(self):
                self.queries = []

            def execute(self, query, params=None):
                self.queries.append(query)
                if "information_schema.columns" in query:
                    return FakeCursor([
                        {"table_name": "publication_attempts", "column_name": column}
                        for column in ("id", "coin_symbol", "status", "remote_post_id")
                    ] + [
                        {"table_name": "posts", "column_name": "metadata"},
                        {"table_name": "post_analytics", "column_name": "remote_post_id"},
                    ])
                if "FROM publication_attempts" in query:
                    return FakeCursor([{"id": 9, "coin_symbol": "PG", "status": "PUBLISHED_CONFIRMED",
                                        "remote_post_id": "remote-pg"}])
                if "metadata->>'remote_post_id'" in query:
                    return FakeCursor([{"remote_post_id": "remote-pg"}])
                if "FROM post_analytics" in query:
                    return FakeCursor([{"remote_post_id": "remote-pg"}])
                raise AssertionError("unexpected query")

        connection = FakePostgresConnection()
        report = audit_publication_projections(
            connection, backend="postgresql", history_path=self.history_path,
        )
        self.assertEqual(report["attempts"][0]["posts"], "PRESENT")
        self.assertEqual(report["attempts"][0]["analytics"], "PRESENT")
        self.assertTrue(any("information_schema.columns" in query for query in connection.queries))

    def test_postgres_open_helper_sets_read_only_transaction_before_audit(self):
        class FakeConnection:
            def __init__(self):
                self.queries = []
                self.closed = False
            def execute(self, query):
                self.queries.append(query)
            def close(self):
                self.closed = True

        fake_connection = FakeConnection()
        fake_psycopg = types.ModuleType("psycopg")
        fake_psycopg.connect = lambda dsn, row_factory: fake_connection
        fake_rows = types.ModuleType("psycopg.rows")
        fake_rows.dict_row = object()
        with patch.dict(sys.modules, {"psycopg": fake_psycopg, "psycopg.rows": fake_rows}):
            connection = open_postgres_readonly("postgresql://example.invalid/test")
        self.assertIs(connection, fake_connection)
        self.assertEqual(fake_connection.queries, ["SET TRANSACTION READ ONLY"])

    def test_audit_reports_missing_and_duplicate_projections_without_mutating_database(self):
        before = self.connection.total_changes
        report = audit_publication_projections(
            self.connection, backend="sqlite", history_path=self.history_path,
        )
        self.assertEqual(self.connection.total_changes, before)
        self.assertEqual(report["summary"]["confirmed_attempts"], 2)
        self.assertEqual(report["summary"]["missing_posts"], 1)
        self.assertEqual(report["summary"]["duplicate_posts"], 1)
        self.assertEqual(report["summary"]["missing_analytics"], 1)
        self.assertEqual(report["summary"]["missing_jsonl"], 1)
        self.assertEqual(report["summary"]["duplicate_jsonl"], 1)
        self.assertEqual(report["summary"]["malformed_jsonl_lines"], 1)
        first = report["attempts"][0]
        self.assertEqual(first["posts"], "DUPLICATE")
        self.assertEqual(first["analytics"], "PRESENT")
        self.assertEqual(first["jsonl"], "DUPLICATE")
        second = report["attempts"][1]
        self.assertEqual(second["posts"], "MISSING")
        self.assertEqual(second["analytics"], "MISSING")
        self.assertEqual(second["jsonl"], "MISSING")


if __name__ == "__main__":
    unittest.main()
