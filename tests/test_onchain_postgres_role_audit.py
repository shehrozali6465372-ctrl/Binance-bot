import unittest
import sys
import types
from unittest.mock import patch

from scripts.audit_onchain_postgres_roles import (
    ASSOCIATION_TABLES, audit_association_role_boundary, open_postgres_readonly,
)


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


class FakeConnection:
    def __init__(self, *, owner="schema_migrator", update=False, delete=False,
                 truncate=False, member=False, missing=()):
        self.owner = owner
        self.update = update
        self.delete = delete
        self.truncate = truncate
        self.member = member
        self.missing = set(missing)
        self.queries = []

    def execute(self, query, params):
        self.queries.append((query, params))
        if "FROM pg_roles" in query:
            return FakeResult([{"rolname": name} for name in params[0] if name not in self.missing])
        if "pg_has_role" in query:
            return FakeResult([{"is_member": self.member}])
        if "FROM pg_class" in query:
            return FakeResult([
                {"table_name": table, "owner": self.owner,
                 "can_update": self.update, "can_delete": self.delete,
                 "can_truncate": self.truncate}
                for table in ASSOCIATION_TABLES
            ])
        raise AssertionError("unexpected SQL")


class OnChainPostgresRoleAuditTests(unittest.TestCase):
    def test_accepts_distinct_owner_and_read_append_only_application_role(self):
        connection = FakeConnection()
        report = audit_association_role_boundary(
            connection, migration_role="schema_migrator", application_role="onchain_app",
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(len(report["tables"]), 2)
        self.assertTrue(all(row["status"] == "PASS" for row in report["tables"]))
        self.assertTrue(any("has_table_privilege" in query and "TRUNCATE" in query for query, _ in connection.queries))

    def test_rejects_application_role_with_update_delete_or_truncate(self):
        for privilege in ("update", "delete", "truncate"):
            with self.subTest(privilege=privilege):
                connection = FakeConnection(**{privilege: True})
                report = audit_association_role_boundary(
                    connection, migration_role="schema_migrator", application_role="onchain_app",
                )
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(any(row["status"] == "FAIL" for row in report["tables"]))

    def test_rejects_wrong_table_owner_and_owner_role_membership(self):
        for connection in (FakeConnection(owner="onchain_app"), FakeConnection(member=True)):
            report = audit_association_role_boundary(
                connection, migration_role="schema_migrator", application_role="onchain_app",
            )
            self.assertEqual(report["status"], "FAIL")

    def test_postgres_connection_is_set_read_only_and_closed_on_setup_failure(self):
        class Connection:
            def __init__(self, fail=False): self.statements = []; self.closed = False; self.fail = fail
            def execute(self, statement):
                self.statements.append(statement)
                if self.fail: raise RuntimeError("read-only setup failed")
            def close(self): self.closed = True
        connection = Connection()
        fake = types.ModuleType("psycopg")
        fake.connect = lambda *args, **kwargs: connection
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        with patch.dict(sys.modules, {"psycopg": fake, "psycopg.rows": rows}):
            self.assertIs(open_postgres_readonly("postgresql://example.invalid/db"), connection)
        self.assertEqual(connection.statements, ["SET TRANSACTION READ ONLY"])
        self.assertFalse(connection.closed)
        failed = Connection(fail=True)
        fake = types.ModuleType("psycopg")
        fake.connect = lambda *args, **kwargs: failed
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        with patch.dict(sys.modules, {"psycopg": fake, "psycopg.rows": rows}):
            with self.assertRaisesRegex(RuntimeError, "read-only setup failed"):
                open_postgres_readonly("postgresql://example.invalid/db")
        self.assertTrue(failed.closed)

    def test_rejects_same_or_missing_roles_before_table_inspection(self):
        connection = FakeConnection(missing=("missing",))
        with self.assertRaisesRegex(ValueError, "must be distinct"):
            audit_association_role_boundary(
                connection, migration_role="same", application_role="same",
            )
        with self.assertRaisesRegex(ValueError, "do not exist"):
            audit_association_role_boundary(
                connection, migration_role="missing", application_role="onchain_app",
            )
        self.assertFalse(any("FROM pg_class" in query for query, _ in connection.queries))


if __name__ == "__main__":
    unittest.main()
