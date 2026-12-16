import unittest
import sys
import types
from unittest.mock import patch

import scripts.audit_onchain_postgres_roles as role_audit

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
                 truncate=False, member=False, missing=(), can_create=False,
                 references=False, trigger=False, sequence_update=False,
                 schema_usage=True, sequence_usage=True, sequence_select=True,
                 missing_privileges=(), missing_update_tables=(), migration_superuser=False,
                 migration_createdb=False, migration_createrole=False,
                 migration_bypassrls=False, migration_login=False, application_superuser=False,
                 application_createdb=False, application_createrole=False,
                 application_bypassrls=False, application_login=True, migration_replication=False,
                 application_replication=False, migration_login_role_login=True,
                 migration_login_superuser=False, migration_login_createdb=False,
                 migration_login_createrole=False, migration_login_replication=False,
                 migration_login_bypassrls=False, migration_login_can_set=True,
                 migration_schema_create=True, migration_login_schema_usage=True,
                 migration_login_schema_create=False, public_grants=(),
                 default_public_grants=(), default_application_grants=(), extra_table_grants=()):
        self.owner = owner
        self.update = update
        self.delete = delete
        self.truncate = truncate
        self.member = member
        self.missing = set(missing)
        self.can_create = can_create
        self.references = references
        self.trigger = trigger
        self.sequence_update = sequence_update
        self.schema_usage = schema_usage
        self.sequence_usage = sequence_usage
        self.sequence_select = sequence_select
        self.missing_privileges = set(missing_privileges)
        self.missing_update_tables = set(missing_update_tables)
        self.public_grants = list(public_grants)
        self.default_public_grants = list(default_public_grants)
        self.default_application_grants = list(default_application_grants)
        self.extra_table_grants = list(extra_table_grants)
        self.migration_login_can_set = migration_login_can_set
        self.migration_schema_create = migration_schema_create
        self.migration_login_schema_usage = migration_login_schema_usage
        self.migration_login_schema_create = migration_login_schema_create
        self.role_flags = {
            "schema_migrator": (migration_superuser, migration_createdb, migration_createrole, migration_replication, migration_bypassrls, migration_login),
            "onchain_app": (application_superuser, application_createdb, application_createrole, application_replication, application_bypassrls, application_login),
            "schema_migration_login": (migration_login_superuser, migration_login_createdb, migration_login_createrole, migration_login_replication, migration_login_bypassrls, migration_login_role_login),
        }
        self.queries = []

    def execute(self, query, params=()):
        self.queries.append((query, params))
        if "SELECT rolname, rolsuper" in query and "FROM pg_roles" in query:
            return FakeResult([
                {"rolname": name, "rolsuper": self.role_flags[name][0],
                 "rolcreatedb": self.role_flags[name][1], "rolcreaterole": self.role_flags[name][2],
                 "rolreplication": self.role_flags[name][3], "rolbypassrls": self.role_flags[name][4],
                 "rolcanlogin": self.role_flags[name][5]}
                for name in params[0] if name not in self.missing
            ])
        if "pg_has_role" in query:
            if "'SET'" in query:
                return FakeResult([{"can_set": self.migration_login_can_set}])
            return FakeResult([{"is_member": self.member}])
        if "has_schema_privilege" in query:
            return FakeResult([{"can_usage": self.schema_usage, "can_create": self.can_create, "migration_role_schema_create": self.migration_schema_create, "migration_login_schema_usage": self.migration_login_schema_usage, "migration_login_schema_create": self.migration_login_schema_create}])
        if "FROM pg_default_acl" in query:
            if "a.grantee = 0" in query:
                return FakeResult(self.default_public_grants)
            return FakeResult(self.default_application_grants)
        if "aclexplode" in query:
            return FakeResult(self.public_grants)
        if "c.relkind = 'S'" in query:
            return FakeResult([
                {"sequence_name": name, "owner": self.owner,
                 "can_usage": self.sequence_usage, "can_select": self.sequence_select,
                 "can_update": self.sequence_update}
                for name in role_audit.AUDIT_SEQUENCES if name not in self.missing
            ])
        if "c.relname <> ALL" in query:
            return FakeResult(self.extra_table_grants)
        if "FROM pg_class" in query:
            rows = []
            update_tables = {
                "layer1_event_lifecycle", "layer1_identity_proofs", "layer1_onchain_worker_leases",
                "layer1_onchain_ingestion_checkpoints", "layer1_onchain_ingestion_pages",
                "layer1_onchain_transfer_events",
                "layer1_onchain_ingestion_blocks", "layer1_onchain_solana_slot_journal",
                "layer1_onchain_solana_quarantine", "layer1_onchain_provider_quota_buckets",
                "layer1_onchain_provider_request_buckets", "publication_attempts",
                             "publication_quota_reservations", "publication_media_upload_intents",
                             "post_analytics", "layer1_runs"}
            delete_tables = {"layer1_run_lease", "layer1_identity_proofs"}
            for table in params[-1]:
                if table in self.missing:
                    continue
                privileges = role_audit.REQUIRED_TABLE_PRIVILEGES[table]
                rows.append({
                    "table_name": table, "owner": self.owner,
                    "can_select": "SELECT" in privileges and "SELECT" not in self.missing_privileges,
                    "can_insert": "INSERT" in privileges and "INSERT" not in self.missing_privileges,
                    "can_update": (self.update or table in update_tables) and table not in self.missing_update_tables,
                    "can_delete": self.delete or table in delete_tables,
                    "can_truncate": self.truncate,
                    "can_references": self.references,
                    "can_trigger": self.trigger,
                })
            return FakeResult(rows)
        raise AssertionError("unexpected SQL")


class OnChainPostgresRoleAuditTests(unittest.TestCase):
    def test_role_audit_scope_includes_publication_and_media_tables(self):
        required = {
            "publication_attempts", "publication_authorizations",
            "publication_quota_reservations", "publication_media_upload_intents",
            "publication_media_upload_receipts", "publication_acceptance_receipts",
            "publication_reconciliation_events", "layer1_event_lifecycle",
            "layer1_event_revisions", "layer1_event_transitions",
            "layer1_research_package_versions", "editorial_brief_versions",
            "content_draft_versions", "content_draft_validation_results",
            "visual_validation_results", "image_generation_artifacts",
            "opportunity_decisions", "layer1_claim_verification_runs",
            "posts", "post_analytics", "metrics", "runs", "layer1_run_lease", "layer1_identity_proofs",
            "layer1_onchain_worker_leases", "layer1_onchain_project_domain_association_events",
            "layer1_onchain_asset_mappings", "layer1_onchain_observations",
            "layer1_onchain_ingestion_checkpoints", "layer1_onchain_transfer_events",
            "layer1_onchain_ingestion_blocks", "layer1_onchain_solana_slot_journal",
            "layer1_onchain_ingestion_pages", "layer1_onchain_ingestion_page_acceptances",
            "layer1_onchain_ingestion_page_acceptance_lifecycle", "layer1_onchain_solana_quarantine",
            "layer1_onchain_provider_quota_buckets", "layer1_onchain_provider_request_buckets",
            "layer1_runs",
        }
        self.assertTrue(required.issubset(set(role_audit.AUDIT_TABLES)))

    def test_validation_result_privileges_match_append_only_runtime_path(self):
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["content_draft_validation_results"], {"SELECT", "INSERT"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["visual_validation_results"], {"SELECT", "INSERT"})

    def test_identity_proof_cache_has_scoped_delete_privilege(self):
        self.assertIn("layer1_identity_proofs", role_audit.AUDIT_TABLES)
        self.assertIn("layer1_identity_proofs", role_audit.DELETE_ALLOWED_TABLES)
        self.assertEqual(
            role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_identity_proofs"],
            {"SELECT", "INSERT", "UPDATE", "DELETE"},
        )

    def test_project_domain_event_identity_sequence_is_audited(self):
        sequence = "layer1_onchain_project_domain_association_events_event_id_seq"
        self.assertIn(sequence, role_audit.AUDIT_SEQUENCES)
        report = audit_association_role_boundary(
            FakeConnection(missing={sequence}),
            migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
            application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")

    def test_onchain_ingestion_privileges_match_append_only_and_mutable_paths(self):
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_asset_mappings"], {"SELECT", "INSERT"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_observations"], {"SELECT", "INSERT"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_provider_quota_buckets"], {"SELECT", "INSERT", "UPDATE"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_provider_request_buckets"], {"SELECT", "INSERT", "UPDATE"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_ingestion_checkpoints"], {"SELECT", "INSERT", "UPDATE"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_ingestion_pages"], {"SELECT", "INSERT", "UPDATE"})
        self.assertEqual(role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_ingestion_page_acceptances"], {"SELECT", "INSERT"})
        self.assertNotIn("DELETE", role_audit.REQUIRED_TABLE_PRIVILEGES["layer1_onchain_worker_leases"])

    def test_accepts_distinct_owner_and_read_append_only_application_role(self):
        connection = FakeConnection()
        report = audit_association_role_boundary(
            connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(len([row for row in report["tables"] if "table" in row]), len(role_audit.AUDIT_TABLES))
        self.assertTrue(all(row["status"] == "PASS" for row in report["tables"]))
        self.assertTrue(any("has_table_privilege" in query and "TRUNCATE" in query for query, _ in connection.queries))
        self.assertTrue(any("has_sequence_privilege" in query for query, _ in connection.queries))

    def test_rejects_migration_role_without_schema_create(self):
        report = audit_association_role_boundary(
            FakeConnection(migration_schema_create=False),
            migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
            application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("MIGRATION_ROLE_MISSING_SCHEMA_CREATE", [item.get("violation") for item in report["tables"]])

    def test_rejects_migration_login_without_set_membership(self):
        report = audit_association_role_boundary(
            FakeConnection(migration_login_can_set=False),
            migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
            application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("MIGRATION_LOGIN_CANNOT_SET_MIGRATOR", [item.get("violation") for item in report["tables"]])

    def test_rejects_migration_login_with_replication_privilege(self):
        report = audit_association_role_boundary(
            FakeConnection(migration_login_replication=True),
            migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
            application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("MIGRATION_LOGIN_ROLE_ELEVATED", [item.get("violation") for item in report["tables"]])

    def test_rejects_application_role_with_update_delete_or_truncate(self):
        for privilege in ("update", "delete", "truncate"):
            with self.subTest(privilege=privilege):
                connection = FakeConnection(**{privilege: True})
                report = audit_association_role_boundary(
                    connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
                )
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(any(row["status"] == "FAIL" for row in report["tables"]))

    def test_rejects_public_table_sequence_and_default_privileges(self):
        cases = (
            {"public_grants": ({"object_type": "table", "object_name": "posts", "privilege_type": "SELECT"},)},
            {"public_grants": ({"object_type": "sequence", "object_name": "posts_id_seq", "privilege_type": "USAGE"},)},
            {"public_grants": ({"object_type": "schema", "object_name": "public", "privilege_type": "CREATE"},)},
            {"default_public_grants": ({"owner_role": "schema_migrator", "object_type": "r", "privilege_type": "INSERT"},)},
            {"default_application_grants": ({"owner_role": "schema_migrator", "object_type": "r", "privilege_type": "DELETE"},)},
            {"default_application_grants": ({"owner_role": "schema_migrator", "object_type": "S", "privilege_type": "UPDATE"},)},
        )
        for case in cases:
            with self.subTest(case=case):
                report = audit_association_role_boundary(
                    FakeConnection(**case), migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
                    application_role="onchain_app",
                )
                self.assertEqual(report["status"], "FAIL")

    def test_rejects_application_privileges_on_unclassified_tables(self):
        connection = FakeConnection(extra_table_grants=({
            "table_name": "legacy_unclassified_table",
            "privileges": "TRUNCATE",
        },))
        report = audit_association_role_boundary(
            connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")
        self.assertTrue(any(
            item.get("violation", "").startswith("UNCLASSIFIED_APPLICATION_TABLE_PRIVILEGE:")
            for item in report["tables"]
        ))

    def test_rejects_superuser_createdb_createrole_or_bypassrls_roles(self):
        cases = (
            {"migration_superuser": True}, {"migration_createdb": True},
            {"migration_createrole": True}, {"migration_bypassrls": True},
            {"application_superuser": True}, {"application_createdb": True},
            {"application_createrole": True}, {"application_bypassrls": True},
        )
        for case in cases:
            with self.subTest(case=case):
                report = audit_association_role_boundary(
                    FakeConnection(**case), migration_role="schema_migrator",
            migration_login_role="schema_migration_login",
                    application_role="onchain_app",
                )
                self.assertEqual(report["status"], "FAIL")

    def test_rejects_login_capable_migration_owner_and_non_login_application_role(self):
        for connection in (FakeConnection(migration_login=True), FakeConnection(application_login=False)):
            with self.subTest(connection=connection.role_flags):
                report = audit_association_role_boundary(
                    connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
                )
                self.assertEqual(report["status"], "FAIL")
                self.assertTrue(any(
                    item.get("violation") in {
                        "MIGRATION_ROLE_MUST_NOT_LOGIN",
                        "APPLICATION_ROLE_MUST_LOGIN",
                    }
                    for item in report["tables"]
                ))

    def test_rejects_missing_scoped_worker_lease_update_privilege(self):
        report = audit_association_role_boundary(
            FakeConnection(missing_update_tables=("layer1_onchain_worker_leases",)),
            migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
        )
        self.assertEqual(report["status"], "FAIL")
        lease = next(row for row in report["tables"] if row.get("table") == "layer1_onchain_worker_leases")
        self.assertEqual(lease["status"], "FAIL")

    def test_rejects_missing_runtime_table_or_sequence_privileges(self):
        for connection in (FakeConnection(missing_privileges=("SELECT",)),
                           FakeConnection(sequence_usage=False),
                           FakeConnection(sequence_select=False),
                           FakeConnection(schema_usage=False)):
            report = audit_association_role_boundary(
                connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
            )
            self.assertEqual(report["status"], "FAIL")

    def test_rejects_wrong_table_owner_and_owner_role_membership(self):
        for connection in (FakeConnection(owner="onchain_app"), FakeConnection(member=True),
                           FakeConnection(can_create=True), FakeConnection(sequence_update=True),
                           FakeConnection(references=True), FakeConnection(trigger=True)):
            report = audit_association_role_boundary(
                connection, migration_role="schema_migrator",
            migration_login_role="schema_migration_login", application_role="onchain_app",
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
        fake.__path__ = []
        fake.connect = lambda *args, **kwargs: connection
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        conninfo = types.ModuleType("psycopg.conninfo")
        conninfo.conninfo_to_dict = lambda dsn: {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/certs/ca-certificates.crt"}
        with patch.dict(sys.modules, {"psycopg": fake, "psycopg.rows": rows, "psycopg.conninfo": conninfo}):
            self.assertIs(open_postgres_readonly("postgresql://example.invalid/db?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt"), connection)
        self.assertEqual(connection.statements, ["SET TRANSACTION READ ONLY"])
        self.assertFalse(connection.closed)
        failed = Connection(fail=True)
        fake = types.ModuleType("psycopg")
        fake.__path__ = []
        fake.connect = lambda *args, **kwargs: failed
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        conninfo = types.ModuleType("psycopg.conninfo")
        conninfo.conninfo_to_dict = lambda dsn: {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/certs/ca-certificates.crt"}
        with patch.dict(sys.modules, {"psycopg": fake, "psycopg.rows": rows, "psycopg.conninfo": conninfo}):
            with self.assertRaisesRegex(RuntimeError, "read-only setup failed"):
                open_postgres_readonly("postgresql://example.invalid/db?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt")
        self.assertTrue(failed.closed)

    def test_postgres_readonly_connection_uses_pgsslrootcert_when_dsn_omits_ca(self):
        import os
        import tempfile
        from pathlib import Path

        class Connection:
            def __init__(self): self.statements = []; self.closed = False
            def execute(self, statement): self.statements.append(statement)
            def close(self): self.closed = True

        connection = Connection()
        fake = types.ModuleType("psycopg")
        fake.__path__ = []
        fake.connect = lambda *args, **kwargs: connection
        rows = types.ModuleType("psycopg.rows")
        rows.dict_row = object()
        conninfo = types.ModuleType("psycopg.conninfo")
        conninfo.conninfo_to_dict = lambda dsn: {"sslmode": "verify-full"}
        with tempfile.NamedTemporaryFile() as ca_file:
            with patch.dict(os.environ, {"PGSSLROOTCERT": ca_file.name}):
                with patch.dict(sys.modules, {"psycopg": fake, "psycopg.rows": rows, "psycopg.conninfo": conninfo}):
                    self.assertIs(open_postgres_readonly("postgresql://example.invalid/db?sslmode=verify-full"), connection)
        self.assertEqual(connection.statements, ["SET TRANSACTION READ ONLY"])
        self.assertFalse(connection.closed)

    def test_postgres_readonly_connection_requires_full_tls_and_ca_bundle(self):
        with self.assertRaisesRegex(ValueError, "sslmode=verify-full"):
            open_postgres_readonly("postgresql://example.invalid/db?sslmode=require&sslrootcert=/etc/ssl/certs/ca-certificates.crt")
        with self.assertRaisesRegex(ValueError, "CA bundle"):
            open_postgres_readonly("postgresql://example.invalid/db?sslmode=verify-full")
        with self.assertRaisesRegex(ValueError, "CA bundle"):
            open_postgres_readonly("postgresql://example.invalid/db?sslmode=verify-full&sslrootcert=/missing/ca.pem")

    def test_rejects_same_or_missing_roles_before_table_inspection(self):
        connection = FakeConnection(missing=("missing",))
        with self.assertRaisesRegex(ValueError, "must be distinct"):
            audit_association_role_boundary(
                connection, migration_role="same",
            migration_login_role="schema_migration_login", application_role="same",
            )
        with self.assertRaisesRegex(ValueError, "do not exist"):
            audit_association_role_boundary(
                connection, migration_role="missing",
            migration_login_role="schema_migration_login", application_role="onchain_app",
            )
        self.assertFalse(any("FROM pg_class" in query for query, _ in connection.queries))


class PostgresRolePrivilegeMatrixDocumentationTests(unittest.TestCase):
    def test_validation_result_matrix_documents_read_and_append_privileges(self):
        from pathlib import Path

        matrix = Path("POSTGRES_ROLE_PRIVILEGE_MATRIX.md").read_text(encoding="utf-8")
        for table in ("content_draft_validation_results", "visual_validation_results"):
            row = next(line for line in matrix.splitlines() if f"`{table}`" in line)
            self.assertIn("SELECT, INSERT", row, msg=f"{table} matrix entry must match the role-audit contract")

if __name__ == "__main__":
    unittest.main()
