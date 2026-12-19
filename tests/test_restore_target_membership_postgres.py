"""Real PostgreSQL proof for disposable restore owner-membership policy (PG16/18)."""

import os
import unittest


class RestoreTargetMembershipPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.environ.get("TEST_POSTGRES_DSN")
        if not dsn:
            raise unittest.SkipTest("TEST_POSTGRES_DSN is required for PostgreSQL integration")
        try:
            import psycopg
            from psycopg import sql
            from psycopg.conninfo import make_conninfo
        except ImportError as exc:  # pragma: no cover - CI installs psycopg
            raise unittest.SkipTest("psycopg is required for PostgreSQL integration") from exc

        from scripts.restore_postgres_from_b2 import restore_target_check_sql

        cls.psycopg = psycopg
        cls.sql = sql
        cls.dsn = dsn
        cls.make_conninfo = make_conninfo
        cls.check_sql = restore_target_check_sql()
        suffix = str(os.getpid())
        cls.owner_role = f"restore_owner_probe_{suffix}"
        cls.unexpected_role = f"restore_unexpected_probe_{suffix}"
        cls.database = f"restore_owner_db_probe_{suffix}"

        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(sql.Identifier(cls.owner_role)))
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(cls.unexpected_role)))
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(cls.database), sql.Identifier(cls.owner_role)))

        cls.target_dsn = make_conninfo(dsn, dbname=cls.database)

    @classmethod
    def tearDownClass(cls):
        if not getattr(cls, "dsn", None):
            return
        with cls.psycopg.connect(cls.dsn, autocommit=True) as admin:
            admin.execute(cls.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(cls.sql.Identifier(cls.database)))
            admin.execute(cls.sql.SQL("DROP ROLE IF EXISTS {}").format(cls.sql.Identifier(cls.owner_role)))
            admin.execute(cls.sql.SQL("DROP ROLE IF EXISTS {}").format(cls.sql.Identifier(cls.unexpected_role)))

    def probe(self):
        with self.psycopg.connect(self.target_dsn, autocommit=True) as connection:
            connection.execute(self.sql.SQL("SET ROLE {}").format(self.sql.Identifier(self.owner_role)))
            self.assertEqual(connection.execute("SELECT current_user").fetchone()[0], self.owner_role)
            return connection.execute(self.check_sql).fetchone()[0].split("\t")

    def test_database_owner_implicit_membership_is_allowed_but_unexpected_membership_is_rejected(self):
        owner_membership = self.probe()
        self.assertEqual(owner_membership[0], self.database)
        self.assertEqual(owner_membership[1], self.owner_role)
        self.assertEqual(owner_membership[2], "0")
        self.assertEqual(owner_membership[3:8], ["false"] * 5)
        self.assertEqual(owner_membership[8], "true")
        self.assertEqual(owner_membership[9], "true")

        with self.psycopg.connect(self.dsn, autocommit=True) as admin:
            admin.execute(self.sql.SQL("GRANT {} TO {}").format(
                self.sql.Identifier(self.unexpected_role), self.sql.Identifier(self.owner_role)
            ))

        unexpected_membership = self.probe()
        self.assertEqual(unexpected_membership[8], "false")


if __name__ == "__main__":
    unittest.main()
