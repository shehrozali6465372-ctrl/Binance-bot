import unittest

from scripts.pg18_application_login_acceptance import (
    acceptance_sql, validate_config, validate_acceptance_row,
)


class PG18ApplicationLoginAcceptanceTests(unittest.TestCase):
    def dsn(self, **changes):
        values = {
            "user": "binance_publisher_app",
            "host": "ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech",
            "database": "binance_pg18_role_restore_acceptance_20261230",
            "query": "sslmode=verify-full&channel_binding=require",
        }
        values.update(changes)
        return f"postgresql://{values['user']}:pw@{values['host']}/{values['database']}?{values['query']}"

    def test_accepts_only_pinned_application_role_dsn(self):
        validate_config({"dsn": self.dsn()})

    def test_rejects_wrong_target_or_role(self):
        for dsn in (
            self.dsn(host="wrong.example"),
            self.dsn(database="other"),
            self.dsn(user="binance_publisher_migration_login"),
            self.dsn(query="sslmode=require&channel_binding=require"),
            self.dsn(query="sslmode=verify-full"),
            self.dsn(host="ep-noisy-cake-bredjxqk-pooler.c-6.ap-southeast-1.aws.neon.tech"),
        ):
            with self.subTest(dsn=dsn), self.assertRaises(ValueError):
                validate_config({"dsn": dsn})

    def test_rejects_duplicate_tls_security_parameters(self):
        for query in (
            "sslmode=verify-full&sslmode=disable&channel_binding=require",
            "sslmode=verify-full&channel_binding=require&channel_binding=disable",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_config({"dsn": self.dsn(query=query)})

    def row(self, **changes):
        row = {
            "database_name": "binance_pg18_role_restore_acceptance_20261230",
            "role_name": "binance_publisher_app",
            "server_version_num": 180007,
            "login": True, "superuser": False, "createdb": False,
            "createrole": False, "replication": False, "bypassrls": False,
            "inherit": False, "app_is_migrator_member": False,
            "schema_usage": True, "schema_create": False,
        }
        row.update(changes)
        return row

    def test_accepts_authenticated_application_role_on_populated_pg18(self):
        validate_acceptance_row(self.row())

    def test_rejects_wrong_identity_version_or_privileges(self):
        for key, value in (
            ("database_name", "other"), ("role_name", "binance_publisher_migration_login"),
            ("server_version_num", 170009), ("login", False), ("superuser", True),
            ("createdb", True), ("createrole", True), ("replication", True),
            ("bypassrls", True), ("inherit", True),
            ("app_is_migrator_member", True), ("schema_usage", False),
            ("schema_create", True),
        ):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                validate_acceptance_row(self.row(**{key: value}))

    def test_sql_checks_database_identity_and_application_role_boundaries(self):
        sql = acceptance_sql()
        self.assertIn("current_database()", sql)
        self.assertIn("current_user", sql)
        self.assertIn("pg_has_role(current_user, 'binance_publisher_migrator', 'MEMBER')", sql)
        self.assertIn("has_schema_privilege(current_user, current_schema(), 'USAGE')", sql)
        self.assertIn("has_schema_privilege(current_user, current_schema(), 'CREATE')", sql)

    def test_workflow_is_manual_owner_only_and_uses_dedicated_secret(self):
        from pathlib import Path
        workflow = Path(".github/workflows/manual-pg18-application-login-acceptance.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("name: backup-restore", workflow)
        self.assertIn("secrets.PG18_APPLICATION_ACCEPTANCE_DSN", workflow)
        self.assertIn("github.triggering_actor", workflow)
        self.assertIn("python scripts/pg18_application_login_acceptance.py", workflow)
        self.assertNotIn("restore_postgres_from_b2.py", workflow)
        self.assertNotIn("workflow_call:", workflow)


if __name__ == "__main__":
    unittest.main()
