import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from layer1 import publication_postgres_production as production


def _preflight_row():
    return [
        "binance_publisher_migration_login",
        False, False, False, False, False, False, True,
        True, False, False, False, False, False, False,
        True, True, False, False, False, False,
    ]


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
        self.assertIn("0014_validation_results_runtime_grants.sql", names)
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
            if name not in {"0011_production_acceptance_receipts.sql", "0012_publication_media_runtime_grants.sql", "0013_publication_migration_ledger_runtime_readonly.sql", "0014_validation_results_runtime_grants.sql"}:
                self.assertEqual((target / name).read_bytes(), (source / name).read_bytes(), name)

    def test_runtime_migration_ledger_is_select_only(self):
        from layer1.onchain_postgres import _split_sql_statements
        source = Path("layer1/migrations/publication_postgresql_production/0013_publication_migration_ledger_runtime_readonly.sql").read_text()
        sql = " ".join(_split_sql_statements(source)).upper()
        self.assertIn("REVOKE ALL PRIVILEGES ON TABLE LAYER1_SCHEMA_MIGRATIONS", sql)
        self.assertIn("GRANT SELECT ON TABLE LAYER1_SCHEMA_MIGRATIONS TO BINANCE_PUBLISHER_APP", sql)
        self.assertNotIn("INSERT", sql)
        self.assertNotIn("UPDATE", sql)
        self.assertNotIn("DELETE", sql)

    def test_migration_role_provisioning_template_is_least_privilege_and_no_secret(self):
        from layer1.onchain_postgres import _split_sql_statements
        source = Path("scripts/provision_production_migration_roles.sql.template").read_text()
        sql = " ".join(_split_sql_statements(source)).upper()
        self.assertIn("CREATE ROLE BINANCE_PUBLISHER_MIGRATOR", sql)
        self.assertIn("NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS", sql)
        self.assertIn("CREATE ROLE BINANCE_PUBLISHER_MIGRATION_LOGIN", sql)
        self.assertIn("LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS", sql)
        self.assertIn("ALTER TABLE CONTENT_DRAFT_VALIDATION_RESULTS OWNER TO BINANCE_PUBLISHER_MIGRATOR", sql)
        self.assertIn("ALTER TABLE VISUAL_VALIDATION_RESULTS OWNER TO BINANCE_PUBLISHER_MIGRATOR", sql)
        self.assertIn("ALTER TABLE LAYER1_SCHEMA_MIGRATIONS OWNER TO BINANCE_PUBLISHER_MIGRATOR", sql)
        self.assertIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_PUBLISHER_OWNER WITH SET TRUE, INHERIT FALSE", sql)
        self.assertIn("REVOKE BINANCE_PUBLISHER_MIGRATOR FROM BINANCE_PUBLISHER_OWNER", sql)
        self.assertNotIn("PASSWORD", sql)

    def test_existing_owner_membership_remediation_is_explicit_and_verified(self):
        source = Path("scripts/remediate_production_migrator_owner_membership.sql.template").read_text()
        sql = " ".join(" ".join(statement.split()) for statement in source.split(";") if statement.strip()).upper()
        compact = "".join(sql.split())
        self.assertIn("FROM PG_AUTH_MEMBERS", sql)
        self.assertIn("PG_GET_USERBYID(MEMBERSHIP.GRANTOR)", compact)
        self.assertIn("CURRENT_USER", sql)
        self.assertIn("NEON ADMINISTRATOR INTERVENTION REQUIRED", sql)
        self.assertLess(sql.index("FROM PG_AUTH_MEMBERS"), sql.index("REVOKE BINANCE_PUBLISHER_MIGRATOR FROM BINANCE_PUBLISHER_OWNER"))
        self.assertIn("REVOKE BINANCE_PUBLISHER_MIGRATOR FROM BINANCE_PUBLISHER_OWNER", sql)
        self.assertIn("PG_HAS_ROLE('BINANCE_PUBLISHER_OWNER','BINANCE_PUBLISHER_MIGRATOR','SET')", compact)
        self.assertIn("PG_HAS_ROLE('BINANCE_PUBLISHER_OWNER','BINANCE_PUBLISHER_MIGRATOR','USAGE')", compact)
        self.assertNotIn("PG_HAS_ROLE('BINANCE_PUBLISHER_OWNER','BINANCE_PUBLISHER_MIGRATOR','MEMBER')", compact)
        self.assertIn("RAISE EXCEPTION", sql)
        self.assertIn("BEGIN", sql)
        self.assertIn("COMMIT", sql)
        self.assertNotIn("PASSWORD", sql)

    def test_owner_remediation_selects_only_the_current_grantors_membership_row(self):
        source = Path("scripts/remediate_production_migrator_owner_membership.sql.template").read_text()
        preflight = source.split("REVOKE binance_publisher_migrator FROM binance_publisher_owner", 1)[0]
        compact = "".join(preflight.upper().split())
        self.assertIn(
            "ANDMEMBERSHIP.GRANTOR=CURRENT_USER::REGROLE",
            compact,
            "multiple grantors can own rows for the same role/member pair; target the executing grantor row",
        )
        self.assertIn(
            "ANDNOT(MEMBERSHIP.ADMIN_OPTIONISTRUEANDMEMBERSHIP.INHERIT_OPTIONISFALSEANDMEMBERSHIP.SET_OPTIONISFALSE)",
            compact,
            "do not select the PostgreSQL bootstrap ADMIN-only row for remediation",
        )

    def test_validation_result_runtime_grants_are_read_insert_only(self):
        from layer1.onchain_postgres import _split_sql_statements
        source = Path("layer1/migrations/publication_postgresql_production/0014_validation_results_runtime_grants.sql").read_text()
        sql = " ".join(" ".join(statement.split()) for statement in _split_sql_statements(source)).upper()
        self.assertIn("REVOKE ALL PRIVILEGES ON TABLE CONTENT_DRAFT_VALIDATION_RESULTS, VISUAL_VALIDATION_RESULTS FROM BINANCE_PUBLISHER_APP", sql)
        self.assertIn("GRANT SELECT, INSERT ON TABLE CONTENT_DRAFT_VALIDATION_RESULTS, VISUAL_VALIDATION_RESULTS TO BINANCE_PUBLISHER_APP", sql)
        self.assertNotIn("UPDATE", sql)
        self.assertNotIn("DELETE", sql)
        self.assertNotIn("TRUNCATE", sql)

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
                          return_value=("0006_media_upload_receipts.sql",)) as apply, \
             patch.object(production, "_validate_migration_postconditions"):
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
        connection.execute.return_value.fetchone.side_effect = [_preflight_row(), (None,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_production_migration_authority(
                "postgresql://example", "binance_publisher_production", "db.example.test",
                "binance_publisher_migrator",
            )
        query = connection.execute.call_args_list[0].args[0]
        self.assertIn("pg_has_role(current_user,r.rolname,'SET')", query)
        self.assertIn("LEFT JOIN pg_roles legacy_owner", query)
        connection.close.assert_called_once()

    def test_preflight_checks_replication_attribute_for_migrator_and_login(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [_preflight_row(), (None,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_production_migration_authority(
                "postgresql://example", "binance_publisher_production", "db.example.test",
                "binance_publisher_migrator",
            )
        query = connection.execute.call_args_list[0].args[0]
        self.assertIn("r.rolreplication", query)
        self.assertIn("u.rolreplication", query)

    def test_migrator_replication_attribute_fails_closed(self):
        connection = MagicMock()
        row = _preflight_row()
        row[5] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "migrator must be NOLOGIN and hold no elevated cluster attributes"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_migration_login_replication_attribute_fails_closed(self):
        connection = MagicMock()
        row = _preflight_row()
        row[12] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "login role must not have elevated cluster privileges"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_migrator_must_not_be_a_member_of_any_other_role(self):
        connection = MagicMock()
        row = _preflight_row()
        row[19] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), (None,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "migrator must not be a member of any other role"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_migration_login_must_only_be_a_member_of_the_dedicated_migrator(self):
        connection = MagicMock()
        row = _preflight_row()
        row[20] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), (None,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "migration login must not have other role memberships"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_migration_login_must_have_set_role_option(self):
        connection = MagicMock()
        row = _preflight_row()
        row[7] = False
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "connection role cannot SET ROLE"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_disposable_only_migration_in_ledger_blocks_production_authority(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [_preflight_row(), ("layer1_schema_migrations",), (1,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "disposable-only publication migration 0007"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )
        connection.close.assert_called_once()

    def test_migrator_missing_schema_or_ownership_gate_fails_closed(self):
        connection = MagicMock()
        row = _preflight_row()
        row[16] = False
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "missing schema USAGE or CREATE"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_migrator_cannot_inherit_elevated_legacy_owner(self):
        connection = MagicMock()
        row = _preflight_row()
        row[17] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "must not inherit the elevated legacy owner"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_fresh_database_without_legacy_owner_role_is_supported(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [_preflight_row(), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_production_migration_authority(
                "postgresql://example", "binance_publisher_production", "db.example.test",
                "binance_publisher_migrator",
            )
        query = connection.execute.call_args_list[0].args[0]
        self.assertIn("LEFT JOIN pg_roles legacy_owner", query)
        self.assertIn("CASE WHEN legacy_owner.oid IS NULL THEN FALSE", query)

    def test_elevated_legacy_owner_must_not_be_member_of_production_migrator(self):
        connection = MagicMock()
        row = _preflight_row()
        row[18] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "legacy owner must not be a member of the production migrator"):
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

    def test_inheriting_migration_login_fails_closed(self):
        connection = MagicMock()
        row = _preflight_row()
        row[14] = True
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "must be NOINHERIT"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_production_login_with_elevated_cluster_privileges_fails_closed(self):
        connection = MagicMock()
        row = _preflight_row()
        row[9] = True
        connection.execute.return_value.fetchone.return_value = tuple(row)
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "login role must not have"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_only_exact_migration_login_role_is_accepted(self):
        connection = MagicMock()
        row = _preflight_row()
        row[0] = "other_login"
        connection.execute.return_value.fetchone.side_effect = [tuple(row), None]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "dedicated binance_publisher_migration_login"):
                production._validate_production_migration_authority(
                    "postgresql://example", "binance_publisher_production", "db.example.test",
                    "binance_publisher_migrator",
                )

    def test_fresh_database_preflight_does_not_require_migration_created_tables(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.side_effect = [_preflight_row(), (None,)]
        with patch.object(production, "_validate_target"), patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_production_migration_authority(
                "postgresql://example", "binance_publisher_production", "db.example.test",
                "binance_publisher_migrator",
            )
        query = connection.execute.call_args_list[0].args[0]
        self.assertNotIn("content_draft_validation_results", query)
        self.assertNotIn("publication_authorizations", query)

    def test_apply_checks_migration_created_ownership_after_migrations(self):
        with patch.object(production, "_validate_production_migration_authority"), \
             patch.object(production, "apply_postgres_migrations", return_value=("0001_publication_storage.sql",)), \
             patch.object(production, "_validate_migration_postconditions") as postconditions:
            production.apply_production_publication_migrations(
                "postgresql://example", expected_database="binance_publisher_production",
                allowed_host="db.example.test", migration_role="binance_publisher_migrator",
            )
        postconditions.assert_called_once_with("postgresql://example")


    def test_postconditions_reject_missing_migration_ownership_or_fk_privileges(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (True, True, True, True, False, True)
        with patch.object(production, "_connect_readonly", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "postconditions failed"):
                production._validate_migration_postconditions("postgresql://example")
        connection.close.assert_called_once()

    def test_postconditions_accept_complete_migration_ownership_and_fk_privileges(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (True, True, True, True, True, True)
        with patch.object(production, "_connect_readonly", return_value=connection):
            production._validate_migration_postconditions("postgresql://example")
        connection.close.assert_called_once()


    def test_disposable_migration_guard_allows_a_fresh_database_without_ledger(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (None,)
        production._reject_disposable_only_migration(connection)
        self.assertEqual(connection.execute.call_count, 1)

class FreshProductionMigrationRoleTemplateTests(unittest.TestCase):
    def test_fresh_bootstrap_template_uses_non_inheriting_set_only_membership(self):
        source = Path("scripts/provision_fresh_production_migration_roles.sql.template")
        self.assertTrue(source.is_file(), "fresh-production role template must exist")
        from layer1.onchain_postgres import _split_sql_statements
        source_text = source.read_text()
        sql = " ".join(" ".join(statement.split()) for statement in _split_sql_statements(source_text)).upper()
        self.assertIn("ADMIN-ONLY MEMBERSHIP", source_text.upper())
        self.assertIn("DO NOT TREAT PG_HAS_ROLE(..., 'MEMBER') ALONE AS PRIVILEGE USE", source_text.upper())
        self.assertIn("CREATE ROLE BINANCE_PUBLISHER_MIGRATOR", sql)
        self.assertIn("NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS", sql)
        self.assertIn("CREATE ROLE BINANCE_PUBLISHER_MIGRATION_LOGIN", sql)
        self.assertIn("LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS", sql)
        self.assertIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_PUBLISHER_MIGRATION_LOGIN WITH INHERIT FALSE, SET TRUE", sql)
        self.assertNotIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_PUBLISHER_OWNER", sql)
        self.assertNotIn("ALTER TABLE", sql)
        self.assertNotIn("PASSWORD", sql)


if __name__ == "__main__":
    unittest.main()
