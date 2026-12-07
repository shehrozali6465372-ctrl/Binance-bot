"""Contract tests for the one-time PostgreSQL role ownership handoff SQL."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from layer1.onchain_postgres import _split_sql_statements
from scripts.audit_onchain_postgres_roles import AUDIT_SEQUENCES, REQUIRED_TABLE_PRIVILEGES


ROOT = Path(__file__).resolve().parents[1]
HANDOFF_SQL = ROOT / "scripts" / "production" / "role_ownership_handoff.sql"

# These are the 47 public tables owned by binance_publisher_owner after the initial
# owner-run migrations: 35 pre-existing tables plus 12 newly created tables. The
# three pre-existing migrator-owned tables are intentionally excluded.
LEGACY_TABLES = {
    "content_draft_versions",
    "editorial_brief_versions",
    "image_generation_artifacts",
    "layer1_announcement_evidence",
    "layer1_announcement_revisions",
    "layer1_candidate_rejections",
    "layer1_candidate_scores",
    "layer1_candidates",
    "layer1_claim_verification_runs",
    "layer1_event_lifecycle",
    "layer1_event_revisions",
    "layer1_event_transitions",
    "layer1_identity_proofs",
    "layer1_market_analyses",
    "layer1_market_observations",
    "layer1_onchain_asset_mappings",
    "layer1_onchain_ingestion_blocks",
    "layer1_onchain_ingestion_checkpoints",
    "layer1_onchain_observations",
    "layer1_onchain_solana_slot_journal",
    "layer1_onchain_transfer_events",
    "layer1_research_package_versions",
    "layer1_run_lease",
    "layer1_runs",
    "layer1_trend_clusters",
    "layer1_trend_signals",
    "metrics",
    "opportunity_decisions",
    "post_analytics",
    "posts",
    "publication_attempts",
    "publication_authorizations",
    "publication_quota_reservations",
    "publication_reconciliation_events",
    "runs",
    "publication_media_upload_receipts",
    "publication_media_upload_intents",
    "publication_acceptance_receipts",
    "layer1_onchain_worker_leases",
    "layer1_onchain_solana_quarantine",
    "layer1_onchain_provider_request_buckets",
    "layer1_onchain_provider_quota_buckets",
    "layer1_onchain_ingestion_pages",
    "layer1_onchain_ingestion_page_acceptance_lifecycle",
    "layer1_onchain_ingestion_page_acceptances",
    "layer1_onchain_project_domain_associations",
    "layer1_onchain_project_domain_association_events",
}


class PostgresRoleOwnershipHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = HANDOFF_SQL.read_text(encoding="utf-8")
        cls.statements = _split_sql_statements(cls.source)

    def test_handoff_file_is_parseable_by_production_migration_splitter(self):
        self.assertTrue(self.statements)
        self.assertEqual(len(LEGACY_TABLES), 47)
        self.assertFalse(any(s.upper() in {"BEGIN", "COMMIT"} for s in self.statements))

    def test_only_preexisting_production_tables_are_transferred(self):
        actual = set()
        for statement in self.statements:
            match = re.fullmatch(
                r'ALTER TABLE public\."([^"]+)" OWNER TO binance_publisher_migrator',
                statement,
                flags=re.IGNORECASE,
            )
            if match:
                actual.add(match.group(1))
        self.assertEqual(actual, LEGACY_TABLES)

    def test_application_table_grants_match_role_audit_contract_exactly(self):
        actual = {}
        for statement in self.statements:
            match = re.fullmatch(
                r'GRANT (.+) ON TABLE public\."([^"]+)" TO binance_publisher_app',
                statement,
                flags=re.IGNORECASE,
            )
            if match:
                actual[match.group(2)] = {p.strip().upper() for p in match.group(1).split(",")}
        expected = {table: set(privileges) for table, privileges in REQUIRED_TABLE_PRIVILEGES.items()}
        self.assertEqual(actual, expected)

    def test_application_sequence_grants_match_role_audit_contract(self):
        sequence_statements = [
            statement for statement in self.statements
            if statement.upper().startswith("GRANT SELECT, USAGE ON SEQUENCE ")
        ]
        self.assertEqual(len(sequence_statements), 1)
        match = re.fullmatch(
            r"GRANT SELECT, USAGE ON SEQUENCE (.+) TO binance_publisher_app",
            sequence_statements[0],
            flags=re.IGNORECASE,
        )
        self.assertIsNotNone(match)
        actual = {
            item.strip().removeprefix('public.').strip('"')
            for item in match.group(1).split(",")
        }
        self.assertEqual(actual, set(AUDIT_SEQUENCES))

    def test_role_switch_and_privilege_cleanup_are_ordered_safely(self):
        positions = {statement: self.statements.index(statement) for statement in (
            "SET LOCAL ROLE binance_publisher_migrator",
            "RESET ROLE",
            "REVOKE SET OPTION FOR binance_publisher_migrator FROM binance_publisher_owner",
        )}
        transfer_positions = [
            i for i, statement in enumerate(self.statements)
            if statement.startswith("ALTER TABLE public.")
        ]
        self.assertTrue(transfer_positions)
        self.assertLess(max(transfer_positions), positions["SET LOCAL ROLE binance_publisher_migrator"])
        self.assertLess(positions["SET LOCAL ROLE binance_publisher_migrator"], positions["RESET ROLE"])
        self.assertLess(positions["RESET ROLE"], positions["REVOKE SET OPTION FOR binance_publisher_migrator FROM binance_publisher_owner"])

    def test_handoff_removes_broad_defaults_before_granting_runtime_access(self):
        joined = "\n".join(self.statements).upper()
        self.assertIn("ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_OWNER REVOKE ALL ON TABLES FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES FOR ROLE BINANCE_PUBLISHER_OWNER IN SCHEMA PUBLIC REVOKE ALL ON TABLES FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES IN SCHEMA PUBLIC REVOKE ALL ON TABLES FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA PUBLIC FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA PUBLIC FROM BINANCE_PUBLISHER_APP", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES IN SCHEMA PUBLIC GRANT SELECT, USAGE ON SEQUENCES TO BINANCE_PUBLISHER_APP", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES REVOKE ALL ON SEQUENCES FROM PUBLIC", joined)
        self.assertIn("ALTER DEFAULT PRIVILEGES IN SCHEMA PUBLIC REVOKE ALL ON SEQUENCES FROM PUBLIC", joined)
        self.assertIn("REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA PUBLIC FROM PUBLIC", joined)
        self.assertIn("REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA PUBLIC FROM PUBLIC", joined)
        self.assertIn("GRANT CREATE ON SCHEMA PUBLIC TO BINANCE_PUBLISHER_MIGRATOR", joined)
        self.assertIn("GRANT BINANCE_PUBLISHER_MIGRATOR TO BINANCE_PUBLISHER_OWNER WITH SET TRUE", joined)


if __name__ == "__main__":
    unittest.main()
