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
        cls.backup_reader_role = f"backup_reader_probe_{suffix}"
        cls.database = f"restore_owner_db_probe_{suffix}"
        cls.backup_database = f"backup_role_db_probe_{suffix}"

        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(sql.Identifier(cls.owner_role)))
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(cls.unexpected_role)))
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(sql.Identifier(cls.backup_reader_role)))
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0").format(sql.Identifier(cls.database), sql.Identifier(cls.owner_role)))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(cls.database), sql.Identifier(cls.backup_reader_role)))
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(cls.backup_database)))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(cls.backup_database), sql.Identifier(cls.backup_reader_role)))

        cls.target_dsn = make_conninfo(dsn, dbname=cls.database)
        cls.backup_target_dsn = make_conninfo(dsn, dbname=cls.backup_database)
        with psycopg.connect(cls.backup_target_dsn, autocommit=True) as admin:
            admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            admin.execute("CREATE SCHEMA backup_probe")
            admin.execute("CREATE TABLE backup_probe.data (id integer, sensitive text)")
            admin.execute(sql.SQL("GRANT USAGE ON SCHEMA backup_probe TO {}").format(sql.Identifier(cls.backup_reader_role)))
            admin.execute(sql.SQL("GRANT SELECT ON backup_probe.data TO {}").format(sql.Identifier(cls.backup_reader_role)))
        with psycopg.connect(cls.target_dsn, autocommit=True) as admin:
            admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            admin.execute("CREATE SCHEMA backup_probe")
            admin.execute("CREATE TABLE backup_probe.data (id integer, sensitive text)")
            admin.execute(sql.SQL("GRANT USAGE ON SCHEMA backup_probe TO {}").format(sql.Identifier(cls.backup_reader_role)))
            admin.execute(sql.SQL("GRANT SELECT ON backup_probe.data TO {}").format(sql.Identifier(cls.backup_reader_role)))

    @classmethod
    def tearDownClass(cls):
        if not getattr(cls, "dsn", None):
            return
        with cls.psycopg.connect(cls.dsn, autocommit=True) as admin:
            admin.execute(cls.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(cls.sql.Identifier(cls.database)))
            admin.execute(cls.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(cls.sql.Identifier(cls.backup_database)))
            admin.execute(cls.sql.SQL("DROP ROLE IF EXISTS {}").format(cls.sql.Identifier(cls.owner_role)))
            admin.execute(cls.sql.SQL("DROP ROLE IF EXISTS {}").format(cls.sql.Identifier(cls.unexpected_role)))
            admin.execute(cls.sql.SQL("DROP ROLE IF EXISTS {}").format(cls.sql.Identifier(cls.backup_reader_role)))

    def probe(self):
        with self.psycopg.connect(self.target_dsn, autocommit=True) as connection:
            connection.execute(self.sql.SQL("SET ROLE {}").format(self.sql.Identifier(self.owner_role)))
            self.assertEqual(connection.execute("SELECT current_user").fetchone()[0], self.owner_role)
            return connection.execute(self.check_sql).fetchone()[0].split("\t")

    def test_database_owner_implicit_membership_is_allowed_but_unexpected_membership_is_rejected(self):
        owner_membership = self.probe()
        if owner_membership[2] != "0":
            with self.psycopg.connect(self.target_dsn) as admin:
                relations = admin.execute(
                    "SELECT n.nspname, c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%' ORDER BY 1,2"
                ).fetchall()
                extensions = admin.execute("SELECT extname FROM pg_extension ORDER BY extname").fetchall()
                print(f"RESTORE_TARGET_DIAGNOSTIC relations={relations!r} extensions={extensions!r}")
        self.assertEqual(owner_membership[0], self.database)
        self.assertEqual(owner_membership[1], self.owner_role)
        self.assertEqual(owner_membership[2], "0")
        self.assertEqual(owner_membership[3:8], ["false"] * 5)
        self.assertEqual(owner_membership[8], "true")
        self.assertEqual(owner_membership[9], "true")
        self.assertEqual(owner_membership[10], "true")

        with self.psycopg.connect(self.dsn, autocommit=True) as admin:
            admin.execute(self.sql.SQL("GRANT {} TO {}").format(
                self.sql.Identifier(self.unexpected_role), self.sql.Identifier(self.owner_role)
            ))

        unexpected_membership = self.probe()
        self.assertEqual(unexpected_membership[8], "false")


    def test_default_privileges_make_an_otherwise_empty_restore_target_nonempty(self):
        baseline = self.probe()
        self.assertEqual(baseline[2], "0")
        self.assertEqual(baseline[10], "true")
        with self.psycopg.connect(self.dsn, autocommit=True) as admin:
            admin.execute(self.sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(
                self.sql.Identifier(self.owner_role), self.sql.Identifier(self.unexpected_role)
            ))
        try:
            result = self.probe()
            self.assertEqual(result[2], "0")
            self.assertEqual(result[10], "false")
        finally:
            with self.psycopg.connect(self.dsn, autocommit=True) as admin:
                admin.execute(self.sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public REVOKE SELECT ON TABLES FROM {}").format(
                    self.sql.Identifier(self.owner_role), self.sql.Identifier(self.unexpected_role)
                ))

    def test_backup_read_only_query_detects_column_and_large_object_write_grants(self):
        import json
        from scripts.backup_postgres_to_b2 import backup_role_check_sql
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as connection:
            connection.execute(self.sql.SQL("SET ROLE {}").format(self.sql.Identifier(self.backup_reader_role)))
            connection.execute("SET default_transaction_read_only = on")
            baseline = json.loads(connection.execute(backup_role_check_sql()).fetchone()[0])
            self.assertFalse(baseline["data_write"])
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as admin:
            admin.execute(self.sql.SQL("GRANT UPDATE (sensitive) ON backup_probe.data TO {}").format(self.sql.Identifier(self.backup_reader_role)))
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as connection:
            connection.execute(self.sql.SQL("SET ROLE {}").format(self.sql.Identifier(self.backup_reader_role)))
            connection.execute("SET default_transaction_read_only = on")
            column_write = json.loads(connection.execute(backup_role_check_sql()).fetchone()[0])
            self.assertTrue(column_write["data_write"])
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as admin:
            admin.execute(self.sql.SQL("REVOKE UPDATE (sensitive) ON backup_probe.data FROM {}").format(self.sql.Identifier(self.backup_reader_role)))
            lo_oid = admin.execute("SELECT lo_create(0)").fetchone()[0]
            admin.execute(self.sql.SQL("GRANT UPDATE ON LARGE OBJECT {} TO {}").format(self.sql.Literal(lo_oid), self.sql.Identifier(self.backup_reader_role)))
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as connection:
            connection.execute(self.sql.SQL("SET ROLE {}").format(self.sql.Identifier(self.backup_reader_role)))
            connection.execute("SET default_transaction_read_only = on")
            large_object_write = json.loads(connection.execute(backup_role_check_sql()).fetchone()[0])
            self.assertTrue(large_object_write["data_write"])
        with self.psycopg.connect(self.backup_target_dsn, autocommit=True) as admin:
            admin.execute("SELECT lo_unlink(%s)", (lo_oid,))


if __name__ == "__main__":
    unittest.main()
