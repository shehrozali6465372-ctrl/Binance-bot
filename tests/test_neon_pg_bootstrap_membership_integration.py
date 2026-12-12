"""Real PostgreSQL 16+ integration test for Neon's CREATEROLE bootstrap edge."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from scripts.production_db_connection_acceptance import (
    migration_role_attribute_query,
    migration_role_attribute_violations,
)

ROOT = Path(__file__).resolve().parents[1]
GRANTS_SQL = ROOT / "scripts" / "production" / "announcement_importer_prod_runtime_grants.sql"
REMEDIATION_SQL = ROOT / "scripts" / "remediate_production_migrator_owner_membership.sql.template"


@unittest.skipUnless(
    os.environ.get("NEON_BOOTSTRAP_TEST_DSN"),
    "NEON_BOOTSTRAP_TEST_DSN is required for isolated PostgreSQL role-membership integration",
)
class NeonBootstrapMembershipIntegrationTests(unittest.TestCase):
    def test_admin_only_bootstrap_membership_survives_cms_grant_reconciliation(self):
        admin_dsn = os.environ["NEON_BOOTSTRAP_TEST_DSN"]
        admin_params = conninfo_to_dict(admin_dsn)
        owner_password = "isolated-neondb-owner-test-password"
        database = "binance_neon_bootstrap_test"
        owner_params = {**admin_params, "dbname": database, "user": "neondb_owner", "password": owner_password}

        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {database}")
            for role in (
                "binance_announcement_importer_prod",
                "binance_publisher_migration_login",
                "binance_publisher_migrator",
                "neondb_owner",
            ):
                admin.execute(f'DROP ROLE IF EXISTS "{role}"')
            admin.execute(
                sql.SQL("CREATE ROLE neondb_owner LOGIN CREATEROLE NOINHERIT PASSWORD {}")
                .format(sql.Literal(owner_password))
            )
            admin.execute("CREATE DATABASE binance_neon_bootstrap_test OWNER neondb_owner")
            admin.execute("CREATE ROLE binance_announcement_importer_prod NOLOGIN")

        try:
            with psycopg.connect(make_conninfo(**owner_params), autocommit=True) as owner:
                owner.execute(
                    "CREATE ROLE binance_publisher_migrator "
                    "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
                owner.execute("GRANT USAGE, CREATE ON SCHEMA public TO binance_publisher_migrator")
                owner.execute("GRANT ALL ON SCHEMA public TO binance_announcement_importer_prod")
                owner.execute(
                    "CREATE ROLE binance_publisher_migration_login "
                    "LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
                owner.execute(
                    "GRANT binance_publisher_migrator TO binance_publisher_migration_login "
                    "WITH INHERIT FALSE, SET TRUE"
                )
                role_attribute_rows = owner.execute(migration_role_attribute_query()).fetchall()
                role_attribute_snapshot = [
                    {
                        "role": row[0], "can_login": bool(row[1]),
                        "superuser": bool(row[2]), "createdb": bool(row[3]),
                        "createrole": bool(row[4]), "replication": bool(row[5]),
                        "bypassrls": bool(row[6]),
                    }
                    for row in role_attribute_rows
                ]
                self.assertEqual(migration_role_attribute_violations(role_attribute_snapshot), [])
                owner.execute(
                    "GRANT binance_publisher_migrator TO neondb_owner "
                    "WITH SET TRUE, INHERIT FALSE"
                )
                owner.execute("SET ROLE binance_publisher_migrator")
                owner.execute("CREATE TABLE public.binance_announcement_events (id bigint primary key)")
                owner.execute("CREATE TABLE public.binance_announcement_receipt_observations (id bigint primary key)")
                owner.execute("CREATE TABLE public.unrelated_private_table (id bigint primary key)")
                owner.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO binance_announcement_importer_prod")
                owner.execute("RESET ROLE")
                owner.execute("REVOKE binance_publisher_migrator FROM neondb_owner")

                # The Neon bootstrap ADMIN-only row is now the sole owner membership.
                before = owner.execute(
                    """SELECT grantor.rolname, membership.admin_option,
                              membership.inherit_option, membership.set_option
                       FROM pg_auth_members AS membership
                       JOIN pg_roles AS granted ON granted.oid = membership.roleid
                       JOIN pg_roles AS member ON member.oid = membership.member
                       JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
                       WHERE granted.rolname = 'binance_publisher_migrator'
                         AND member.rolname = 'neondb_owner'"""
                ).fetchall()
                self.assertEqual(before, [("cloud_admin", True, False, False)])

                owner.execute(GRANTS_SQL.read_text(encoding="utf-8"), prepare=False)

                owner_state = owner.execute(
                    """SELECT pg_has_role('neondb_owner', 'binance_publisher_migrator', 'MEMBER'),
                              pg_has_role('neondb_owner', 'binance_publisher_migrator', 'SET'),
                              pg_has_role('neondb_owner', 'binance_publisher_migrator', 'USAGE')"""
                ).fetchone()
                self.assertEqual(owner_state, (True, False, False))

                memberships = owner.execute(
                    """SELECT member.rolname, grantor.rolname, membership.admin_option,
                              membership.inherit_option, membership.set_option
                       FROM pg_auth_members AS membership
                       JOIN pg_roles AS granted ON granted.oid = membership.roleid
                       JOIN pg_roles AS member ON member.oid = membership.member
                       JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
                       WHERE granted.rolname = 'binance_publisher_migrator'
                       ORDER BY member.rolname"""
                ).fetchall()
                self.assertEqual(
                    memberships,
                    [
                        ("binance_publisher_migration_login", "neondb_owner", False, False, True),
                        ("neondb_owner", "cloud_admin", True, False, False),
                    ],
                )

                importer = "binance_announcement_importer_prod"
                for table in (
                    "binance_announcement_events",
                    "binance_announcement_receipt_observations",
                ):
                    self.assertTrue(owner.execute(
                        "SELECT has_table_privilege(%s, %s, 'SELECT')",
                        (importer, f"public.{table}"),
                    ).fetchone()[0])
                    for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                        self.assertFalse(owner.execute(
                            "SELECT has_table_privilege(%s, %s, %s)",
                            (importer, f"public.{table}", privilege),
                        ).fetchone()[0])
                self.assertFalse(owner.execute(
                    "SELECT has_table_privilege(%s, 'public.unrelated_private_table', 'SELECT')",
                    (importer,),
                ).fetchone()[0])
                self.assertTrue(owner.execute(
                    "SELECT has_schema_privilege(%s, 'public', 'USAGE')", (importer,)
                ).fetchone()[0])
                self.assertFalse(owner.execute(
                    "SELECT has_schema_privilege(%s, 'public', 'CREATE')", (importer,)
                ).fetchone()[0])
        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
                for role in (
                    "binance_announcement_importer_prod",
                    "binance_publisher_migration_login",
                    "binance_publisher_migrator",
                    "neondb_owner",
                ):
                    admin.execute(f'DROP ROLE IF EXISTS "{role}"')


    def test_legacy_remediation_targets_explicit_grantor_and_preserves_bootstrap_row(self):
        admin_dsn = os.environ["NEON_BOOTSTRAP_TEST_DSN"]
        admin_params = conninfo_to_dict(admin_dsn)
        owner_password = "isolated-legacy-owner-test-password"
        database = "binance_neon_legacy_remediation_test"
        owner_params = {**admin_params, "dbname": database, "user": "binance_publisher_owner", "password": owner_password}

        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
            for role in ("binance_publisher_migrator", "binance_publisher_owner"):
                admin.execute(f'DROP ROLE IF EXISTS "{role}"')
            admin.execute(
                sql.SQL("CREATE ROLE binance_publisher_owner LOGIN CREATEROLE NOINHERIT PASSWORD {}")
                .format(sql.Literal(owner_password))
            )
            admin.execute(f"CREATE DATABASE {database} OWNER binance_publisher_owner")

        try:
            with psycopg.connect(make_conninfo(**owner_params), autocommit=True) as owner:
                owner.execute(
                    "CREATE ROLE binance_publisher_migrator "
                    "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
                owner.execute(
                    "GRANT binance_publisher_migrator TO binance_publisher_owner "
                    "WITH SET TRUE, INHERIT FALSE"
                )

                memberships = owner.execute(
                    """SELECT grantor.rolname, membership.admin_option,
                              membership.inherit_option, membership.set_option
                       FROM pg_auth_members AS membership
                       JOIN pg_roles AS granted ON granted.oid = membership.roleid
                       JOIN pg_roles AS member ON member.oid = membership.member
                       JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
                       WHERE granted.rolname = 'binance_publisher_migrator'
                         AND member.rolname = 'binance_publisher_owner'
                       ORDER BY grantor.rolname"""
                ).fetchall()
                self.assertEqual(
                    memberships,
                    [
                        ("binance_publisher_owner", False, False, True),
                        ("cloud_admin", True, False, False),
                    ],
                )

                owner.execute(REMEDIATION_SQL.read_text(encoding="utf-8"), prepare=False)

                remaining = owner.execute(
                    """SELECT grantor.rolname, membership.admin_option,
                              membership.inherit_option, membership.set_option
                       FROM pg_auth_members AS membership
                       JOIN pg_roles AS granted ON granted.oid = membership.roleid
                       JOIN pg_roles AS member ON member.oid = membership.member
                       JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
                       WHERE granted.rolname = 'binance_publisher_migrator'
                         AND member.rolname = 'binance_publisher_owner'"""
                ).fetchall()
                self.assertEqual(remaining, [("cloud_admin", True, False, False)])
                self.assertEqual(
                    owner.execute(
                        """SELECT pg_has_role('binance_publisher_owner', 'binance_publisher_migrator', 'MEMBER'),
                                  pg_has_role('binance_publisher_owner', 'binance_publisher_migrator', 'SET'),
                                  pg_has_role('binance_publisher_owner', 'binance_publisher_migrator', 'USAGE')"""
                    ).fetchone(),
                    (True, False, False),
                )
        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
                for role in ("binance_publisher_migrator", "binance_publisher_owner"):
                    admin.execute(f'DROP ROLE IF EXISTS "{role}"')


if __name__ == "__main__":
    unittest.main()
