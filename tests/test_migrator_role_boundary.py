import inspect
import unittest

from scripts.production_db_connection_acceptance import (
    audit_connection,
    audit_migrator_role_boundary,
)


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class FakeRoleCatalogConnection:
    def __init__(self, *, role_overrides=None, memberships=None, missing_roles=()):
        role_overrides = role_overrides or {}
        base_roles = {
            "binance_publisher_migrator": (
                "binance_publisher_migrator", False, True, False, False, False, False, False
            ),
            "binance_publisher_migration_login": (
                "binance_publisher_migration_login", True, False, False, False, False, False, False
            ),
            "binance_publisher_app": (
                "binance_publisher_app", True, True, False, False, False, False, False
            ),
        }
        self.roles = [
            tuple(role_overrides.get(name, base_roles[name]))
            for name in base_roles
            if name not in set(missing_roles)
        ]
        self.memberships = list(memberships) if memberships is not None else [
            (
                "binance_publisher_migration_login",
                "binance_publisher_migrator",
                "neondb_owner",
                False,
                False,
                True,
            )
        ]
        self.queries = []

    def execute(self, query, params=()):
        self.queries.append((query, params))
        normalized = " ".join(query.split())
        if "FROM pg_roles" in normalized and "rolinherit" in normalized:
            return FakeResult(self.roles)
        if "FROM pg_auth_members" in normalized and "membership.grantor" in normalized:
            return FakeResult(self.memberships)
        raise AssertionError(f"unexpected role-boundary query: {normalized}")


class MigratorRoleGrantorBoundaryTests(unittest.TestCase):
    def audit(self, connection=None, **kwargs):
        connection = connection or FakeRoleCatalogConnection(**kwargs)
        return audit_migrator_role_boundary(connection), connection

    def test_accepts_no_login_migrator_and_owner_granted_set_only_membership(self):
        report, connection = self.audit()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["membership_grantor"], "neondb_owner")
        self.assertTrue(any(
            "pg_auth_members" in query and "membership.grantor" in query
            for query, _ in connection.queries
        ))

    def test_rejects_cloud_admin_as_migrator_membership_grantor(self):
        report, _ = self.audit(memberships=[(
            "binance_publisher_migration_login",
            "binance_publisher_migrator",
            "cloud_admin",
            False,
            False,
            True,
        )])
        self.assertEqual(report["status"], "FAIL")
        self.assertIn(
            "MIGRATOR_MEMBERSHIP_GRANTOR_NOT_APPROVED:cloud_admin",
            report["violations"],
        )

    def test_rejects_migrator_membership_in_any_other_role(self):
        memberships = [
            (
                "binance_publisher_migration_login",
                "binance_publisher_migrator",
                "neondb_owner",
                False,
                False,
                True,
            ),
            (
                "binance_publisher_migrator",
                "cloud_admin",
                "neondb_owner",
                False,
                False,
                True,
            ),
        ]
        report, _ = self.audit(memberships=memberships)
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("MIGRATOR_ROLE_MUST_NOT_BE_MEMBER_OF_ANY_OTHER_ROLE", report["violations"])

    def test_rejects_migration_login_membership_in_any_other_role(self):
        memberships = [
            (
                "binance_publisher_migration_login",
                "binance_publisher_migrator",
                "neondb_owner",
                False,
                False,
                True,
            ),
            (
                "binance_publisher_migration_login",
                "cloud_admin",
                "neondb_owner",
                False,
                False,
                True,
            ),
        ]
        report, _ = self.audit(memberships=memberships)
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("MIGRATION_LOGIN_MUST_ONLY_BE_MEMBER_OF_MIGRATOR", report["violations"])

    def test_rejects_legacy_owner_or_application_membership_in_migrator(self):
        for member in ("binance_publisher_owner", "binance_publisher_app"):
            with self.subTest(member=member):
                report, _ = self.audit(memberships=[(
                    member,
                    "binance_publisher_migrator",
                    "neondb_owner",
                    False,
                    False,
                    True,
                )])
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(report["violations"])

    def test_rejects_admin_inherit_or_missing_set_membership_options(self):
        memberships = (
            ("binance_publisher_migration_login", "binance_publisher_migrator", "neondb_owner", True, False, True),
            ("binance_publisher_migration_login", "binance_publisher_migrator", "neondb_owner", False, True, True),
            ("binance_publisher_migration_login", "binance_publisher_migrator", "neondb_owner", False, False, False),
        )
        for membership in memberships:
            with self.subTest(membership=membership):
                report, _ = self.audit(memberships=[membership])
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(report["violations"])

    def test_rejects_wrong_role_login_inherit_and_elevated_attributes(self):
        cases = (
            {"binance_publisher_migrator": ("binance_publisher_migrator", True, True, False, False, False, False, False)},
            {"binance_publisher_migration_login": ("binance_publisher_migration_login", False, False, False, False, False, False, False)},
            {"binance_publisher_migration_login": ("binance_publisher_migration_login", True, True, False, False, False, False, False)},
            {"binance_publisher_app": ("binance_publisher_app", True, True, True, False, False, False, False)},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                report, _ = self.audit(role_overrides=overrides)
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(report["violations"])

    def test_rejects_missing_migration_roles_or_membership(self):
        cases = (
            {"missing_roles": ("binance_publisher_migrator",)},
            {"missing_roles": ("binance_publisher_migration_login",)},
            {"memberships": []},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                report, _ = self.audit(**kwargs)
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(report["violations"])

    def test_publisher_acceptance_includes_migrator_boundary_report(self):
        source = inspect.getsource(audit_connection)
        self.assertIn("audit_migrator_role_boundary(connection)", source)
        self.assertIn('violations.extend(migrator_role_boundary["violations"])', source)
        self.assertIn('"migrator_role_boundary": migrator_role_boundary', source)

    def test_audit_uses_read_only_role_catalog_selects(self):
        report, connection = self.audit()
        self.assertEqual(report["status"], "PASS")
        for query, _ in connection.queries:
            normalized = " ".join(query.split()).upper()
            self.assertTrue(normalized.startswith("SELECT"))
            self.assertNotRegex(normalized, r"\b(INSERT|UPDATE|DELETE|GRANT|REVOKE|ALTER|DROP)\b")


if __name__ == "__main__":
    unittest.main()
