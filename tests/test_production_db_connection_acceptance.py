import unittest
import errno
import inspect
import json
from pathlib import Path

from scripts.production_db_connection_acceptance import (
    EXPECTED_DATABASE,
    EXPECTED_HOST,
    EXPECTED_ROLE_BY_SECRET,
    EXPECTED_TARGET_BY_SECRET,
    cms_privilege_violations,
    role_security_violations,
    publisher_privilege_violations,
    backup_reader_privilege_violations,
    relation_ownership_violations,
    cms_receipt_verification_errors,
    validate_dsn_metadata,
    runtime_membership_query,
    migration_membership_query,
    migration_membership_violations,
    column_privilege_violations,
    _collect_column_privileges,
    _collect_relation_privileges,
    _collect_relation_owners,
    _collect_public_relation_kinds,
    audit_connection,
)
from scripts.audit_onchain_postgres_roles import AUDIT_SEQUENCES, REQUIRED_TABLE_PRIVILEGES


class SafeExceptionDiagnosticTests(unittest.TestCase):
    def test_classifies_safe_driver_diagnostic_fields(self):
        from scripts.production_db_connection_acceptance import classify_failure
        class Diagnostic:
            message_primary = "password authentication failed for protected user"
            message_detail = None
            message_hint = None
            context = None
        class DriverError(RuntimeError):
            diag = Diagnostic()
        self.assertEqual(classify_failure(DriverError("")), "AUTHENTICATION_FAILED")

    def test_classifies_permission_and_source_address_errno(self):
        from scripts.production_db_connection_acceptance import classify_failure
        self.assertEqual(classify_failure(PermissionError(errno.EPERM, "operation not permitted")), "NETWORK_POLICY_BLOCKED")
        self.assertEqual(classify_failure(OSError(errno.EADDRNOTAVAIL, "address unavailable")), "NETWORK_SOURCE_ADDRESS_UNAVAILABLE")

    def test_classifies_os_errno_when_libpq_message_is_unstructured(self):
        from scripts.production_db_connection_acceptance import classify_failure
        error = OSError(errno.ENETUNREACH, "sensitive endpoint details")
        self.assertEqual(classify_failure(error), "NETWORK_UNREACHABLE")

    def test_reports_only_safe_flags_errno_and_exception_types_for_nested_errors(self):
        from scripts.production_db_connection_acceptance import safe_exception_diagnostics
        cause = OSError(errno.ENETUNREACH, "network is unreachable for private-host")
        try:
            raise RuntimeError("connect using user:private-password to private-host") from cause
        except RuntimeError as error:
            diagnostics = safe_exception_diagnostics(error)
        serialized = json.dumps(diagnostics)
        self.assertEqual(len(diagnostics), 2)
        self.assertTrue(diagnostics[0]["flags"]["connection"])
        self.assertTrue(diagnostics[1]["flags"]["network_unreachable"])
        self.assertEqual(diagnostics[1]["errno"], errno.ENETUNREACH)
        self.assertNotIn("private-password", serialized)
        self.assertNotIn("private-host", serialized)

    def test_reports_safe_missing_module_name_for_module_not_found_errors(self):
        from scripts.production_db_connection_acceptance import safe_exception_diagnostics
        error = ModuleNotFoundError("No module named 'psycopg_pool'")
        error.name = "psycopg_pool"
        diagnostic = safe_exception_diagnostics(error)[0]
        self.assertEqual(diagnostic["missing_module"], "psycopg_pool")
        self.assertNotIn("No module named", json.dumps(diagnostic))

    def test_diagnostics_include_ipv4_candidate_and_attempt_counts(self):
        from scripts.production_db_connection_acceptance import safe_exception_diagnostics
        error = RuntimeError("connection failed")
        error.ipv4_candidate_count = 3
        error.ipv4_attempted_count = 1
        diagnostic = safe_exception_diagnostics(error)[0]
        self.assertEqual(diagnostic["ipv4_candidate_count"], 3)
        self.assertEqual(diagnostic["ipv4_attempted_count"], 1)

    def test_diagnostics_include_only_allowlisted_message_terms(self):
        from scripts.production_db_connection_acceptance import safe_exception_diagnostics
        error = RuntimeError("operation not permitted while connecting to private-host with password secret")
        diagnostics = safe_exception_diagnostics(error)
        terms = diagnostics[0]["message_terms"]
        self.assertIn("operation", terms)
        self.assertIn("permitted", terms)
        self.assertIn("connecting", terms)
        serialized = json.dumps(diagnostics)
        self.assertNotIn("private-host", serialized)
        self.assertNotIn("secret", serialized)

    def test_diagnostics_identify_reset_and_invalid_option_without_raw_text(self):
        from scripts.production_db_connection_acceptance import safe_exception_diagnostics
        error = RuntimeError("server closed the connection unexpectedly: invalid connection option secret")
        diagnostics = safe_exception_diagnostics(error)
        self.assertTrue(diagnostics[0]["flags"]["connection_reset"])
        self.assertTrue(diagnostics[0]["flags"]["invalid_option"])
        self.assertNotIn("secret", json.dumps(diagnostics))

class SystemCaBundleTests(unittest.TestCase):
    def test_prefers_the_ubuntu_system_ca_bundle(self):
        from unittest.mock import patch
        from scripts.production_db_connection_acceptance import system_ca_bundle_path
        with patch("scripts.production_db_connection_acceptance.os.path.isfile", side_effect=lambda path: path == "/etc/ssl/certs/ca-certificates.crt"):
            self.assertEqual(system_ca_bundle_path(), "/etc/ssl/certs/ca-certificates.crt")

    def test_uses_openssl_default_bundle_when_ubuntu_path_is_absent(self):
        from unittest.mock import patch
        from scripts.production_db_connection_acceptance import system_ca_bundle_path
        with patch("scripts.production_db_connection_acceptance.os.path.isfile", side_effect=lambda path: path == "/usr/lib/ssl/cert.pem"):
            self.assertEqual(system_ca_bundle_path(), "/usr/lib/ssl/cert.pem")

    def test_fails_closed_when_no_system_ca_bundle_exists(self):
        from unittest.mock import patch
        from scripts.production_db_connection_acceptance import system_ca_bundle_path
        with patch("scripts.production_db_connection_acceptance.os.path.isfile", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "system CA certificate bundle is unavailable"):
                system_ca_bundle_path()


class IPv4ConnectionFallbackTests(unittest.TestCase):
    def test_retries_network_unreachable_addresses_without_changing_tls_hostname_dsn(self):
        from scripts.production_db_connection_acceptance import connect_with_ipv4_fallback
        dsn = "postgresql://binance_publisher_app:masked@approved-host.example/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        calls = []
        sentinel = object()

        def connect(actual_dsn, **kwargs):
            calls.append((actual_dsn, kwargs))
            if kwargs["hostaddr"] == "192.0.2.10":
                raise RuntimeError("network is unreachable")
            return sentinel

        from unittest.mock import patch
        with patch("scripts.production_db_connection_acceptance.system_ca_bundle_path", return_value="/etc/ssl/certs/ca-certificates.crt"):
            connection, selected_address = connect_with_ipv4_fallback(
                connect, dsn, ["192.0.2.10", "192.0.2.11"],
                connect_timeout=15, options="-c default_transaction_read_only=on",
                application_name="acceptance-test",
            )
        self.assertIs(connection, sentinel)
        self.assertEqual(selected_address, "192.0.2.11")
        self.assertEqual([call[0] for call in calls], [dsn, dsn])
        self.assertEqual([call[1]["hostaddr"] for call in calls], ["192.0.2.10", "192.0.2.11"])
        self.assertIn("approved-host.example", calls[0][0])
        self.assertEqual(calls[0][1]["options"], "-c default_transaction_read_only=on")
        self.assertEqual(calls[0][1]["sslrootcert"], "/etc/ssl/certs/ca-certificates.crt")

    def test_unclassified_failure_records_candidate_count_without_retrying(self):
        from scripts.production_db_connection_acceptance import connect_with_ipv4_fallback
        calls = []

        def connect(_dsn, **kwargs):
            calls.append(kwargs["hostaddr"])
            raise RuntimeError("unclassified connection failure")

        with self.assertRaisesRegex(RuntimeError, "unclassified connection failure") as raised:
            connect_with_ipv4_fallback(connect, "postgresql://approved-host/db", ["192.0.2.10", "192.0.2.11", "192.0.2.12"])
        self.assertEqual(calls, ["192.0.2.10"])
        self.assertEqual(raised.exception.ipv4_candidate_count, 3)
        self.assertEqual(raised.exception.ipv4_attempted_count, 1)

    def test_does_not_retry_authentication_or_tls_failures(self):
        from scripts.production_db_connection_acceptance import connect_with_ipv4_fallback
        calls = []

        def connect(_dsn, **kwargs):
            calls.append(kwargs["hostaddr"])
            raise RuntimeError("password authentication failed")

        with self.assertRaisesRegex(RuntimeError, "password authentication failed"):
            connect_with_ipv4_fallback(connect, "postgresql://approved-host/db", ["192.0.2.10", "192.0.2.11"])
        self.assertEqual(calls, ["192.0.2.10"])

    def test_libpq_hostaddr_override_preserves_hostname_and_verify_full(self):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        dsn = "postgresql://binance_publisher_app:masked@approved-host.example/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        conninfo = make_conninfo(dsn, hostaddr="192.0.2.11", sslrootcert="/etc/ssl/certs/ca-certificates.crt")
        params = conninfo_to_dict(conninfo)
        self.assertEqual(params["host"], "approved-host.example")
        self.assertEqual(params["hostaddr"], "192.0.2.11")
        self.assertEqual(params["sslmode"], "verify-full")
        self.assertEqual(params["channel_binding"], "require")
        self.assertEqual(params["sslrootcert"], "/etc/ssl/certs/ca-certificates.crt")

    def test_rejects_empty_ipv4_resolution(self):
        from scripts.production_db_connection_acceptance import connect_with_ipv4_fallback
        with self.assertRaisesRegex(OSError, "no IPv4 address"):
            connect_with_ipv4_fallback(lambda *_args, **_kwargs: object(), "postgresql://approved-host/db", [])

    def test_ipv4_resolver_deduplicates_only_ipv4_stream_addresses(self):
        import socket
        from unittest.mock import patch
        from scripts.production_db_connection_acceptance import resolve_ipv4_addresses
        entries = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 5432)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 5432)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.11", 5432)),
        ]
        with patch("scripts.production_db_connection_acceptance.socket.getaddrinfo", return_value=entries) as resolver:
            self.assertEqual(resolve_ipv4_addresses("approved-host.example"), ["192.0.2.10", "192.0.2.11"])
        resolver.assert_called_once_with("approved-host.example", 5432, family=socket.AF_INET, type=socket.SOCK_STREAM)

class ProductionAcceptanceWorkflowControlFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/production-db-connection-acceptance.yml").read_text()

    def step_block(self, step_id):
        start = self.workflow.index(f"id: {step_id}")
        next_step = self.workflow.find("\n      - name:", start)
        return self.workflow[start:next_step if next_step >= 0 else len(self.workflow)]

    def test_all_independent_acceptance_gates_run_and_final_gate_enforces_outcomes(self):
        for step_id in ("endpoint_network", "endpoint_tls", "db_acceptance", "cms_signer", "cms_verifier"):
            with self.subTest(step_id=step_id):
                self.assertIn("continue-on-error: true", self.step_block(step_id))
        self.assertIn("\"openssl\", \"s_client\"", self.step_block("endpoint_tls"))
        self.assertIn("-starttls", self.step_block("endpoint_tls"))
        self.assertIn("\"postgres\"", self.step_block("endpoint_tls"))
        self.assertIn("-verify_hostname", self.step_block("endpoint_tls"))
        self.assertIn("if: steps.endpoint_network.outcome == 'success' && steps.endpoint_tls.outcome == 'success'", self.step_block("db_acceptance"))
        self.assertIn("if: always()", self.workflow)
        self.assertIn("family=socket.AF_INET", self.workflow)
        self.assertIn("PRODUCTION_ENDPOINT_IPV4_TCP=PASS", self.workflow)
        for outcome in ("steps.endpoint_network.outcome", "steps.endpoint_tls.outcome", "steps.db_acceptance.outcome",
                        "steps.cms_signer.outcome", "steps.cms_verifier.outcome"):
            self.assertIn(outcome, self.workflow)

    def test_backup_reader_dsn_is_included_in_read_only_acceptance(self):
        self.assertIn("Verify three runtime roles and the backup reader without writes", self.workflow)
        self.assertIn("BACKUP_POSTGRES_DSN: ${{ secrets.BACKUP_POSTGRES_DSN }}", self.step_block("db_acceptance"))

class SafeFailureClassificationTests(unittest.TestCase):
    def test_classifies_authentication_failure_without_echoing_exception_details(self):
        from scripts.production_db_connection_acceptance import classify_failure
        secret = "never-print-this-password"
        error = RuntimeError(f"password authentication failed for user app with password {secret}")
        result = classify_failure(error)
        self.assertEqual(result, "AUTHENTICATION_FAILED")
        self.assertNotIn(secret, result)

    def test_classifies_tls_dns_and_network_failures(self):
        from scripts.production_db_connection_acceptance import classify_failure
        cases = (
            ("certificate verify failed: private endpoint details", "TLS_CERTIFICATE_VERIFICATION_FAILED"),
            ("could not translate host name private-host", "DNS_RESOLUTION_FAILED"),
            ("connection timed out for private-host", "NETWORK_TIMEOUT"),
            ("connection refused by private-host", "TCP_CONNECTION_REFUSED"),
            ("no pg_hba.conf entry for host", "SERVER_ACCESS_POLICY_REJECTED"),
        )
        for message, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(classify_failure(RuntimeError(message)), expected)

    def test_classifies_postgresql_sqlstates_without_returning_server_text(self):
        from scripts.production_db_connection_acceptance import classify_failure
        cases = (("28P01", "AUTHENTICATION_FAILED"), ("3D000", "DATABASE_NOT_FOUND"),
                 ("42501", "INSUFFICIENT_PRIVILEGE"), ("08006", "CONNECTION_FAILURE"))
        for sqlstate, expected in cases:
            error = RuntimeError("server response contains no safe text")
            error.sqlstate = sqlstate
            with self.subTest(sqlstate=sqlstate):
                self.assertEqual(classify_failure(error), expected)

    def test_unknown_failure_is_redacted_and_stable(self):
        from scripts.production_db_connection_acceptance import classify_failure
        self.assertEqual(
            classify_failure(RuntimeError("secret-bearing unexpected failure")),
            "OPERATIONAL_ERROR_UNCLASSIFIED",
        )

class ProductionDatabaseDsnTests(unittest.TestCase):
    def make_dsn(self, role, *, host=EXPECTED_HOST, database=EXPECTED_DATABASE,
                 sslmode="verify-full", channel_binding="require"):
        return (
            f"postgresql://{role}:not-a-real-password@{host}/{database}"
            f"?sslmode={sslmode}&channel_binding={channel_binding}"
        )

    def test_each_production_secret_maps_to_its_exact_role_and_target(self):
        for secret_name, expected_role in EXPECTED_ROLE_BY_SECRET.items():
            with self.subTest(secret=secret_name):
                metadata = validate_dsn_metadata(secret_name, self.make_dsn(expected_role))
                self.assertEqual(metadata["role"], expected_role)
                self.assertEqual(metadata["database"], EXPECTED_TARGET_BY_SECRET[secret_name]["database"])
                self.assertEqual(metadata["host"], EXPECTED_TARGET_BY_SECRET[secret_name]["host"])
                self.assertEqual(metadata["sslmode"], "verify-full")
                self.assertEqual(metadata["channel_binding"], "require")
                self.assertNotIn("password", metadata)

    def test_rejects_wrong_role_database_or_non_direct_host(self):
        cases = (
            ("POSTGRES_DSN", self.make_dsn("binance_announcement_worker")),
            ("POSTGRES_DSN", self.make_dsn("binance_publisher_app", database="postgres")),
            ("POSTGRES_DSN", self.make_dsn("binance_publisher_app", host="ep-example-pooler.neon.tech")),
        )
        for secret_name, dsn in cases:
            with self.subTest(dsn=dsn.split("@")[1]):
                with self.assertRaises(ValueError):
                    validate_dsn_metadata(secret_name, dsn)

    def test_rejects_query_string_host_and_port_overrides(self):
        role = "binance_publisher_app"
        for override in ("host=attacker.example", "port=6543",
                         "HOST=attacker.example", "host=&port=5432"):
            dsn = self.make_dsn(role) + "&" + override
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    validate_dsn_metadata("POSTGRES_DSN", dsn)

    def test_rejects_unapproved_connection_and_tls_overrides(self):
        role = "binance_publisher_app"
        for override in (
            "sslrootcert=/tmp/untrusted-root.pem",
            "sslcert=/tmp/client.crt",
            "sslkey=/tmp/client.key",
            "options=-c%20default_transaction_read_only%3Doff",
            "target_session_attrs=read-write",
        ):
            dsn = self.make_dsn(role) + "&" + override
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    validate_dsn_metadata("POSTGRES_DSN", dsn)

    def test_requires_hostname_verifying_tls_and_channel_binding(self):
        for dsn in (
            self.make_dsn("binance_publisher_app", sslmode="require"),
            self.make_dsn("binance_publisher_app", channel_binding="prefer"),
            "not-a-postgresql-url",
        ):
            with self.subTest(dsn=dsn.split("@")[0]):
                with self.assertRaises(ValueError):
                    validate_dsn_metadata("POSTGRES_DSN", dsn)

    def test_validation_errors_never_echo_secret_values(self):
        secret = "postgresql://binance_publisher_app:super-secret@wrong.example/db?sslmode=require"
        try:
            validate_dsn_metadata("POSTGRES_DSN", secret)
        except ValueError as exc:
            self.assertNotIn("super-secret", str(exc))
            self.assertNotIn("wrong.example", str(exc))


class RuntimeRoleBoundaryTests(unittest.TestCase):
    def safe_snapshot(self):
        return {
            "can_login": True,
            "superuser": False,
            "createdb": False,
            "createrole": False,
            "replication": False,
            "bypassrls": False,
            "schema_usage": True,
            "schema_create": False,
            "role_memberships": [],
            "owns_relations": False,
        }

    def test_accepts_non_elevated_runtime_role_with_usage_only_and_no_ownership(self):
        self.assertEqual(role_security_violations(self.safe_snapshot()), [])

    def test_membership_audit_includes_all_roles_with_elevated_attributes(self):
        query = " ".join(runtime_membership_query().split())
        self.assertIn("pg_has_role(current_user, r.oid, 'MEMBER')", query)
        self.assertIn("pg_has_role(current_user, r.oid, 'USAGE')", query)
        self.assertIn("pg_has_role(current_user, r.oid, 'SET')", query)
        self.assertNotIn("r.rolsuper OR", query)

    def test_rejects_elevated_role_schema_create_membership_and_ownership(self):
        snapshot = self.safe_snapshot()
        snapshot.update({
            "superuser": True,
            "schema_create": True,
            "role_memberships": [{"role": "binance_publisher_migrator", "usage": False, "set": True}],
            "owns_relations": True,
        })
        violations = role_security_violations(snapshot)
        self.assertTrue(any("superuser" in item for item in violations))
        self.assertTrue(any("schema CREATE" in item for item in violations))
        self.assertTrue(any("membership" in item for item in violations))
        self.assertTrue(any("ownership" in item for item in violations))

    def test_rejects_non_elevated_settable_or_inherited_role_memberships(self):
        for membership in (
            {"role": "content_readers", "usage": False, "set": True},
            {"role": "report_readers", "usage": True, "set": False},
        ):
            with self.subTest(membership=membership):
                snapshot = self.safe_snapshot()
                snapshot["role_memberships"] = [membership]
                violations = role_security_violations(snapshot)
                self.assertTrue(any("membership" in item for item in violations))

    def test_importer_is_select_only_on_two_cms_tables(self):
        snapshot = {
            "tables": {
                "binance_announcement_events": {"SELECT"},
                "binance_announcement_receipt_observations": {"SELECT"},
            },
            "columns": {},
            "sequences": {},
        }
        snapshot["columns"] = {
            "binance_announcement_events": {"id", "title", "body", "source_id"},
            "binance_announcement_receipt_observations": {"receipt", "observation_id"},
        }
        self.assertEqual(
            cms_privilege_violations("binance_announcement_importer_prod", snapshot), []
        )

    def test_worker_has_only_narrow_cms_insert_and_state_grants(self):
        snapshot = {
            "tables": {
                "binance_announcement_events": {"INSERT"},
                "binance_announcement_receipt_observations": {"INSERT"},
                "binance_announcement_worker_state": {"SELECT", "INSERT", "UPDATE"},
            },
            "columns": {
                "binance_announcement_events": {"id", "content_hash", "source_id", "observed_at"},
                "binance_announcement_receipt_observations": {"content_hash", "observation_id"},
            },
            "sequences": {"binance_announcement_events_id_seq": {"USAGE"}},
        }
        self.assertEqual(
            cms_privilege_violations("binance_announcement_worker", snapshot), []
        )

    def test_publisher_role_must_match_the_checked_in_exact_acl_matrix(self):
        snapshot = {
            "tables": {name: set(privileges) for name, privileges in REQUIRED_TABLE_PRIVILEGES.items()},
            "sequences": {name: {"SELECT", "USAGE"} for name in AUDIT_SEQUENCES},
        }
        self.assertEqual(publisher_privilege_violations(snapshot), [])
        snapshot["tables"]["posts"].add("DELETE")
        snapshot["tables"]["unexpected_table"] = {"SELECT"}
        snapshot["sequences"][AUDIT_SEQUENCES[0]].add("UPDATE")
        violations = publisher_privilege_violations(snapshot)
        self.assertTrue(any("posts" in item for item in violations))
        self.assertTrue(any("unexpected_table" in item for item in violations))
        self.assertTrue(any(AUDIT_SEQUENCES[0] in item for item in violations))

    def test_rejects_extra_cms_dml_or_wider_worker_column_reads(self):
        snapshot = {
            "tables": {
                "binance_announcement_events": {"SELECT", "INSERT", "DELETE"},
                "binance_announcement_receipt_observations": {"INSERT"},
                "binance_announcement_worker_state": {"SELECT", "INSERT", "UPDATE"},
                "unrelated_table": {"SELECT"},
            },
            "columns": {
                "binance_announcement_events": {"id", "title", "body"},
            },
            "sequences": {"binance_announcement_events_id_seq": {"USAGE", "UPDATE"}},
        }
        violations = cms_privilege_violations("binance_announcement_worker", snapshot)
        self.assertTrue(violations)
        self.assertTrue(any("unrelated_table" in item for item in violations))

    def test_all_public_tables_and_sequences_must_be_owned_by_migrator(self):
        safe = {"owners": {
            "binance_announcement_events": "binance_publisher_migrator",
            "posts_id_seq": "binance_publisher_migrator",
        }}
        self.assertEqual(relation_ownership_violations(safe), [])

        wrong_owner = {"owners": {
            "binance_announcement_events": "neondb_owner",
            "posts_id_seq": "binance_publisher_migrator",
        }}
        violations = relation_ownership_violations(wrong_owner)
        self.assertTrue(any("binance_announcement_events" in item for item in violations))
        self.assertTrue(relation_ownership_violations({"owners": {}}))


class BackupReaderPrivilegeTests(unittest.TestCase):
    def safe_snapshot(self):
        return {
            "table_names": {"posts", "announcements"},
            "sequence_names": {"posts_id_seq"},
            "tables": {"posts": {"SELECT"}, "announcements": {"SELECT"}},
            "sequences": {"posts_id_seq": {"SELECT"}},
        }

    def test_backup_reader_is_select_only_on_every_public_table_and_sequence(self):
        self.assertEqual(backup_reader_privilege_violations(self.safe_snapshot()), [])

    def test_rejects_missing_table_or_sequence_select_and_extra_privileges(self):
        snapshot = self.safe_snapshot()
        snapshot["tables"]["posts"] = {"SELECT", "INSERT"}
        snapshot["tables"].pop("announcements")
        snapshot["sequences"]["posts_id_seq"] = {"SELECT", "USAGE"}
        violations = backup_reader_privilege_violations(snapshot)
        self.assertTrue(any("posts" in item for item in violations))
        self.assertTrue(any("announcements" in item for item in violations))
        self.assertTrue(any("posts_id_seq" in item for item in violations))

    def test_rejects_empty_relation_inventory_and_unexpected_granted_relation(self):
        self.assertTrue(backup_reader_privilege_violations({
            "table_names": set(), "sequence_names": set(), "tables": {}, "sequences": {}
        }))
        snapshot = self.safe_snapshot()
        snapshot["tables"]["unapproved_table"] = {"SELECT"}
        self.assertTrue(any("unapproved_table" in item for item in backup_reader_privilege_violations(snapshot)))

    def test_backup_reader_must_not_have_column_level_grants(self):
        self.assertEqual(column_privilege_violations("binance_backup_reader", {}), [])
        self.assertTrue(column_privilege_violations("binance_backup_reader", {
            "posts": {"private_note": {"SELECT"}}
        }))


class RelationInventoryTests(unittest.TestCase):
    def test_table_acl_and_owner_inventories_cover_all_public_relation_kinds(self):
        class FakeConnection:
            def __init__(self):
                self.query = ""
                self.queries = []
            def execute(self, query, params=None):
                self.query = query
                self.queries.append(query)
                return self
            def fetchall(self):
                if "has_table_privilege" in self.query:
                    return [("public_view", "SELECT"), ("public_foreign_table", "UPDATE")]
                return [("public_view", "binance_publisher_migrator"),
                        ("public_foreign_table", "binance_publisher_migrator"),
                        ("public_sequence", "binance_publisher_migrator")]

        connection = FakeConnection()
        snapshot = _collect_relation_privileges(connection, "binance_publisher_app")
        self.assertEqual(snapshot["tables"], {
            "public_view": {"SELECT"}, "public_foreign_table": {"UPDATE"}
        })
        self.assertIn("c.relkind IN ('r','p','v','m','f')", " ".join(connection.queries[0].split()))
        owners = _collect_relation_owners(connection)
        self.assertIn("c.relkind IN ('r','p','v','m','f','S')", " ".join(connection.queries[-1].split()))
        self.assertEqual(owners["public_view"], "binance_publisher_migrator")


    def test_public_relation_kind_inventory_includes_unprivileged_relations(self):
        class FakeConnection:
            def __init__(self):
                self.query = ""
            def execute(self, query):
                self.query = query
                return self
            def fetchall(self):
                return [("posts", "r"), ("partitioned_posts", "p"),
                        ("public_view", "v"), ("posts_id_seq", "S")]

        connection = FakeConnection()
        inventory = _collect_public_relation_kinds(connection)
        self.assertEqual(inventory["table_names"], {"posts", "partitioned_posts", "public_view"})
        self.assertEqual(inventory["sequence_names"], {"posts_id_seq"})
        normalized = " ".join(connection.query.split())
        self.assertIn("c.relkind IN ('r','p','v','m','f','S')", normalized)


class NeonTlsAcceptanceTests(unittest.TestCase):
    def test_uses_client_tls_and_models_neon_proxy_termination(self):
        source = inspect.getsource(audit_connection)
        self.assertIn("connection.pgconn.ssl_in_use", source)
        self.assertIn('"tls_termination_point": "NEON_PROXY"', source)
        self.assertIn('"backend_tls_observation": "NOT_APPLICABLE_PROXY_TERMINATES_TLS"', source)
        self.assertNotIn("pg_stat_ssl", source)
        self.assertNotIn("server_tls_active", source)

class AuditConnectionInventoryTests(unittest.TestCase):
    def test_owner_inventory_is_collected_before_validation_and_reporting(self):
        source = inspect.getsource(audit_connection)
        collection = source.index("relation_owners = _collect_relation_owners(connection)")
        validation = source.index("relation_ownership_violations({\"owners\": relation_owners})")
        reporting = source.index("len(relation_owners)")
        self.assertLess(collection, validation)
        self.assertLess(collection, reporting)
        migration_collection = source.index("connection.execute(migration_membership_query()).fetchall()")
        owner_collection = source.index("connection.execute(database_owner_query()).fetchone()")
        migration_validation = source.index("database_owner=database_owner")
        migration_reporting = source.index('"migration_role_memberships": migration_membership_rows')
        self.assertLess(migration_collection, migration_validation)
        self.assertLess(owner_collection, migration_validation)
        self.assertLess(migration_collection, migration_reporting)


class PublisherAuditImportContextTests(unittest.TestCase):
    def test_publisher_audit_imports_sibling_module_when_executed_as_script(self):
        import subprocess
        import sys
        repo_root = str(Path(__file__).resolve().parents[1])
        scripts_dir = str(Path(repo_root) / "scripts")
        source = (
            "import sys; "
            "sys.path = [sys.argv[1]] + [p for p in sys.path if p != sys.argv[2]]; "
            "import production_db_connection_acceptance as module; "
            "module.publisher_privilege_violations({})"
        )
        result = subprocess.run(
            [sys.executable, "-c", source, scripts_dir, repo_root],
            cwd="/tmp", capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class ColumnPrivilegeAuditTests(unittest.TestCase):
    def test_rejects_column_acl_for_any_public_relation_and_privilege(self):
        safe = {
            "binance_announcement_events": {
                "id": {"SELECT"}, "content_hash": {"SELECT"},
                "source_id": {"SELECT"}, "observed_at": {"SELECT"},
            },
            "binance_announcement_receipt_observations": {
                "content_hash": {"SELECT"}, "observation_id": {"SELECT"},
            },
        }
        self.assertEqual(column_privilege_violations("binance_announcement_worker", safe), [])
        unsafe = dict(safe)
        unsafe["posts"] = {"content_hash": {"UPDATE"}}
        violations = column_privilege_violations("binance_announcement_worker", unsafe)
        self.assertTrue(any("posts.content_hash" in item for item in violations))
        self.assertTrue(column_privilege_violations("binance_announcement_importer_prod", {
            "binance_announcement_events": {"title": {"UPDATE"}}
        }))
        self.assertTrue(column_privilege_violations("binance_publisher_app", {
            "posts": {"body": {"SELECT"}}
        }))
        self.assertTrue(column_privilege_violations("binance_announcement_worker", {
            "binance_announcement_events": {"id": {"SELECT:GRANT_OPTION"}}
        }))

    def test_column_acl_inventory_queries_every_public_relation_and_acl_privilege(self):
        class FakeConnection:
            def __init__(self):
                self.query = ""
            def execute(self, query, params):
                self.query = query
                self.params = params
                return self
            def fetchall(self):
                return [("unrelated_public_table", "secret_column", "UPDATE", False), ("grantable_table", "column_a", "SELECT", True)]

        connection = FakeConnection()
        result = _collect_column_privileges(connection, "binance_publisher_app")
        self.assertEqual(result, {
            "unrelated_public_table": {"secret_column": {"UPDATE"}},
            "grantable_table": {"column_a": {"SELECT:GRANT_OPTION"}},
        })
        normalized = " ".join(connection.query.split())
        for token in ("pg_attribute", "attacl", "aclexplode", "public",
                      "pg_has_role", "acl.is_grantable", "c.relkind IN ('r','p','v','m','f')"):
            self.assertIn(token, normalized)
        self.assertEqual(connection.params, ("binance_publisher_app",))


class CmsReceiptConfigurationTests(unittest.TestCase):
    def test_active_key_must_be_present_in_keyring_and_trusted_set(self):
        self.assertEqual(cms_receipt_verification_errors(
            {"cms-v1": b"k" * 32}, {"cms-v1"}, "cms-v1"), [])
        self.assertTrue(cms_receipt_verification_errors(
            {"cms-v1": b"k" * 32}, set(), "cms-v1"))
        self.assertTrue(cms_receipt_verification_errors(
            {"cms-v1": b"k" * 32}, {"cms-v1"}, "missing"))
        self.assertTrue(cms_receipt_verification_errors({}, set(), "cms-v1"))


class MigrationRoleGrantorAuditTests(unittest.TestCase):
    def test_catalog_query_reports_direct_membership_grantor_and_options(self):
        query = " ".join(migration_membership_query().split())
        for fragment in (
            "pg_auth_members", "roleid", "member", "grantor",
            "admin_option", "inherit_option", "set_option",
            "binance_publisher_migrator",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, query)

    def test_accepts_bootstrap_membership_for_actual_custom_database_owner(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": False, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "binance_publisher_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        self.assertEqual(
            migration_membership_violations(rows, database_owner="binance_publisher_owner"), []
        )

    def test_rejects_custom_owner_bootstrap_membership_when_it_can_set_or_inherit(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": True, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "binance_publisher_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows, database_owner="binance_publisher_owner")
        self.assertTrue(any("database owner migrator membership unexpectedly inherits" in item for item in violations))

    def test_rejects_unapproved_database_owner_even_with_bootstrap_shaped_memberships(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "attacker_controlled_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": False, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "attacker_controlled_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(
            rows, database_owner="attacker_controlled_owner"
        )
        self.assertTrue(any("database owner is not approved" in item for item in violations))

    def test_production_database_owner_allowlist_contains_only_checked_in_owner_identities(self):
        from scripts.production_db_connection_acceptance import APPROVED_DATABASE_OWNER_ROLES
        self.assertEqual(
            APPROVED_DATABASE_OWNER_ROLES,
            frozenset({"neondb_owner", "binance_publisher_owner"}),
        )

    def test_migration_membership_audit_queries_actual_database_owner(self):
        from scripts.production_db_connection_acceptance import database_owner_query
        query = " ".join(database_owner_query().split())
        for fragment in ("pg_database", "datdba", "current_database()", "pg_get_userbyid"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, query)

    def test_accepts_neon_bootstrap_admin_only_membership_for_database_owner(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "neondb_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": False, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        self.assertEqual(migration_membership_violations(rows), [])

    def test_rejects_owner_membership_with_set_option_enabled(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "neondb_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": False, "set_option": True,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("database owner can SET ROLE" in item for item in violations))

    def test_rejects_duplicate_bootstrap_owner_membership_rows(self):
        owner = {
            "role": "binance_publisher_migrator",
            "member": "neondb_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": False, "set_option": False,
        }
        login = {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }
        violations = migration_membership_violations([owner, owner.copy(), login])
        self.assertTrue(any("duplicate direct migrator memberships" in item for item in violations))

    def test_rejects_owner_membership_with_wrong_grantor_or_missing_admin_option(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "neondb_owner",
            "grantor": "binance_publisher_owner",
            "admin_option": False, "inherit_option": False, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("unexpected grantor" in item for item in violations))
        self.assertTrue(any("lacks expected bootstrap admin option" in item for item in violations))

    def test_rejects_owner_membership_that_can_inherit_or_set_migrator(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "neondb_owner",
            "grantor": "cloud_admin",
            "admin_option": True, "inherit_option": True, "set_option": False,
        }, {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("database owner" in item and "inherit" in item for item in violations))

    def test_accepts_only_non_admin_set_only_migration_login_membership(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "neondb_owner",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        self.assertEqual(migration_membership_violations(rows), [])

    def test_rejects_migration_login_membership_with_unexpected_grantor(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "cloud_admin",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("migration login" in item and "unexpected grantor" in item for item in violations))

    def test_rejects_migration_login_inherit_or_admin_membership(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "binance_publisher_owner",
            "admin_option": True, "inherit_option": True, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("admin" in item for item in violations))
        self.assertTrue(any("inherit" in item for item in violations))

    def test_rejects_unexpected_direct_member_and_missing_migration_login(self):
        rows = [{
            "role": "binance_publisher_migrator",
            "member": "unexpected_runtime_role",
            "grantor": "cloud_admin",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("unexpected_runtime_role" in item for item in violations))
        self.assertTrue(any("lacks direct migrator membership" in item for item in violations))

    def test_migration_role_attribute_query_covers_login_and_elevated_flags(self):
        from scripts.production_db_connection_acceptance import migration_role_attribute_query
        query = " ".join(migration_role_attribute_query().split())
        for fragment in (
            "FROM pg_roles", "rolcanlogin", "rolsuper", "rolcreatedb",
            "rolcreaterole", "rolreplication", "rolbypassrls",
            "binance_publisher_migrator", "binance_publisher_migration_login",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, query)

    def test_accepts_only_no_login_migrator_and_unprivileged_login_role(self):
        from scripts.production_db_connection_acceptance import migration_role_attribute_violations
        rows = [
            {"role": "binance_publisher_migrator", "can_login": False,
             "superuser": False, "createdb": False, "createrole": False,
             "replication": False, "bypassrls": False},
            {"role": "binance_publisher_migration_login", "can_login": True,
             "superuser": False, "createdb": False, "createrole": False,
             "replication": False, "bypassrls": False},
        ]
        self.assertEqual(migration_role_attribute_violations(rows), [])

    def test_rejects_login_migrator_and_elevated_migration_login_attributes(self):
        from scripts.production_db_connection_acceptance import migration_role_attribute_violations
        rows = [
            {"role": "binance_publisher_migrator", "can_login": True,
             "superuser": False, "createdb": False, "createrole": False,
             "replication": False, "bypassrls": False},
            {"role": "binance_publisher_migration_login", "can_login": True,
             "superuser": False, "createdb": False, "createrole": True,
             "replication": False, "bypassrls": False},
        ]
        violations = migration_role_attribute_violations(rows)
        self.assertTrue(any("binance_publisher_migrator" in item and "LOGIN" in item for item in violations))
        self.assertTrue(any("binance_publisher_migration_login" in item and "createrole" in item for item in violations))

    def test_rejects_missing_migration_role_attribute_rows(self):
        from scripts.production_db_connection_acceptance import migration_role_attribute_violations
        self.assertTrue(migration_role_attribute_violations([]))

    def test_rejects_multiple_direct_grantor_rows_for_migration_login(self):
        row = {
            "role": "binance_publisher_migrator",
            "member": "binance_publisher_migration_login",
            "grantor": "cloud_admin",
            "admin_option": False, "inherit_option": False, "set_option": True,
        }
        rows = [row, {**row, "grantor": "neondb_owner"}]
        violations = migration_membership_violations(rows)
        self.assertTrue(any("duplicate direct migrator memberships" in item for item in violations))


if __name__ == "__main__":
    unittest.main()
