import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from layer1 import publication_postgres_production as production


class ProductionPublicationMigrationProfileTests(unittest.TestCase):
    def test_production_manifest_refuses_missing_or_extra_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "0001_publication_storage.sql").write_text("SELECT 1;")
            with patch.object(production, "_MIGRATION_DIR", Path(directory)):
                with self.assertRaisesRegex(RuntimeError, "manifest does not match"):
                    production.production_migration_names()

    def test_production_manifest_excludes_disposable_only_receipt_migration(self):
        names = production.production_migration_names()
        self.assertIn("0006_media_upload_receipts.sql", names)
        self.assertIn("0008_media_upload_intents.sql", names)
        self.assertIn("0009_durable_media_ticket_recovery.sql", names)
        self.assertIn("0010_media_upload_terminal_failure.sql", names)
        self.assertIn("0011_production_acceptance_receipts.sql", names)
        self.assertNotIn("0007_publication_acceptance_receipts.sql", names)

    def test_production_manifest_retains_required_baseline_and_chronology(self):
        names = production.production_migration_names()
        self.assertTrue({
            "0001_publication_storage.sql", "0002_claim_verification_runs.sql",
            "0003_layer1_run_lease.sql", "0004_layer1_discovery_store.sql",
            "0005_validation_chronology.sql",
        }.issubset(set(names)))

    def test_production_manifest_baseline_files_match_canonical_migration_bytes(self):
        source = Path("layer1/migrations/publication_postgresql")
        target = Path("layer1/migrations/publication_postgresql_production")
        for name in production.production_migration_names():
            if name not in {"0011_production_acceptance_receipts.sql", "0012_publication_media_runtime_grants.sql"}:
                self.assertEqual((target / name).read_bytes(), (source / name).read_bytes(), name)

    def test_production_runtime_grants_are_minimal_and_match_privilege_matrix(self):
        from layer1.onchain_postgres import _split_sql_statements
        source = Path("layer1/migrations/publication_postgresql_production/0012_publication_media_runtime_grants.sql").read_text()
        statements = _split_sql_statements(source)
        sql = " ".join(statements).upper()
        self.assertIn("SELECT, INSERT, UPDATE ON PUBLICATION_MEDIA_UPLOAD_INTENTS", sql)
        self.assertIn("SELECT, INSERT ON PUBLICATION_MEDIA_UPLOAD_RECEIPTS", sql)
        self.assertIn("SELECT, INSERT ON PUBLICATION_ACCEPTANCE_RECEIPTS", sql)
        self.assertIn("USAGE, SELECT ON SEQUENCE CONTENT_DRAFT_VALIDATION_SEQUENCE_SEQ", sql)
        self.assertIn("USAGE, SELECT ON SEQUENCE VISUAL_VALIDATION_SEQUENCE_SEQ", sql)
        self.assertIn("REVOKE ALL PRIVILEGES ON TABLE", sql)
        self.assertIn("REVOKE ALL PRIVILEGES ON SEQUENCE", sql)
        self.assertNotIn("DELETE", sql)
        self.assertNotIn("TRUNCATE", sql)
        self.assertNotIn("CREATE", sql)

    def test_production_acceptance_receipt_schema_matches_disposable_contract(self):
        from layer1.onchain_postgres import _split_sql_statements
        disposable = Path("layer1/migrations/publication_postgresql/0007_publication_acceptance_receipts.sql").read_text()
        production_sql = Path("layer1/migrations/publication_postgresql_production/0011_production_acceptance_receipts.sql").read_text()
        self.assertEqual(_split_sql_statements(disposable), _split_sql_statements(production_sql))

    def test_target_guard_rejects_wrong_expected_database_before_connecting(self):
        with patch.object(production, "_connect_readonly") as connect:
            with self.assertRaisesRegex(ValueError, "owner-approved production database"):
                production._validate_target("postgresql://example", "some_other_database", "db.example.test")
        connect.assert_not_called()

    def test_target_guard_rejects_host_mismatch_before_database_connect(self):
        with patch("psycopg.conninfo.conninfo_to_dict", return_value={
            "dbname": "binance_publisher_production", "host": "other.example.test",
            "sslmode": "verify-full", "channel_binding": "require",
        }), patch.object(production, "_connect_readonly") as connect:
            with self.assertRaisesRegex(RuntimeError, "host allowlist mismatch"):
                production._validate_target(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                )
        connect.assert_not_called()

    def test_target_guard_rejects_weak_tls_before_database_connect(self):
        with patch("psycopg.conninfo.conninfo_to_dict", return_value={
            "dbname": "binance_publisher_production", "host": "db.example.test",
            "sslmode": "require", "channel_binding": "prefer",
        }), patch.object(production, "_connect_readonly") as connect:
            with self.assertRaisesRegex(RuntimeError, "verify-full"):
                production._validate_target(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                )
        connect.assert_not_called()

    def test_target_guard_confirms_connected_database_identity(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = ("binance_publisher_production",)
        with patch("psycopg.conninfo.conninfo_to_dict", return_value={
            "dbname": "binance_publisher_production", "host": "db.example.test",
            "sslmode": "verify-full", "channel_binding": "require",
        }), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_target(
                "postgresql://example", "binance_publisher_production", "db.example.test",
            )
        connection.close.assert_called_once()

    def test_target_guard_rejects_inactive_client_tls(self):
        connection = MagicMock()
        connection.pgconn.ssl_in_use = False
        with patch("psycopg.conninfo.conninfo_to_dict", return_value={
            "dbname": "binance_publisher_production", "host": "db.example.test",
            "sslmode": "verify-full", "channel_binding": "require",
        }), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "client TLS is not active"):
                production._validate_target(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                )
        connection.close.assert_called_once()

    def test_apply_requires_exact_production_database_identity(self):
        with patch.object(production, "_validate_production_migration_authority",
                          side_effect=RuntimeError("database identity mismatch")) as guard:
            with self.assertRaisesRegex(RuntimeError, "database identity mismatch"):
                production.apply_production_publication_migrations(
                    "postgresql://example", expected_database="binance_publisher_production",
                    allowed_host="db.example.test", migration_role="binance_publisher_migrator",
                )
        guard.assert_called_once()

    def test_apply_forwards_only_production_manifest_and_dedicated_role(self):
        with patch.object(production, "_validate_production_migration_authority"), \
             patch.object(production, "apply_postgres_migrations",
                          return_value=("0006_media_upload_receipts.sql",)) as apply:
            result = production.apply_production_publication_migrations(
                "postgresql://example", expected_database="binance_publisher_production",
                allowed_host="db.example.test", migration_role="binance_publisher_migrator",
            )
        self.assertEqual(result, ("0006_media_upload_receipts.sql",))
        args, kwargs = apply.call_args
        self.assertEqual(args[0], "postgresql://example")
        self.assertEqual(kwargs["migration_role"], "binance_publisher_migrator")
        self.assertEqual(Path(kwargs["migrations_dir"]).name, "publication_postgresql_production")

    def test_verification_rejects_disposable_only_migration_record(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (1,)
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "disposable-only publication migration 0007"):
                production.verify_production_publication_migrations(
                    "postgresql://example", expected_database="binance_publisher_production",
                    allowed_host="db.example.test",
                )
        connection.close.assert_called_once()

    def test_verification_uses_production_manifest(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(production, "_validate_target"), \
             patch.object(production, "_connect_readonly", return_value=connection), \
             patch.object(production, "verify_postgres_migrations",
                          return_value=("0006_media_upload_receipts.sql",)) as verify:
            result = production.verify_production_publication_migrations(
                "postgresql://example", expected_database="binance_publisher_production",
                allowed_host="db.example.test",
            )
        self.assertEqual(result, ("0006_media_upload_receipts.sql",))
        args, kwargs = verify.call_args
        self.assertEqual(args[0], "postgresql://example")
        self.assertEqual(Path(kwargs["migrations_dir"]).name, "publication_postgresql_production")

    def test_production_migrator_must_exist_as_nologin_and_be_granted_to_login(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [
            ("migration_login", False, False, False, False, False, True,
             False, False, False, False),
            None,
        ]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_production_migration_authority(
                "postgresql://example", "binance_publisher_production", "db.example.test",
                "binance_publisher_migrator",
            )
        connection.close.assert_called_once()

    def test_disposable_only_migration_in_ledger_blocks_production_authority(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [
            ("migration_login", False, False, False, False, False, True,
             False, False, False, False),
            (1,),
        ]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "disposable-only publication migration 0007"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_production_migrator_missing_fails_closed(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "role is absent"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_production_login_with_elevated_cluster_privileges_fails_closed(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (
            "owner_login", False, False, False, False, False, True,
            True, False, False, False,
        )
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "login role must not have"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )


if __name__ == "__main__":
    unittest.main()
