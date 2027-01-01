"""PostgreSQL integration tests for Module 9 durable on-chain storage.

Set TEST_POSTGRES_DSN to a dedicated database named binance_onchain_test.
Local databases are accepted by default. A remote test server requires an exact
TEST_POSTGRES_ALLOWED_HOST allowlist entry and TLS; other hosts are rejected.
"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

TEST_DSN = os.environ.get("TEST_POSTGRES_DSN")


def _attach_test_provider_receipt_capture(provider, provider_name, network_id):
    """Make fake provider calls emit valid test-only receipts for page-HMAC integration tests."""
    import functools
    from datetime import datetime, timezone
    from layer1.onchain_providers import (
        ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
        _approved_endpoint_profile_sha256,
    )

    endpoint_fingerprint = _approved_endpoint_profile_sha256(provider_name, network_id)
    if endpoint_fingerprint is None:
        raise AssertionError("test provider/network has no approved endpoint profile")

    for method_name in dir(provider):
        if method_name.startswith("_"):
            continue
        original = getattr(provider, method_name)
        if not callable(original):
            continue

        @functools.wraps(original)
        def captured(*args, _original=original, _method_name=method_name, **kwargs):
            collector = _ACTIVE_PAGE_RECEIPTS.get()
            if collector is not None:
                collector.append(ProviderResponseReceipt(
                    sequence=len(collector) + 1,
                    provider=provider_name,
                    network_id=network_id,
                    method={
                        "bitcoin-mainnet": "getblockheader",
                        "ethereum-mainnet": "eth_getBlockByNumber",
                        "bnb-smart-chain-mainnet": "eth_getBlockByNumber",
                        "solana-mainnet": "getBlock",
                        "xrpl-mainnet": "ledger",
                    }[network_id],
                    request_sha256="a" * 64,
                    response_sha256="b" * 64,
                    response_bytes=128,
                    http_status=200,
                    received_at=datetime.now(timezone.utc).isoformat(),
                    endpoint_profile_sha256=endpoint_fingerprint,
                ))
            return _original(*args, **kwargs)

        setattr(provider, method_name, captured)


class PostgresAdapterContractTests(unittest.TestCase):
    def test_postgres_ingestion_page_listing_uses_primary_key_keyset_and_limit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self): return [("cursor", "page-2")]

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(
            store.list_ingestion_pages(limit=7, after_page_id="page-1"),
            (("cursor", "page-2"),),
        )
        self.assertIn("page_id > %s", store.conn.query)
        self.assertIn("ORDER BY page_id LIMIT %s", store.conn.query)
        self.assertEqual(store.conn.params, ["page-1", 7])

    def test_postgres_pending_acceptance_listing_filters_evidence_and_uses_keyset_limit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self): return [("cursor", "pending-page")]

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(
            store.list_pending_page_acceptances(limit=5, after_page_id="prior-page"),
            (("cursor", "pending-page"),),
        )
        self.assertIn("p.page_material_json->'events'", store.conn.query)
        self.assertIn("p.receipts_json <> '[]'::jsonb", store.conn.query)
        self.assertIn("AND p.page_id > %s ORDER BY p.page_id LIMIT %s", store.conn.query)
        self.assertEqual(store.conn.params, ["prior-page", 5])

    def test_postgres_all_event_page_query_uses_complete_c_keyset_and_limit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self): return []

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(store.list_all_events_page(
            canonical_only=True, limit=9,
            after=("bnb-smart-chain-mainnet", 42, "tx", "event", "alchemy", "scope"),
        ), [])
        self.assertIn('network_id COLLATE "C", block_number', store.conn.query)
        self.assertIn('provider COLLATE "C", scope COLLATE "C") >', store.conn.query)
        self.assertIn('ORDER BY network_id COLLATE "C"', store.conn.query)
        self.assertEqual(store.conn.params, [
            "bnb-smart-chain-mainnet", 42, "tx", "event", "alchemy", "scope", 9,
        ])

    def test_postgres_network_event_page_query_uses_complete_c_keyset_and_limit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self): return []

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(store.list_events_page(
            "bnb-smart-chain-mainnet", limit=4,
            after=(42, "tx", "event", "alchemy", "scope"),
        ), [])
        self.assertIn('block_number, transaction_hash COLLATE "C"', store.conn.query)
        self.assertIn('provider COLLATE "C", scope COLLATE "C") >', store.conn.query)
        self.assertEqual(store.conn.params, [
            "bnb-smart-chain-mainnet", 42, "tx", "event", "alchemy", "scope", 4,
        ])

    def test_postgres_invalidated_acceptance_listing_uses_keyset_limit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self):
                return [("cursor", "invalid-page", "CANONICAL_EVIDENCE_REORGED", [], None,
                         None, None, None, None, None)]

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        result = store.list_invalidated_page_acceptances(limit=3, after_page_id="prior-page")
        self.assertEqual(result[0]["page_id"], "invalid-page")
        self.assertIn("(l.invalidated_at, l.page_id) > (SELECT invalidated_at, page_id", store.conn.query)
        self.assertIn("ORDER BY l.invalidated_at, l.page_id LIMIT %s", store.conn.query)
        self.assertEqual(store.conn.params, ["prior-page", 3])

    def test_postgres_bounded_page_methods_reject_invalid_limits_before_sql(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Connection:
            def execute(self, *args, **kwargs):
                raise AssertionError("invalid page options must be rejected before SQL")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        for method in (store.list_ingestion_pages, store.list_pending_page_acceptances,
                       store.list_invalidated_page_acceptances):
            with self.subTest(method=method.__name__), self.assertRaises(ValueError):
                method(limit=0)
            with self.subTest(method=method.__name__), self.assertRaises(ValueError):
                method(after_page_id=" ")

    def test_postgres_checkpoint_over_one_mib_is_rejected_before_database_write(self):
        from layer1.onchain_ingestion import MAX_ONCHAIN_CHECKPOINT_BYTES
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class NoWriteConnection:
            def __init__(self): self.calls = 0
            def execute(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("oversized checkpoint must be rejected before SQL")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = NoWriteConnection()
        with self.assertRaisesRegex(ValueError, "checkpoint exceeds configured byte limit"):
            store.commit_page(
                "oversized-postgres-checkpoint", {"opaque": "x" * MAX_ONCHAIN_CHECKPOINT_BYTES},
                (), expected_cursor=None,
            )
        self.assertEqual(store.conn.calls, 0)

    def test_postgres_save_verified_defaults_to_constructor_bound_ingestion_store(self):
        from types import SimpleNamespace
        from layer1.onchain_postgres import PostgresOnChainStore

        class Engine:
            def __init__(self):
                self.ingestion_store = None

            def validate(self, eligibility, mapping, observation, *, ingestion_store=None,
                         provenance=None):
                self.ingestion_store = ingestion_store
                return SimpleNamespace(status="UNVERIFIED", reason_code="TEST_REJECTION")

        ingestion = object()
        engine = Engine()
        store = object.__new__(PostgresOnChainStore)
        store.engine = engine
        store.ingestion_store = ingestion
        with self.assertRaisesRegex(ValueError, "TEST_REJECTION"):
            store.save_verified(object(), object(), object(), provenance=object())
        self.assertIs(engine.ingestion_store, ingestion)

    def test_postgres_pending_solana_quarantine_query_uses_full_keyset_order(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self):
                return [("signature", 12, 3, "block-hash", {}, "a" * 64)]

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        result = store.list_pending_solana_quarantine(
            "solana-mainnet", "alchemy", "scope", limit=7,
            after=(11, 2, "prior-signature"),
        )
        self.assertEqual(result[0]["slot"], 12)
        self.assertIn('signature COLLATE "C") > (%s, %s, %s)', store.conn.query)
        self.assertIn('ORDER BY slot, transaction_index, signature COLLATE "C" LIMIT %s', store.conn.query)
        self.assertEqual(store.conn.params, ["solana-mainnet", "alchemy", "scope", 11, 2, "prior-signature", 7])

    def test_postgres_pending_solana_quarantine_rejects_malformed_keyset_before_sql(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Connection:
            def execute(self, *args, **kwargs):
                raise AssertionError("invalid continuation must be rejected before SQL")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "continuation key"):
            store.list_pending_solana_quarantine(
                "solana-mainnet", "alchemy", "scope", after=(True, 0, "signature"),
            )

    def test_postgres_receipt_iterator_uses_one_page_keyset_query(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchone(self): return None

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(tuple(store.iter_page_receipts("cursor")), ())
        self.assertIn("WHERE cursor_key=%s", store.conn.query)
        self.assertIn("ORDER BY created_at, page_id LIMIT 1", store.conn.query)
        self.assertEqual(store.conn.params, ["cursor"])

    def test_postgres_pending_query_surfaces_unreceipted_evidence_pages(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Result:
            def fetchall(self):
                return [("cursor-events", "a" * 64), ("cursor-invalid", "c" * 64)]

        class Connection:
            def execute(self, query, params=None):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        self.assertEqual(
            store.list_pending_page_acceptances(),
            (("cursor-events", "a" * 64), ("cursor-invalid", "c" * 64)),
        )
        self.assertIn("page_material_json->'events'", store.conn.query)

    def test_postgres_list_page_receipts_rejects_sequence_gaps_even_when_digest_matches(self):
        import hashlib
        from dataclasses import asdict
        from layer1.onchain_ingestion import OnChainIngestionStore
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import ProviderResponseReceipt

        receipt = ProviderResponseReceipt(
            sequence=2, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
        )
        page_material = {"cursor_key": "cursor"}
        page_id = hashlib.sha256(
            OnChainIngestionStore._canonical(page_material).encode("utf-8")
        ).hexdigest()
        payload = [asdict(receipt)]
        receipt_digest = hashlib.sha256(
            OnChainIngestionStore._canonical(payload).encode("utf-8")
        ).hexdigest()

        class Result:
            def fetchone(self):
                return (page_id, page_material, receipt_digest, payload)

        class Connection:
            def execute(self, query, params):
                self.query, self.params = query, params
                return Result()

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "receipt sequence"):
            store.list_page_receipts("cursor")

    def test_postgres_page_commit_rejects_omitted_checkpoint_snapshot_before_database_access(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        store = object.__new__(PostgresOnChainIngestionStore)
        with self.assertRaisesRegex(ValueError, "expected_cursor"):
            store.commit_page("cursor", {"next": 1}, ())

    def test_postgres_new_page_commit_rejects_receipt_without_endpoint_profile_fingerprint(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        store = object.__new__(PostgresOnChainIngestionStore)
        with self.assertRaisesRegex(ValueError, "endpoint profile fingerprint"):
            store.commit_page(
                "cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=("bnb-smart-chain-mainnet", "alchemy", "contract:test"),
                provider_receipts=captured(),
            )

    def test_postgres_new_page_commit_rejects_fingerprint_outside_approved_profile(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="f" * 64,
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        store = object.__new__(PostgresOnChainIngestionStore)
        with self.assertRaisesRegex(ValueError, "approved provider/network endpoint profile"):
            store.commit_page(
                "cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=("bnb-smart-chain-mainnet", "alchemy", "contract:test"),
                provider_receipts=captured(),
            )

    def test_postgres_anchor_observation_page_rejects_unapproved_endpoint_id(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _approved_endpoint_profile_sha256, _capture_provider_run_receipts,
            drain_provider_run_receipts,
        )
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getBlockByNumber", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256=_approved_endpoint_profile_sha256(
                "alchemy", "bnb-smart-chain-mainnet",
            ),
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        observation = {
            "observation_id": "obs-1", "mapping_id": "mapping-1",
            "asset_id": "asset-1", "network_id": "bnb-smart-chain-mainnet",
            "chain_id": "56", "provider": "alchemy",
            "endpoint_id": "unapproved-endpoint-alias",
            "observation_type": "TRANSFER", "block_height": 100,
            "block_hash": "b" * 66, "transaction_hash": "a" * 66,
            "block_time": "2026-11-26T12:00:00+00:00",
            "observed_at": "2026-11-26T12:00:01+00:00",
            "finality": "FINALIZED",
            "finality_reference": "eth_getBlockByNumber:finalized",
            "scope": "contract:0x" + "1" * 40,
        }
        store = object.__new__(PostgresOnChainIngestionStore)
        with self.assertRaisesRegex(ValueError, "endpoint_id does not match"):
            store.commit_page(
                "cursor", {
                    "finalized_height": 100,
                    "finality_reference": "eth_getBlockByNumber:finalized",
                }, (), expected_cursor=None,
                scope_identity=(
                    "bnb-smart-chain-mainnet", "alchemy", observation["scope"],
                ),
                canonical_blocks=({
                    "network_id": "bnb-smart-chain-mainnet", "provider": "alchemy",
                    "scope": observation["scope"], "block_number": 100,
                    "block_hash": observation["block_hash"],
                    "block_time": observation["block_time"],
                },),
                provider_receipts=captured(),
                provider_observations=(observation,),
            )

    def test_project_domain_association_postgres_contract_is_fail_closed(self):
        from pathlib import Path
        from layer1.onchain_postgres import PostgresOnChainStore
        from layer1.onchain import OnChainProjectDomainAssociation
        migration = Path("layer1/migrations/postgresql/0007_project_domain_association_registry.sql").read_text()
        self.assertIn("layer1_onchain_project_domain_associations", migration)
        self.assertIn("lifecycle_state IN ('PENDING', 'REVOKED', 'SUPERSEDED')", migration)
        event_migration = Path("layer1/migrations/postgresql/0008_project_domain_association_events.sql").read_text()
        self.assertIn("layer1_onchain_project_domain_association_events", event_migration)
        self.assertIn("REVOKE UPDATE, DELETE", event_migration)
        self.assertIn("REVOKE UPDATE, DELETE ON layer1_onchain_project_domain_associations", event_migration)
        self.assertIn("SUBMITTED", event_migration)
        class Connection:
            def execute(self, query, params):
                return type("Result", (), {"fetchone": lambda self: None})()
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        self.assertFalse(store.is_project_domain_association_active("not-present"))
        self.assertIsNone(store.get_project_domain_association("not-present"))

        class Transaction:
            def __init__(self, connection): self.connection = connection
            def __enter__(self): return self
            def __exit__(self, exc_type, exc, tb):
                self.connection.rolled_back = exc_type is not None
                return False
        class InsertResult:
            def fetchone(self): return ("assoc-pg-test",)
        class AtomicConnection:
            def __init__(self): self.calls = []; self.rolled_back = False
            def transaction(self): return Transaction(self)
            def execute(self, query, params):
                self.calls.append((query, params))
                if "INSERT INTO layer1_onchain_project_domain_associations" in query:
                    return InsertResult()
                if "INSERT INTO layer1_onchain_project_domain_association_events" in query:
                    raise RuntimeError("synthetic event insert failure")
                raise AssertionError("unexpected SQL")
        from datetime import datetime, timedelta, timezone
        association = OnChainProjectDomainAssociation(
            association_id="assoc-pg-test", project_id="project:test",
            normalized_domain="project.example", network_id="ethereum-mainnet",
            asset_identifier="contract:0x" + "1" * 40,
            attribution_evidence_type="OFFICIAL_CHANNEL_CROSS_LINK",
            attribution_evidence_ref="evidence://review/1", attribution_evidence_sha256="a" * 64,
            domain_control_evidence_type="NOT_PROVIDED",
            domain_control_evidence_ref="evidence://review/2", domain_control_evidence_sha256="b" * 64,
            policy_owner_id="project-owner", approved_at=datetime.now(timezone.utc).isoformat(),
            policy_version="project-domain-v1", expires_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        )
        atomic_store = object.__new__(PostgresOnChainStore)
        atomic_store.conn = AtomicConnection()
        with self.assertRaisesRegex(RuntimeError, "synthetic event insert failure"):
            atomic_store.save_project_domain_association(association)
        self.assertTrue(atomic_store.conn.rolled_back)
        self.assertEqual(len(atomic_store.conn.calls), 2)

    def test_project_domain_association_postgres_jsonb_dict_reconstructs_typed_record(self):
        from datetime import datetime, timedelta, timezone
        from layer1.onchain import OnChainProjectDomainAssociation
        from layer1.onchain_postgres import PostgresOnChainStore

        payload = {
            "association_id": "assoc-jsonb", "project_id": "project:test",
            "normalized_domain": "project.example", "network_id": "ethereum-mainnet",
            "asset_identifier": "contract:0x" + "1" * 40,
            "attribution_evidence_type": "OFFICIAL_CHANNEL_CROSS_LINK",
            "attribution_evidence_ref": "evidence://review/1",
            "attribution_evidence_sha256": "a" * 64,
            "domain_control_evidence_type": "NOT_PROVIDED",
            "domain_control_evidence_ref": "evidence://review/2",
            "domain_control_evidence_sha256": "b" * 64,
            "policy_owner_id": "project-owner",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "policy_version": "project-domain-v1",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "supersedes_association_id": None,
        }
        class Connection:
            def execute(self, query, params):
                row = (
                    "assoc-jsonb", "project:test", "project.example", "ethereum-mainnet",
                    "contract:0x" + "1" * 40, payload,
                )
                return type("Result", (), {"fetchone": lambda self: row})()
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        result = store.get_project_domain_association("assoc-jsonb")
        self.assertIsInstance(result, OnChainProjectDomainAssociation)
        self.assertEqual(result.association_id, "assoc-jsonb")
        self.assertEqual(result.normalized_domain, "project.example")

    def test_project_domain_association_postgres_rejects_payload_row_identity_mismatch(self):
        from datetime import datetime, timedelta, timezone
        from layer1.onchain_postgres import PostgresOnChainStore

        payload = {
            "association_id": "payload-attacker", "project_id": "project:test",
            "normalized_domain": "project.example", "network_id": "ethereum-mainnet",
            "asset_identifier": "contract:0x" + "1" * 40,
            "attribution_evidence_type": "OFFICIAL_CHANNEL_CROSS_LINK",
            "attribution_evidence_ref": "evidence://review/1",
            "attribution_evidence_sha256": "a" * 64,
            "domain_control_evidence_type": "NOT_PROVIDED",
            "domain_control_evidence_ref": "evidence://review/2",
            "domain_control_evidence_sha256": "b" * 64,
            "policy_owner_id": "project-owner",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "policy_version": "project-domain-v1",
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "supersedes_association_id": None,
        }
        class Connection:
            def execute(self, query, params):
                if "SELECT payload_json FROM" in query:
                    row = (payload,)
                else:
                    row = (
                        "row-association", "project:test", "project.example",
                        "ethereum-mainnet", "contract:0x" + "1" * 40, payload,
                    )
                return type("Result", (), {"fetchone": lambda self: row})()
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        self.assertIsNone(store.get_project_domain_association("row-association"))

    def test_project_domain_association_postgres_malformed_jsonb_fails_closed(self):
        from layer1.onchain_postgres import PostgresOnChainStore

        class Connection:
            def execute(self, query, params):
                row = ("broken", "project:test", "project.example", "ethereum-mainnet",
                       "contract:0x" + "1" * 40, {"association_id": "broken"})
                return type("Result", (), {"fetchone": lambda self: row})()
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        self.assertIsNone(store.get_project_domain_association("broken"))

    def test_postgres_adapters_and_migration_runner_are_available(self):
        from layer1.onchain_postgres import (
            PostgresOnChainIngestionStore, PostgresOnChainStore,
            StaleCheckpointError, CanonicalBlockConflict, apply_postgres_migrations,
        )
        self.assertTrue(callable(PostgresOnChainIngestionStore))
        self.assertTrue(callable(PostgresOnChainStore))
        self.assertTrue(issubclass(StaleCheckpointError, RuntimeError))
        self.assertTrue(issubclass(CanonicalBlockConflict, RuntimeError))
        self.assertTrue(callable(apply_postgres_migrations))


    def test_postgres_page_commit_rejects_naive_canonical_block_time_before_database_access(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Connection:
            def transaction(self):
                raise AssertionError("database transaction must not start for invalid canonical block time")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "timezone-aware ISO-8601"):
            store.commit_page(
                "cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=("ethereum-mainnet", "alchemy", "contract:0x" + "1" * 40),
                canonical_blocks=({
                    "network_id": "ethereum-mainnet", "provider": "alchemy",
                    "scope": "contract:0x" + "1" * 40, "block_number": 1,
                    "block_hash": "0x" + "a" * 64,
                    "block_time": "2026-11-27T12:00:00",
                },),
            )

    def test_postgres_page_commit_rejects_naive_produced_solana_slot_time_before_database_access(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore

        class Connection:
            def transaction(self):
                raise AssertionError("database transaction must not start for invalid Solana slot time")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "timezone-aware ISO-8601"):
            store.commit_page(
                "cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=("solana-mainnet", "alchemy", "address:" + "A" * 32),
                canonical_slots=({
                    "network_id": "solana-mainnet", "provider": "alchemy",
                    "scope": "address:" + "A" * 32, "slot": 1,
                    "produced": True, "block_hash": "B" * 32,
                    "block_time": "2026-11-27T12:00:00",
                },),
            )

    def test_postgres_contract_accepts_produced_slot_with_unknown_time_and_quarantine(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from tests.test_solana_normalization import BLOCKHASH, SIGNATURE

        class Connection:
            def transaction(self):
                raise AssertionError("validation passed; transaction boundary reached")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        scope = "address:wallet-test:mapping:sol-usdc-v1"
        with self.assertRaisesRegex(AssertionError, "transaction boundary reached"):
            store.commit_page(
                "cursor", {"next_slot": 2}, (), expected_cursor=None,
                scope_identity=("solana-mainnet", "alchemy", scope),
                canonical_slots=({
                    "network_id": "solana-mainnet", "provider": "alchemy",
                    "scope": scope, "slot": 1, "produced": True,
                    "block_hash": BLOCKHASH, "block_time": None,
                },),
                solana_quarantine_records=({
                    "signature": SIGNATURE, "slot": 1, "transaction_index": 0,
                    "block_hash": BLOCKHASH,
                    "payload": {
                        "block_time": None,
                        "raw": {"slot": 1, "transaction": {"signatures": [SIGNATURE], "message": {}}, "meta": {"err": None}},
                        "observed_at": "2026-11-27T12:00:00+00:00",
                    },
                },),
                worker_lease=__import__("layer1.onchain_worker_leases", fromlist=["WorkerLease"]).WorkerLease(
                    "solana-mainnet", "alchemy", scope, "contract-test", 1, 9999999999, "x" * 43,
                ),
            )

    def test_postgres_contract_rejects_boolean_raw_slot_alias_in_quarantine(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from tests.test_solana_normalization import BLOCKHASH, SIGNATURE

        class Connection:
            def transaction(self):
                raise AssertionError("validation passed; transaction boundary reached")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        scope = "address:wallet-test:mapping:sol-usdc-v1"
        with self.assertRaisesRegex(ValueError, "Solana quarantine transaction record is malformed"):
            store.commit_page(
                "cursor", {"next_slot": 2}, (), expected_cursor=None,
                scope_identity=("solana-mainnet", "alchemy", scope),
                canonical_slots=({
                    "network_id": "solana-mainnet", "provider": "alchemy",
                    "scope": scope, "slot": 1, "produced": True,
                    "block_hash": BLOCKHASH, "block_time": None,
                },),
                solana_quarantine_records=({
                    "signature": SIGNATURE, "slot": 1, "transaction_index": 0,
                    "block_hash": BLOCKHASH,
                    "payload": {
                        "block_time": None, "raw": {"slot": True},
                        "observed_at": "2026-11-27T12:00:00+00:00",
                    },
                },),
            )

    def test_postgres_contract_rejects_raw_block_time_mismatch_in_quarantine(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from tests.test_solana_normalization import BLOCKHASH, SIGNATURE

        class Connection:
            def transaction(self):
                raise AssertionError("validation passed; transaction boundary reached")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        scope = "address:wallet-test:mapping:sol-usdc-v1"
        with self.assertRaisesRegex(ValueError, "Solana quarantine transaction record is malformed"):
            store.commit_page(
                "cursor", {"next_slot": 2}, (), expected_cursor=None,
                scope_identity=("solana-mainnet", "alchemy", scope),
                canonical_slots=({
                    "network_id": "solana-mainnet", "provider": "alchemy",
                    "scope": scope, "slot": 1, "produced": True,
                    "block_hash": BLOCKHASH, "block_time": None,
                },),
                solana_quarantine_records=({
                    "signature": SIGNATURE, "slot": 1, "transaction_index": 0,
                    "block_hash": BLOCKHASH,
                    "payload": {
                        "block_time": 100, "raw": {"slot": 1, "blockTime": 101},
                        "observed_at": "2026-11-27T12:00:00+00:00",
                    },
                },),
            )

    def test_postgres_contract_rejects_missing_transaction_execution_status_in_quarantine(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from tests.test_solana_normalization import BLOCKHASH, SIGNATURE

        class Connection:
            def transaction(self):
                raise AssertionError("validation passed; transaction boundary reached")

        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        scope = "address:wallet-test:mapping:sol-usdc-v1"
        with self.assertRaisesRegex(ValueError, "Solana quarantine transaction record is malformed"):
            store.commit_page(
                "cursor", {"next_slot": 2}, (), expected_cursor=None,
                scope_identity=("solana-mainnet", "alchemy", scope),
                canonical_slots=({
                    "network_id": "solana-mainnet", "provider": "alchemy",
                    "scope": scope, "slot": 1, "produced": True,
                    "block_hash": BLOCKHASH, "block_time": None,
                },),
                solana_quarantine_records=({
                    "signature": SIGNATURE, "slot": 1, "transaction_index": 0,
                    "block_hash": BLOCKHASH,
                    "payload": {
                        "block_time": None,
                        "raw": {"slot": 1, "transaction": {"signatures": [SIGNATURE], "message": {}}, "meta": {}},
                        "observed_at": "2026-11-27T12:00:00+00:00",
                    },
                },),
            )

    def test_solana_timestamp_quarantine_migration_relaxes_only_produced_slot_time(self):
        from pathlib import Path
        migration = Path("layer1/migrations/postgresql/0005_solana_timestamp_quarantine.sql").read_text()
        self.assertIn("solana_slot_journal_time_quarantine_check", migration)
        self.assertIn("produced = TRUE AND block_hash IS NOT NULL", migration)
        self.assertIn("layer1_onchain_solana_quarantine", migration)
        self.assertIn("REFERENCES layer1_onchain_ingestion_pages(page_id)", migration)


def _dedicated_local_test_dsn():
    if not TEST_DSN:
        return False
    from tests.postgres_test_support import validate_postgres_test_target
    validate_postgres_test_target(TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip())
    return True


@unittest.skipUnless(TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresOnChainIngestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _dedicated_local_test_dsn():
            raise RuntimeError("PostgreSQL integration tests require a dedicated local test database")
        from layer1.onchain_postgres import apply_postgres_migrations
        apply_postgres_migrations(TEST_DSN)

    def setUp(self):
        import psycopg
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        self.conn = psycopg.connect(TEST_DSN, autocommit=True)
        self.conn.execute("""
            TRUNCATE TABLE
                layer1_onchain_observations,
                layer1_onchain_asset_mappings,
                layer1_onchain_transfer_events,
                layer1_onchain_ingestion_blocks,
                layer1_onchain_solana_slot_journal,
                layer1_onchain_ingestion_page_acceptances,
                layer1_onchain_ingestion_pages,
                layer1_onchain_ingestion_checkpoints,
                layer1_onchain_worker_leases
            RESTART IDENTITY CASCADE
        """)
        self.conn.close()
        self._lease_stores = {}
        self._leases = {}
        self.store = self._lease_aware_store(PostgresOnChainIngestionStore(TEST_DSN))
        from layer1.onchain_worker_leases import PostgresOnChainWorkerLeaseStore
        self.worker_lease_store = PostgresOnChainWorkerLeaseStore(TEST_DSN)

    def _lease_for_scope(self, scope_identity):
        from layer1.onchain_worker_leases import PostgresOnChainWorkerLeaseStore
        identity = tuple(scope_identity)
        if identity not in self._leases:
            lease_store = PostgresOnChainWorkerLeaseStore(TEST_DSN)
            self._lease_stores[identity] = lease_store
            self._leases[identity] = lease_store.acquire(
                *identity, "postgres-test-worker-" + str(len(self._leases) + 1),
                lease_seconds=120,
            )
        else:
            lease_store = self._lease_stores[identity]
            self._leases[identity] = lease_store.renew(
                self._leases[identity], lease_seconds=120,
            )
        return self._leases[identity]

    def _lease_aware_store(self, store):
        original_commit = store.commit_page
        def commit_page(*args, **kwargs):
            if kwargs.get("worker_lease") is None:
                kwargs["worker_lease"] = self._lease_for_scope(kwargs["scope_identity"])
            return original_commit(*args, **kwargs)
        store.commit_page = commit_page
        original_advance = store.advance_checkpoint
        def advance_checkpoint(*args, **kwargs):
            if kwargs.get("worker_lease") is None:
                kwargs["worker_lease"] = self._lease_for_scope(kwargs["scope_identity"])
            return original_advance(*args, **kwargs)
        store.advance_checkpoint = advance_checkpoint
        original_reconcile = store.reconcile_block
        def reconcile_block(network_id, block_number, canonical_hash, provider=None, scope=None, **kwargs):
            if kwargs.get("worker_lease") is None and isinstance(provider, str) and provider.strip() and isinstance(scope, str) and scope.strip():
                kwargs["worker_lease"] = self._lease_for_scope((network_id, provider, scope))
            return original_reconcile(
                network_id, block_number, canonical_hash, provider=provider, scope=scope, **kwargs,
            )
        store.reconcile_block = reconcile_block
        return store

    def tearDown(self):
        from layer1.onchain_worker_leases import WorkerLeaseLost
        for identity, lease in tuple(self._leases.items()):
            try:
                self._lease_stores[identity].release(lease)
            except WorkerLeaseLost:
                pass
        for lease_store in self._lease_stores.values():
            lease_store.close()
        self.worker_lease_store.close()
        self.store.close()

    def event(self, event_id="event-1", block_hash="b" * 64, status="CANONICAL"):
        from layer1.onchain_ingestion import NormalizedTransferEvent
        return NormalizedTransferEvent(
            event_id=event_id, network_id="bnb-smart-chain-mainnet",
            provider="alchemy", scope="contract:0x" + "1" * 40,
            asset_id="coingecko:example", mapping_id="example-bnb-v1",
            transaction_hash="a" * 64, block_number=100, block_hash=block_hash,
            event_index=2, from_address="0x" + "2" * 40,
            to_address="0x" + "3" * 40, amount_raw="12345", decimals=18,
            block_time="2026-11-11T12:00:00+00:00",
            observed_at="2026-11-11T12:00:01+00:00",
            canonical_status=status, provenance="eth_getLogs",
        )

    @property
    def identity(self):
        return ("bnb-smart-chain-mainnet", "alchemy", "contract:0x" + "1" * 40)

    def commit(self, cursor, event=None, *, expected=None, blocks=(), slots=(), allow_recanonicalized=False):
        return self.store.commit_page(
            "alchemy:bnb:contract-1", cursor, [event] if event else (),
            expected_cursor=expected, scope_identity=self.identity,
            canonical_blocks=blocks, canonical_slots=slots,
            allow_recanonicalized=allow_recanonicalized,
        )

    def test_real_postgres_reorg_invalidation_scans_scope_in_bounded_keyset_batches(self):
        import hashlib
        from uuid import uuid4
        from psycopg.types.json import Jsonb

        network, provider, scope = self.identity
        cursor_key = "reorg-keyset-" + uuid4().hex
        receipt_sha = hashlib.sha256(b"[]").hexdigest()
        with self.store.conn.transaction():
            self.store.conn.execute(
                """INSERT INTO layer1_onchain_ingestion_checkpoints
                   (cursor_key, network_id, provider, scope, cursor_json, revision)
                   VALUES (%s,%s,%s,%s,%s,0)""",
                (cursor_key, network, provider, scope, Jsonb({"seed": True})),
            )
            for index in range(237):
                material = {"canonical_blocks": [{
                    "network_id": network, "provider": provider, "scope": scope,
                    "block_number": 100, "block_hash": "a" * 64,
                }]}
                self.store.conn.execute(
                    """INSERT INTO layer1_onchain_ingestion_pages
                       (page_id, cursor_key, scope_identity, page_material_json,
                        receipt_sha256, receipts_json)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (f"{cursor_key}-{index:04d}", cursor_key, Jsonb([network, provider, scope]),
                     Jsonb(material), receipt_sha, Jsonb([])),
                )
            self.store.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("\x1f".join((network, provider, scope)),),
            )
            invalidated = self.store._invalidate_page_acceptances_for_reorg(
                network, provider, scope, 100, "b" * 64,
            )
        self.assertEqual(invalidated, 237)
        count = self.store.conn.execute(
            """SELECT count(*) FROM layer1_onchain_ingestion_page_acceptance_lifecycle l
               JOIN layer1_onchain_ingestion_pages p ON p.page_id=l.page_id
               WHERE p.cursor_key=%s""",
            (cursor_key,),
        ).fetchone()[0]
        self.assertEqual(count, 237)

    def test_real_postgres_event_keyset_pages_are_exclusive_and_stable(self):
        from dataclasses import asdict, replace
        from layer1.onchain_ingestion import OnChainIngestionStore

        base = self.event()
        events = [
            replace(base, event_id=f"event-{i}", transaction_hash=f"{i + 1:064x}",
                    block_number=100 + i, scope=f"scope-{i}")
            for i in range(3)
        ]
        for event in events:
            self.store.conn.execute(
                """INSERT INTO layer1_onchain_transfer_events
                   (network_id, provider, scope, event_id, transaction_hash, block_number,
                    block_hash, canonical_status, payload_json, inserted_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,now(),now())""",
                (event.network_id, event.provider, event.scope, event.event_id,
                 event.transaction_hash, event.block_number, event.block_hash,
                 event.canonical_status, OnChainIngestionStore._canonical(asdict(event))),
            )
        first = self.store.list_all_events_page(limit=2)
        second = self.store.list_all_events_page(
            limit=2, after=self.store.event_page_cursor(first[-1]),
        )
        self.assertEqual(first + second, events)
        self.assertEqual(self.store.list_all_events_page(limit=2, after=self.store.event_page_cursor(second[-1])), [])

    def test_postgres_commit_requires_an_active_scoped_worker_lease(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        store = PostgresOnChainIngestionStore(TEST_DSN)
        try:
            with self.assertRaisesRegex(ValueError, "require an active scoped worker lease"):
                store.commit_page(
                    "unfenced-postgres-test", {"next_block": 1}, (),
                    expected_cursor=None, scope_identity=self.identity,
                )
        finally:
            store.close()

    def test_migrations_are_repeatable_and_create_required_storage(self):
        from layer1.onchain_postgres import apply_postgres_migrations
        apply_postgres_migrations(TEST_DSN)
        names = {
            row[0] for row in self.store.conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema()"
            ).fetchall()
        }
        self.assertTrue({
            "layer1_onchain_asset_mappings", "layer1_onchain_observations",
            "layer1_onchain_transfer_events", "layer1_onchain_ingestion_checkpoints",
            "layer1_onchain_ingestion_blocks", "layer1_onchain_solana_slot_journal",
            "layer1_onchain_ingestion_pages", "layer1_onchain_ingestion_page_acceptances",
        }.issubset(names))
        event_keyset_index = self.store.conn.execute(
            """SELECT indexname FROM pg_indexes
               WHERE schemaname=current_schema()
                 AND indexname='idx_onchain_transfer_event_keyset'"""
        ).fetchone()
        self.assertEqual(event_keyset_index[0], "idx_onchain_transfer_event_keyset")
        reorg_keyset_index = self.store.conn.execute(
            """SELECT indexname FROM pg_indexes
               WHERE schemaname=current_schema()
                 AND indexname='idx_onchain_ingestion_pages_scope_page_id'"""
        ).fetchone()
        self.assertEqual(reorg_keyset_index[0], "idx_onchain_ingestion_pages_scope_page_id")
        mapping_observation_index = self.store.conn.execute(
            """SELECT indexname FROM pg_indexes
               WHERE schemaname=current_schema()
                 AND indexname='idx_layer1_onchain_mapping_observation_id'"""
        ).fetchone()
        self.assertEqual(mapping_observation_index[0], "idx_layer1_onchain_mapping_observation_id")
        lifecycle_fk = self.store.conn.execute(
            """SELECT confrelid::regclass::text FROM pg_constraint
               WHERE conrelid='layer1_onchain_ingestion_page_acceptance_lifecycle'::regclass
                 AND conname='layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey'"""
        ).fetchone()
        self.assertEqual(lifecycle_fk[0], "layer1_onchain_ingestion_pages")

    def test_migration_0006_preserves_existing_lifecycle_rows_when_retargeting_foreign_key(self):
        from pathlib import Path
        from uuid import uuid4
        from layer1.onchain_postgres import _split_sql_statements

        import psycopg
        conn = psycopg.connect(TEST_DSN, autocommit=True)
        cursor_key = "migration-0006-" + uuid4().hex
        page_id = uuid4().hex + uuid4().hex
        evidence = [{"kind": "CANONICAL_BLOCK", "height": 123}]

        class RollbackProbe(Exception):
            pass

        try:
            with conn.transaction():
                conn.execute(
                    "ALTER TABLE layer1_onchain_ingestion_page_acceptance_lifecycle "
                    "DROP CONSTRAINT layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey"
                )
                conn.execute(
                    "ALTER TABLE layer1_onchain_ingestion_page_acceptance_lifecycle "
                    "ADD CONSTRAINT layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey "
                    "FOREIGN KEY (page_id) REFERENCES layer1_onchain_ingestion_page_acceptances(page_id)"
                )
                conn.execute(
                    """INSERT INTO layer1_onchain_ingestion_checkpoints
                       (cursor_key, network_id, provider, scope, cursor_json)
                       VALUES (%s, %s, %s, %s, '{}'::jsonb)""",
                    (cursor_key, self.identity[0], self.identity[1], self.identity[2]),
                )
                conn.execute(
                    """INSERT INTO layer1_onchain_ingestion_pages
                       (page_id, cursor_key, scope_identity, page_material_json,
                        receipt_sha256, receipts_json)
                       VALUES (%s, %s, %s::jsonb, '{}'::jsonb, %s, '[]'::jsonb)""",
                    (page_id, cursor_key, __import__('json').dumps(list(self.identity)), "a" * 64),
                )
                conn.execute(
                    """INSERT INTO layer1_onchain_ingestion_page_acceptances
                       (page_id, cursor_key, key_id, payload_sha256, payload_json, signature)
                       VALUES (%s, %s, 'migration-test-v1', %s, '{}'::jsonb, %s)""",
                    (page_id, cursor_key, "b" * 64, "c" * 64),
                )
                conn.execute(
                    """INSERT INTO layer1_onchain_ingestion_page_acceptance_lifecycle
                       (page_id, status, reason_code, affected_evidence_json)
                       VALUES (%s, 'INVALIDATED', 'CANONICAL_EVIDENCE_REORGED', %s::jsonb)""",
                    (page_id, __import__('json').dumps(evidence)),
                )
                migration = Path(
                    "layer1/migrations/postgresql/0006_onchain_page_lifecycle_tracks_unsigned_pages.sql"
                ).read_text(encoding="utf-8")
                for statement in _split_sql_statements(migration):
                    conn.execute(statement)
                fk_target = conn.execute(
                    """SELECT confrelid::regclass::text FROM pg_constraint
                       WHERE conrelid='layer1_onchain_ingestion_page_acceptance_lifecycle'::regclass
                         AND conname='layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey'"""
                ).fetchone()[0]
                self.assertEqual(fk_target, "layer1_onchain_ingestion_pages")
                preserved = conn.execute(
                    """SELECT status, reason_code, affected_evidence_json
                       FROM layer1_onchain_ingestion_page_acceptance_lifecycle WHERE page_id=%s""",
                    (page_id,),
                ).fetchone()
                self.assertEqual(preserved[0], "INVALIDATED")
                self.assertEqual(preserved[1], "CANONICAL_EVIDENCE_REORGED")
                self.assertEqual(preserved[2], evidence)
                raise RollbackProbe()
        except RollbackProbe:
            pass
        finally:
            conn.close()

    def test_provider_receipts_are_atomic_and_readable_after_store_reopen(self):
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
            tls_peer_certificate_sha256="c" * 64,
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        self.store.commit_page(
            "alchemy:bnb:contract-1", {"next_block": 101}, [self.event()],
            expected_cursor=None, scope_identity=self.identity,
            provider_receipts=captured(),
        )
        self.store.close()
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        self.store = self._lease_aware_store(PostgresOnChainIngestionStore(TEST_DSN))
        self.assertEqual(self.store.list_page_receipts("alchemy:bnb:contract-1"), (receipt,))
        self.assertEqual(tuple(self.store.iter_page_receipts("alchemy:bnb:contract-1")), (receipt,))

    def test_reorg_invalidates_unsigned_block_only_page_before_recovery_can_sign_it(self):
        from layer1.onchain import OnChainIntelligenceEngine
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        key = "alchemy:bnb:unsigned-block-reorg"
        old_hash = "b" * 64
        block = {"network_id": self.identity[0], "provider": self.identity[1],
                 "scope": self.identity[2], "block_number": 100,
                 "block_hash": old_hash, "block_time": "2026-11-11T12:00:00+00:00"}
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id=self.identity[0],
            method="eth_getBlockByNumber", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        self.store.commit_page(
            key, {"next_block": 101}, (), expected_cursor=None,
            scope_identity=self.identity, canonical_blocks=(block,),
            provider_receipts=captured(),
        )
        page_id = self.store.list_ingestion_pages()[-1][1]
        engine = OnChainIntelligenceEngine(
            receipt_signing_key=b"test-only-onchain-ingestion-page-key-32-bytes",
            receipt_key_id="ingestion-test-v1",
        )

        self.store.reconcile_block(
            self.identity[0], 100, "c" * 64, provider=self.identity[1], scope=self.identity[2],
            expected_stored_hash=old_hash,
        )

        with self.assertRaisesRegex(ValueError, "invalidated"):
            engine.sign_ingestion_page(self.store, key, page_id)
        self.assertIsNone(self.store.get_page_acceptance(key, page_id))
        self.assertNotIn((key, page_id), self.store.list_pending_page_acceptances())
        invalidated = [item for item in self.store.list_invalidated_page_acceptances()
                       if item["page_id"] == page_id]
        self.assertEqual(len(invalidated), 1)
        self.assertIsNone(invalidated[0]["signature"])

    def test_ingestion_page_acceptance_is_signed_and_verified_after_store_reopen(self):
        from layer1.onchain import OnChainIntelligenceEngine
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        event = self.event()
        block = {
            "network_id": event.network_id, "provider": event.provider,
            "scope": event.scope, "block_number": event.block_number,
            "block_hash": event.block_hash, "block_time": event.block_time,
        }
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
            tls_peer_certificate_sha256="c" * 64,
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        cursor_key = "alchemy:bnb:contract-acceptance"
        self.store.commit_page(
            cursor_key, {"next_block": 101}, [event], expected_cursor=None,
            scope_identity=self.identity, canonical_blocks=(block,),
            provider_receipts=captured(),
        )
        page_id = self.store.conn.execute(
            "SELECT page_id FROM layer1_onchain_ingestion_pages WHERE cursor_key=%s",
            (cursor_key,),
        ).fetchone()[0]
        engine = OnChainIntelligenceEngine(
            receipt_signing_key=b"test-only-onchain-ingestion-page-key-32-bytes",
            receipt_key_id="postgres-ingestion-v1",
        )
        pending_result = engine.sign_pending_ingestion_pages(self.store)
        self.assertEqual(pending_result, {"signed": 1, "pending": 0, "rejected": 0})
        signed = engine.sign_ingestion_page(self.store, cursor_key, page_id)
        self.assertEqual(engine.sign_ingestion_page(self.store, cursor_key, page_id), signed)
        self.assertTrue(engine.verify_ingestion_page_acceptance(self.store, cursor_key, page_id))
        self.store.close()
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        self.store = self._lease_aware_store(PostgresOnChainIngestionStore(TEST_DSN))
        restarted_engine = OnChainIntelligenceEngine(
            receipt_signing_key=b"test-only-onchain-ingestion-page-key-32-bytes",
            receipt_key_id="postgres-ingestion-v1",
        )
        self.assertTrue(restarted_engine.verify_ingestion_page_acceptance(
            self.store, cursor_key, page_id,
        ))

    def test_postgres_pending_page_recovery_isolates_malformed_receipt_and_signs_later_valid_page(self):
        import hashlib
        from layer1.onchain import OnChainIntelligenceEngine
        from layer1.onchain_ingestion import OnChainIngestionStore
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _approved_endpoint_profile_sha256, _capture_provider_run_receipts,
            drain_provider_run_receipts,
        )

        malformed_event = self.event("malformed-receipt-page-event")
        block = {
            "network_id": malformed_event.network_id,
            "provider": malformed_event.provider,
            "scope": malformed_event.scope,
            "block_number": malformed_event.block_number,
            "block_hash": malformed_event.block_hash,
            "block_time": malformed_event.block_time,
        }
        cursor_key = "alchemy:bnb:pending-page-recovery"
        self.store.commit_page(
            cursor_key, {"next_block": 101}, [malformed_event],
            expected_cursor=None, scope_identity=self.identity, canonical_blocks=(block,),
        )
        malformed_page_id = self.store.conn.execute(
            "SELECT page_id FROM layer1_onchain_ingestion_pages WHERE cursor_key=%s",
            (cursor_key,),
        ).fetchone()[0]
        malformed_receipts = [{"sequence": 1, "provider": "alchemy"}]
        receipt_digest = hashlib.sha256(
            OnChainIngestionStore._canonical(malformed_receipts).encode("utf-8")
        ).hexdigest()
        self.store.conn.execute(
            "UPDATE layer1_onchain_ingestion_pages SET receipts_json=%s, receipt_sha256=%s WHERE page_id=%s",
            (self.store._jsonb(malformed_receipts), receipt_digest, malformed_page_id),
        )
        self.store.conn.commit()

        from dataclasses import replace
        valid_event = replace(
            self.event("valid-page-after-malformed-receipt"),
            block_number=101, block_hash="d" * 64,
            transaction_hash="e" * 64, event_index=3,
        )
        valid_block = {**block, "block_number": 101, "block_hash": valid_event.block_hash}
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-12-01T12:00:00+00:00",
            endpoint_profile_sha256=_approved_endpoint_profile_sha256(
                "alchemy", "bnb-smart-chain-mainnet",
            ),
            tls_peer_certificate_sha256="c" * 64,
        )

        @_capture_provider_run_receipts
        def captured_receipts():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()

        self.store.commit_page(
            cursor_key, {"next_block": 102}, [valid_event],
            expected_cursor=self.store.get_checkpoint(cursor_key),
            scope_identity=self.identity, canonical_blocks=(valid_block,),
            provider_receipts=captured_receipts(),
        )
        valid_page_id = self.store.conn.execute(
            """SELECT page_id FROM layer1_onchain_ingestion_pages
               WHERE cursor_key=%s AND page_id<>%s ORDER BY created_at DESC LIMIT 1""",
            (cursor_key, malformed_page_id),
        ).fetchone()[0]

        engine = OnChainIntelligenceEngine(
            receipt_signing_key=b"test-only-onchain-ingestion-page-key-32-bytes",
            receipt_key_id="postgres-pending-recovery-v1",
        )
        result = engine.sign_pending_ingestion_pages(self.store)
        self.assertEqual(result, {"signed": 1, "pending": 1, "rejected": 1})
        self.assertIsNone(self.store.get_page_acceptance(cursor_key, malformed_page_id))
        self.assertIsNotNone(self.store.get_page_acceptance(cursor_key, valid_page_id))
        self.assertTrue(engine.verify_ingestion_page_acceptance(
            self.store, cursor_key, valid_page_id,
        ))
        self.assertEqual(
            self.store.list_pending_page_acceptances(),
            ((cursor_key, malformed_page_id),),
        )

    def test_page_signing_rechecks_canonical_evidence_before_persisting_acceptance(self):
        from unittest.mock import patch
        import psycopg
        from layer1.onchain import OnChainIntelligenceEngine
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )

        event = self.event()
        block = {
            "network_id": event.network_id, "provider": event.provider,
            "scope": event.scope, "block_number": event.block_number,
            "block_hash": event.block_hash, "block_time": event.block_time,
        }
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
            tls_peer_certificate_sha256="c" * 64,
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()

        cursor_key = "alchemy:bnb:contract-acceptance-race"
        self.store.commit_page(
            cursor_key, {"next_block": 101}, [event], expected_cursor=None,
            scope_identity=self.identity, canonical_blocks=(block,),
            provider_receipts=captured(),
        )
        page_id = self.store.conn.execute(
            "SELECT page_id FROM layer1_onchain_ingestion_pages WHERE cursor_key=%s",
            (cursor_key,),
        ).fetchone()[0]
        engine = OnChainIntelligenceEngine(
            receipt_signing_key=b"test-only-onchain-ingestion-page-key-32-bytes",
            receipt_key_id="postgres-ingestion-race-v1",
        )
        original_save = self.store.save_page_acceptance

        def reorg_between_validation_and_save(*args, **kwargs):
            # Commit a concurrent canonical journal change after page material
            # was read, before the acceptance transaction acquires its locks.
            with psycopg.connect(TEST_DSN, autocommit=True) as other:
                other.execute(
                    """UPDATE layer1_onchain_ingestion_blocks SET block_hash=%s
                       WHERE network_id=%s AND provider=%s AND scope=%s AND block_number=%s""",
                    ("c" * 64, event.network_id, event.provider, event.scope, event.block_number),
                )
            return original_save(*args, **kwargs)

        with patch.object(self.store, "save_page_acceptance", side_effect=reorg_between_validation_and_save):
            with self.assertRaisesRegex(ValueError, "canonical block evidence"):
                engine.sign_ingestion_page(self.store, cursor_key, page_id)

        self.assertIsNone(self.store.get_page_acceptance(cursor_key, page_id))
        self.assertEqual(self.store.list_pending_page_acceptances(), ((cursor_key, page_id),))

    def test_verified_asset_mapping_and_observation_round_trip_idempotently(self):
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests
        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        store = PostgresOnChainStore(TEST_DSN, engine=fixture.engine, ingestion_store=self.store)
        try:
            from tests.onchain_test_support import seed_accepted_observation_page
            provenance = seed_accepted_observation_page(
                self.store, store, fixture.eligibility, fixture.mapping, fixture.observation,
            )
            self.assertEqual(
                store.save_verified(
                    fixture.eligibility, fixture.mapping, fixture.observation,
                    ingestion_store=self.store, provenance=provenance,
                ),
                "DUPLICATE",
            )
            self.assertEqual(store.list_verified_mappings("bitcoin-mainnet"), [fixture.mapping])
            self.assertEqual(store.get_verified_mapping(fixture.mapping.mapping_id), fixture.mapping)
            self.assertIsNone(store.get_verified_mapping("missing-mapping-id"))
            self.assertEqual(store.get_latest_accepted_observation(
                fixture.mapping.mapping_id), fixture.observation)
            self.assertEqual(store.get_observation(
                fixture.observation.observation_id)[0], fixture.observation)
        finally:
            store.close()

    def test_ingestion_checkpoint_and_event_survive_fresh_process_reopen(self):
        import subprocess
        import sys
        from pathlib import Path

        event_id = "fresh-process-event-" + os.urandom(8).hex()
        cursor_key = "fresh-process-cursor-" + os.urandom(8).hex()
        event = self.event(event_id=event_id)
        self.store.commit_page(
            cursor_key, {"next_block": 101, "test_marker": cursor_key}, [event],
            expected_cursor=None, scope_identity=self.identity,
        )
        self.store.close()

        child_code = "\n".join((
            "import os, sys",
            "from psycopg.conninfo import conninfo_to_dict",
            "from layer1.onchain_postgres import PostgresOnChainIngestionStore",
            "dsn = os.environ['TEST_POSTGRES_DSN']",
            "info = conninfo_to_dict(dsn)",
            "assert (info.get('dbname') or info.get('database')) == 'binance_onchain_test'",
            "assert info.get('host') == os.environ['TEST_POSTGRES_ALLOWED_HOST']",
            "assert info.get('host') in {'localhost', '127.0.0.1', '::1'} or info.get('sslmode') in {'require', 'verify-ca', 'verify-full'}",
            "store = PostgresOnChainIngestionStore(dsn)",
            "try:",
            "    cursor = store.get_checkpoint(sys.argv[1])",
            "    assert cursor == {'next_block': 101, 'test_marker': sys.argv[1]}, 'checkpoint did not survive reconnect'",
            "    event = store.get_event(sys.argv[2], 'bnb-smart-chain-mainnet', 'alchemy', 'contract:0x' + '1' * 40)",
            "    assert event is not None, 'transfer event did not survive reconnect'",
            "    assert event.amount_raw == '12345' and event.block_number == 100",
            "finally:",
            "    store.close()",
        ))
        try:
            result = subprocess.run(
                [sys.executable, "-c", child_code, cursor_key, event_id],
                cwd=str(Path(__file__).resolve().parents[1]),
                env=os.environ.copy(), capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            from layer1.onchain_postgres import PostgresOnChainIngestionStore
            self.store = self._lease_aware_store(PostgresOnChainIngestionStore(TEST_DSN))

    def test_verified_onchain_observation_survives_fresh_process_reopen(self):
        import subprocess
        import sys
        from pathlib import Path

        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests

        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        suffix = os.urandom(8).hex()
        fixture.mapping = type(fixture.mapping)(**{
            **fixture.mapping.__dict__, "mapping_id": "fresh-process-mapping-" + suffix,
        })
        fixture.observation = type(fixture.observation)(**{
            **fixture.observation.__dict__,
            "observation_id": "fresh-process-observation-" + suffix,
            "mapping_id": fixture.mapping.mapping_id,
        })
        from tests.onchain_test_support import seed_accepted_observation_page
        ingestion_store = self.store
        store = PostgresOnChainStore(TEST_DSN, engine=fixture.engine, ingestion_store=ingestion_store)
        provenance = seed_accepted_observation_page(
            ingestion_store, store, fixture.eligibility, fixture.mapping, fixture.observation,
        )
        observation_id = fixture.observation.observation_id
        mapping_id = fixture.mapping.mapping_id
        store.close()

        child_code = "\n".join((
            "import os, sys",
            "from psycopg.conninfo import conninfo_to_dict",
            "from layer1.onchain_postgres import PostgresOnChainStore, PostgresOnChainIngestionStore",
            "dsn = os.environ['TEST_POSTGRES_DSN']",
            "info = conninfo_to_dict(dsn)",
            "assert (info.get('dbname') or info.get('database')) == 'binance_onchain_test'",
            "assert info.get('host') == os.environ['TEST_POSTGRES_ALLOWED_HOST']",
            "assert info.get('host') in {'localhost', '127.0.0.1', '::1'} or info.get('sslmode') in {'require', 'verify-ca', 'verify-full'}",
            "from layer1.onchain import OnChainIntelligenceEngine",
            "receipt_key = b'test-only-onchain-receipt-key-32-bytes-minimum'",
            "engine = OnChainIntelligenceEngine(receipt_signing_key=receipt_key, receipt_key_id='test-key-v1')",
            "ingestion = PostgresOnChainIngestionStore(dsn)",
            "store = PostgresOnChainStore(dsn, engine=engine, ingestion_store=ingestion)",
            "try:",
            "    recovered = store.get_observation(sys.argv[1])",
            "    assert recovered is not None, 'verified on-chain observation missing after reconnect'",
            "    observation, validation = recovered",
            "    assert observation.observation_id == sys.argv[1]",
            "    assert observation.transaction_hash == 'b' * 64",
            "    assert validation.status == 'ACCEPTED'",
            "finally:",
            "    store.close()",
            "    ingestion.close()",
        ))
        result = subprocess.run(
            [sys.executable, "-c", child_code, observation_id],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=os.environ.copy(), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cleanup = PostgresOnChainStore(TEST_DSN)
        try:
            with cleanup.conn.transaction():
                cleanup.conn.execute(
                    "DELETE FROM layer1_onchain_observations WHERE observation_id=%s",
                    (observation_id,),
                )
                cleanup.conn.execute(
                    "DELETE FROM layer1_onchain_asset_mappings WHERE mapping_id=%s",
                    (mapping_id,),
                )
        finally:
            cleanup.close()

    def test_event_journal_and_checkpoint_commit_atomically(self):
        block = {
            "network_id": self.identity[0], "provider": self.identity[1],
            "scope": self.identity[2], "block_number": 100,
            "block_hash": "b" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        self.commit({"next_block": 101}, self.event(), blocks=(block,))
        self.assertEqual(self.store.get_checkpoint("alchemy:bnb:contract-1"), {"next_block": 101})
        self.assertEqual(self.store.get_block_hash(*self.identity, 100), "b" * 64)
        self.assertEqual(len(self.store.list_all_events()), 1)

    def test_invalid_block_timestamp_is_rejected_before_event_journal_or_checkpoint_write(self):
        block = {
            "network_id": self.identity[0], "provider": self.identity[1],
            "scope": self.identity[2], "block_number": 100,
            "block_hash": "b" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        bad_block = {**block, "block_time": "not-a-timestamp"}
        with self.assertRaisesRegex(ValueError, "canonical block time must be timezone-aware ISO-8601"):
            self.store.commit_page(
                "alchemy:bnb:contract-1", {"next_block": 101}, [self.event()],
                expected_cursor=None, scope_identity=self.identity,
                canonical_blocks=(bad_block,),
            )
        self.assertIsNone(self.store.get_event("event-1", self.identity[0], *self.identity[1:]))
        self.assertIsNone(self.store.get_checkpoint("alchemy:bnb:contract-1"))
        self.assertIsNone(self.store.get_block_hash(*self.identity, 100))

    def test_same_checkpoint_competing_workers_cannot_commit_overlapping_ranges(self):
        barrier = Barrier(2)
        shared_lease = self._lease_for_scope(self.identity)
        def worker(next_value):
            from layer1.onchain_postgres import PostgresOnChainIngestionStore
            store = PostgresOnChainIngestionStore(TEST_DSN)
            try:
                barrier.wait()
                return store.commit_page(
                    "alchemy:bnb:contract-1",
                    {"from_block": 100, "to_block": 109, "next_block": next_value}, (),
                    expected_cursor=None, scope_identity=self.identity,
                    worker_lease=shared_lease,
                )
            except Exception as exc:
                return exc
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, (110, 110)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertEqual(sum(type(result).__name__ == "StaleCheckpointError" for result in results), 1)

    def test_concurrent_duplicate_event_insert_is_safe_after_checkpoint_conflict_retry(self):
        barrier = Barrier(2)
        shared_lease = self._lease_for_scope(self.identity)
        def worker():
            from layer1.onchain_postgres import PostgresOnChainIngestionStore, StaleCheckpointError
            store = PostgresOnChainIngestionStore(TEST_DSN)
            try:
                barrier.wait()
                try:
                    return store.commit_page(
                        "alchemy:bnb:contract-1", {"next_block": 101}, [self.event()],
                        expected_cursor=None, scope_identity=self.identity,
                        worker_lease=shared_lease,
                    )
                except StaleCheckpointError:
                    latest = store.get_checkpoint("alchemy:bnb:contract-1")
                    return store.commit_page(
                        "alchemy:bnb:contract-1", {"next_block": 102}, [self.event()],
                        expected_cursor=latest, scope_identity=self.identity,
                        worker_lease=shared_lease,
                    )
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: worker(), range(2)))
        self.assertEqual(sum(result["inserted"] for result in results), 1)
        self.assertEqual(sum(result["duplicates"] for result in results), 1)
        self.assertEqual(len(self.store.list_all_events()), 1)

    def test_concurrent_duplicate_event_retry_is_idempotent(self):
        first = self.commit({"next_block": 101}, self.event(), expected=None)
        self.assertEqual(first["inserted"], 1)
        duplicate = self.commit({"next_block": 102}, self.event(), expected={"next_block": 101})
        self.assertEqual(duplicate["duplicates"], 1)
        self.assertEqual(len(self.store.list_all_events()), 1)

    def test_nested_finality_snapshot_round_trips_and_duplicate_replay_is_idempotent(self):
        from layer1.onchain_ingestion import OnChainFinalitySnapshot
        from dataclasses import replace

        event = replace(
            self.event(),
            finality_snapshot=OnChainFinalitySnapshot(
                version=1, network_id="bnb-smart-chain-mainnet", status="FINALIZED",
                reference="eth_getFinalizedHeader",
            ),
        )
        first = self.commit({"next_block": 101}, event, expected=None)
        self.assertEqual(first["inserted"], 1)
        duplicate = self.commit(
            {"next_block": 102}, event, expected={"next_block": 101},
        )
        self.assertEqual(duplicate["inserted"], 0)
        self.assertEqual(duplicate["duplicates"], 1)
        self.assertEqual(len(self.store.list_all_events()), 1)
        recovered = self.store.get_event(event.event_id, *self.identity)
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered.finality_snapshot, event.finality_snapshot)

    def test_page_acceptance_material_hydrates_nested_finality_snapshot(self):
        from dataclasses import replace
        from layer1.onchain_ingestion import OnChainFinalitySnapshot
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        event = replace(
            self.event(),
            finality_snapshot=OnChainFinalitySnapshot(
                version=1, network_id="bnb-smart-chain-mainnet", status="FINALIZED",
                reference="eth_getFinalizedHeader",
            ),
        )
        block = {
            "network_id": event.network_id, "provider": event.provider,
            "scope": event.scope, "block_number": event.block_number,
            "block_hash": event.block_hash, "block_time": event.block_time,
        }
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="bnb-smart-chain-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256="ae9831d8c7fdd434108aa17b839f42f5c0ae1ce57069587a04bc0983e422252a",
            tls_peer_certificate_sha256="c" * 64,
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        cursor_key = "alchemy:bnb:finality-material"
        committed = self.store.commit_page(
            cursor_key, {"next_block": 101}, [event], expected_cursor=None,
            scope_identity=self.identity, canonical_blocks=(block,),
            provider_receipts=captured(),
        )
        page_id = self.store.conn.execute(
            "SELECT page_id FROM layer1_onchain_ingestion_pages WHERE cursor_key=%s",
            (cursor_key,),
        ).fetchone()[0]
        material = self.store.get_page_acceptance_material(cursor_key, page_id)
        self.assertEqual(material["page_id"], page_id)
        recovered = self.store._event(material["page_material"]["events"][0])
        self.assertEqual(recovered.finality_snapshot, event.finality_snapshot)

    def test_canonical_block_hash_conflict_fails_closed(self):
        first = {
            "network_id": self.identity[0], "provider": self.identity[1],
            "scope": self.identity[2], "block_number": 100,
            "block_hash": "b" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        self.commit({"next_block": 101}, blocks=(first,), expected=None)
        conflict = {**first, "block_hash": "c" * 64}
        from layer1.onchain_postgres import CanonicalBlockConflict
        with self.assertRaisesRegex(CanonicalBlockConflict, "canonical block hash conflict"):
            self.commit({"next_block": 102}, blocks=(conflict,), expected={"next_block": 101})
        self.assertEqual(self.store.get_block_hash(*self.identity, 100), "b" * 64)

    def test_reconcile_block_requires_provider_and_scope_lock_identity(self):
        with self.assertRaisesRegex(ValueError, "requires provider, scope and expected_stored_hash"):
            self.store.reconcile_block(self.identity[0], 100, "c" * 64)

    def test_stale_reorg_observation_cannot_tombstone_after_newer_canonical_commit(self):
        event = self.event(block_hash="b" * 64)
        block = {"network_id": self.identity[0], "provider": self.identity[1],
                 "scope": self.identity[2], "block_number": 100,
                 "block_hash": "b" * 64, "block_time": event.block_time}
        self.commit({"next_block": 101}, event, expected=None, blocks=(block,))

        from layer1.onchain_postgres import StaleCheckpointError
        with self.assertRaisesRegex(StaleCheckpointError, "canonical block changed"):
            self.store.reconcile_block(
                self.identity[0], 100, "c" * 64,
                provider=self.identity[1], scope=self.identity[2],
                expected_stored_hash="a" * 64,
            )

        saved = self.store.get_event(event.event_id, event.network_id, event.provider, event.scope)
        self.assertEqual(saved.canonical_status, "CANONICAL")
        self.assertEqual(self.store.get_block_hash(*self.identity, 100), "b" * 64)

    def test_reorg_bulk_update_handles_237_events_without_fetching_event_payloads(self):
        from uuid import uuid4
        cursor_key = "bulk-reorg-237-" + uuid4().hex
        events = [self.event(event_id=f"bulk-event-{index:04d}") for index in range(237)]
        first = events[0]
        block = {"network_id": first.network_id, "provider": first.provider,
                 "scope": first.scope, "block_number": first.block_number,
                 "block_hash": first.block_hash, "block_time": first.block_time}
        self.store.commit_page(
            cursor_key, {"next_block": 101}, events, expected_cursor=None,
            scope_identity=self.identity, canonical_blocks=(block,),
        )
        changed = self.store.reconcile_block(
            first.network_id, first.block_number, "c" * 64,
            provider=first.provider, scope=first.scope, expected_stored_hash=first.block_hash,
        )
        self.assertEqual(changed, 237)
        rows = self.store.conn.execute(
            """SELECT count(*) FROM layer1_onchain_transfer_events
               WHERE network_id=%s AND provider=%s AND scope=%s AND block_number=%s
                 AND canonical_status='REORGED'""",
            self.identity + (first.block_number,),
        ).fetchone()[0]
        self.assertEqual(rows, 237)
        saved = self.store.get_event(events[-1].event_id, first.network_id, first.provider, first.scope)
        self.assertEqual(saved.canonical_status, "REORGED")

    def test_reorg_tombstone_and_recanonicalized_replay_are_atomic(self):
        first_block = {
            "network_id": self.identity[0], "provider": self.identity[1],
            "scope": self.identity[2], "block_number": 100,
            "block_hash": "b" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        self.commit({"next_block": 101}, self.event(), expected=None, blocks=(first_block,))
        self.store.reconcile_block(self.identity[0], 100, "c" * 64, provider=self.identity[1], scope=self.identity[2], expected_stored_hash="b" * 64)
        new_event = self.event(block_hash="c" * 64)
        new_block = {**first_block, "block_hash": "c" * 64}
        self.commit({"next_block": 101}, new_event, expected={"next_block": 101},
                    blocks=(new_block,), allow_recanonicalized=True)
        self.assertEqual(self.store.get_event("event-1", self.identity[0], *self.identity[1:]).canonical_status, "CANONICAL")
        self.assertEqual(self.store.get_block_hash(*self.identity, 100), "c" * 64)

    def test_solana_slot_journal_rejects_non_solana_checkpoint_identity(self):
        slot = {
            "network_id": "solana-mainnet", "provider": "alchemy",
            "scope": self.identity[2], "slot": 50, "produced": True,
            "block_hash": "d" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        with self.assertRaisesRegex(ValueError, "outside checkpoint scope"):
            self.store.commit_page(
                "alchemy:bnb:contract-1", {"next_block": 101}, (),
                expected_cursor=None, scope_identity=self.identity,
                canonical_slots=(slot,),
            )

    def test_bitcoin_worker_and_aggregator_run_against_real_postgres_adapters(self):
        from datetime import datetime, timezone
        from layer1.onchain_aggregation import OnChainTransferAggregator
        from layer1.onchain_bitcoin_worker import BitcoinAddressIngestionWorker
        from layer1.onchain import OnChainIntelligenceEngine
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_acceptance_receipts import OnChainAcceptanceReceiptTests
        from tests.test_onchain_bitcoin_worker import (
            ADDRESS, FakeBitcoinProvider, history, transaction,
        )

        fixture = OnChainAcceptanceReceiptTests()
        fixture.setUp()
        from dataclasses import replace
        fixture.observation = replace(fixture.observation, endpoint_id="alchemy:bitcoin-mainnet", scope="anchor-observation:" + fixture.mapping.mapping_id)
        mapping_store = PostgresOnChainStore(
            TEST_DSN, engine=fixture.engine, ingestion_store=self.store,
        )
        try:
            from tests.onchain_test_support import seed_accepted_observation_page
            seed_accepted_observation_page(
                self.store, mapping_store, fixture.eligibility, fixture.mapping, fixture.observation,
            )
            provider = FakeBitcoinProvider()
            _attach_test_provider_receipt_capture(provider, "alchemy", "bitcoin-mainnet")
            record = history()
            provider.pages = {1: ((record,), 1)}
            provider.details = {record.txid: transaction(record)}
            worker = BitcoinAddressIngestionWorker(
                provider, mapping_store, self.store,
                worker_lease_store=self.worker_lease_store,
                worker_id="postgres-bitcoin-integration", lease_seconds=120,
                monitored_addresses={fixture.mapping.mapping_id: (ADDRESS,)},
                start_blocks={fixture.mapping.mapping_id: 99},
                minimum_confirmations=6, max_blocks_per_run=5, page_size=1,
                reorg_lookback_blocks=2, retry_attempts=1, sleep=lambda _: None,
                clock=lambda: datetime.now(timezone.utc).replace(microsecond=0),
            )
            worker_result = worker.run_once()
            event = self.store.get_event(
                record.txid + ":0", "bitcoin-mainnet", "alchemy", "address:" + ADDRESS,
            )
            self.assertGreater(worker_result["page_acceptances_signed"], 0, worker_result)
            self.assertEqual(worker_result["page_acceptances_pending"], 0, worker_result)
            self.assertEqual(worker_result["page_acceptances_rejected"], 0, worker_result)
            self.assertEqual(worker_result["events_inserted"], 1)
            self.assertIsNotNone(event)
            self.assertEqual(event.canonical_status, "CANONICAL")
            self.assertEqual(
                self.store.get_checkpoint("alchemy:bitcoin-mainnet:address:" + ADDRESS)["next_block"],
                104,
            )

            aggregator = OnChainTransferAggregator(
                mapping_store, minimum_amount_by_mapping={fixture.mapping.mapping_id: "0.0001"},
            )
            aggregator.bind_ingestion_store(self.store)
            aggregate = aggregator.aggregate_store(
                self.store, {fixture.mapping.asset_id: fixture.eligibility},
                now=datetime.now(timezone.utc),
            )
            self.assertEqual(aggregate.deduplicated_events, 0)
            self.assertEqual(aggregate.rejected_events, 0)
            self.assertEqual(len(aggregate.network_summaries), 1)
            self.assertEqual(len(aggregate.qualifying_network_summaries), 1)
            self.assertTrue(aggregate.qualifying_network_summaries[0].threshold_met)

            trusted_key_ids = mapping_store.engine.trusted_receipt_key_ids
            try:
                mapping_store.engine.trusted_receipt_key_ids = frozenset()
                with self.assertRaisesRegex(ValueError, "page acceptance"):
                    aggregator.aggregate_store(
                        self.store, {fixture.mapping.asset_id: fixture.eligibility},
                        now=datetime.now(timezone.utc),
                    )
            finally:
                mapping_store.engine.trusted_receipt_key_ids = trusted_key_ids

            transfer_page = None
            for cursor_key, page_id in self.store.list_ingestion_pages():
                material = self.store.get_page_acceptance_material(cursor_key, page_id)
                page_material = material.get("page_material") if material else None
                page_events = page_material.get("events") if isinstance(page_material, dict) else None
                if isinstance(page_events, list) and any(
                    item.get("event_id") == event.event_id for item in page_events
                    if isinstance(item, dict)
                ):
                    transfer_page = page_id
                    break
            self.assertIsNotNone(transfer_page)
            self.store.conn.execute(
                "UPDATE layer1_onchain_ingestion_page_acceptances SET signature=%s WHERE page_id=%s",
                ("0" * 64, transfer_page),
            )
            self.store.conn.commit()
            with self.assertRaisesRegex(ValueError, "page acceptance"):
                aggregator.aggregate_store(
                    self.store, {fixture.mapping.asset_id: fixture.eligibility},
                    now=datetime.now(timezone.utc),
                )

            self.store.conn.execute(
                "DELETE FROM layer1_onchain_ingestion_page_acceptances WHERE page_id=%s",
                (transfer_page,),
            )
            self.store.conn.commit()
            with self.assertRaisesRegex(ValueError, "page acceptance"):
                aggregator.aggregate_store(
                    self.store, {fixture.mapping.asset_id: fixture.eligibility},
                    now=datetime.now(timezone.utc),
                )
        finally:
            mapping_store.close()
            self.store.conn.execute("""
                TRUNCATE TABLE
                    layer1_onchain_observations,
                    layer1_onchain_asset_mappings,
                    layer1_onchain_transfer_events,
                    layer1_onchain_ingestion_blocks,
                    layer1_onchain_solana_slot_journal,
                    layer1_onchain_ingestion_checkpoints
                RESTART IDENTITY CASCADE
            """)

    def test_evm_worker_and_aggregator_run_against_real_postgres_adapters(self):
        from datetime import datetime, timezone
        from layer1.foundation import EligibilityDecision
        from layer1.onchain import OnChainIntelligenceEngine, OnChainObservation
        from layer1.onchain_aggregation import OnChainTransferAggregator
        from layer1.onchain_evm_worker import EvmTransferIngestionWorker
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_evm_worker import (
            BLOCK_HASH, CONTRACT, TX_HASH, FakeProvider, mapping,
        )
        from layer1.onchain_providers import EvmTokenTransferLog

        now = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = now.isoformat()
        verified_mapping = mapping(source_type="OFFICIAL_REGISTRY")
        eligibility = EligibilityDecision(
            status="ELIGIBLE", asset_id="coingecko:example", symbol="EXAMPLE",
            eligible_pairs=("EXAMPLEUSDT",), verified_at=stamp,
            identity_proof_status="VERIFIED", identity_proof_source="coingecko_coin_tickers",
            identity_proof_verified_at=stamp, identity_proof_source_timestamp=stamp,
            identity_proof_data_hash="a" * 64,
        )
        observation = OnChainObservation(
            observation_id="bnb-map-proof-pg", mapping_id=verified_mapping.mapping_id,
            asset_id=verified_mapping.asset_id, network_id=verified_mapping.network_id,
            chain_id="56", provider="alchemy", endpoint_id="alchemy:bnb-smart-chain-mainnet",
            observation_type="TRANSFER", block_height=100, block_hash=BLOCK_HASH,
            transaction_hash=TX_HASH, block_time=stamp, observed_at=stamp,
            finality="FINALIZED", finality_reference="eth_getFinalizedHeader",
            scope="anchor-observation:" + verified_mapping.mapping_id,
        )
        engine = OnChainIntelligenceEngine(
            freshness_limits_seconds={"bnb-smart-chain-mainnet": 30 * 86400},
            receipt_signing_key=b"test-only-onchain-receipt-key-32-bytes-minimum",
            receipt_key_id="test-key-v1",
        )
        from dataclasses import replace
        verified_mapping = replace(verified_mapping, verified_at=stamp)
        mapping_store = PostgresOnChainStore(TEST_DSN, engine=engine, ingestion_store=self.store)
        try:
            from tests.onchain_test_support import seed_accepted_observation_page
            seed_accepted_observation_page(
                self.store, mapping_store, eligibility, verified_mapping, observation,
            )
            provider = FakeProvider()
            # Use canonical header timestamps relative to this test's clock.
            # The shared fake-provider fixture contains a fixed Nov 2026 epoch,
            # which falls outside this test's strict 30-day freshness policy.
            provider.headers = {
                height: {
                    "number": height,
                    "hash": BLOCK_HASH,
                    "parent_hash": BLOCK_HASH,
                    "timestamp": int(now.timestamp()) - 120 + (height - 100) * 12,
                    "transaction_hashes": (TX_HASH,) if height == 109 else (),
                }
                for height in range(100, 110)
            }
            _attach_test_provider_receipt_capture(provider, "alchemy", "bnb-smart-chain-mainnet")
            provider.logs = [EvmTokenTransferLog(
                network_id="bnb-smart-chain-mainnet", contract_address=CONTRACT,
                from_address="0x" + "2" * 40, to_address="0x" + "3" * 40,
                amount_raw="12345678901234567890", block_number=109,
                block_hash=BLOCK_HASH, transaction_hash=TX_HASH, log_index=4, removed=False,
            )]
            worker = EvmTransferIngestionWorker(
                provider, mapping_store, self.store,
                worker_lease_store=self.worker_lease_store,
                worker_id="postgres-evm-integration", lease_seconds=120,
                start_blocks={verified_mapping.mapping_id: 100},
                max_blocks_per_run=10, reorg_lookback_blocks=2,
                retry_attempts=1, sleep=lambda _: None, clock=lambda: now,
            )
            result = worker.run_once()
            event = self.store.get_event(
                TX_HASH + ":4", verified_mapping.network_id, "alchemy",
                "contract:" + CONTRACT.lower(),
            )
            self.assertGreater(result["page_acceptances_signed"], 0, result)
            self.assertEqual(result["page_acceptances_pending"], 0, result)
            self.assertEqual(result["page_acceptances_rejected"], 0, result)
            self.assertEqual(result["events_inserted"], 1)
            self.assertIsNotNone(event)
            self.assertEqual(event.canonical_status, "CANONICAL")
            self.assertEqual(
                self.store.get_checkpoint("alchemy:bnb-smart-chain-mainnet:contract:" + CONTRACT.lower())["next_block"],
                110,
            )
            aggregator = OnChainTransferAggregator(
                mapping_store, minimum_amount_by_mapping={verified_mapping.mapping_id: "0.1"},
            )
            aggregator.bind_ingestion_store(self.store)
            aggregate = aggregator.aggregate_store(self.store, {verified_mapping.asset_id: eligibility}, now=now)
            self.assertEqual(aggregate.rejected_events, 0)
            self.assertEqual(len(aggregate.qualifying_network_summaries), 1)
            self.assertTrue(aggregate.qualifying_network_summaries[0].threshold_met)
        finally:
            mapping_store.close()
            self.store.conn.execute("""
                TRUNCATE TABLE
                    layer1_onchain_observations,
                    layer1_onchain_asset_mappings,
                    layer1_onchain_transfer_events,
                    layer1_onchain_ingestion_blocks,
                    layer1_onchain_solana_slot_journal,
                    layer1_onchain_ingestion_checkpoints
                RESTART IDENTITY CASCADE
            """)

    def test_solana_worker_and_aggregator_run_against_real_postgres_adapters(self):
        from datetime import datetime, timedelta, timezone
        from layer1.foundation import EligibilityDecision
        from layer1.onchain import OnChainAssetMapping, OnChainIntelligenceEngine, OnChainObservation
        from layer1.onchain_aggregation import OnChainTransferAggregator
        from layer1.onchain_postgres import PostgresOnChainStore
        from layer1.onchain_solana_worker import SolanaAddressIngestionWorker
        from tests.test_onchain_solana_worker import FakeSolanaProvider, history
        from tests.test_solana_normalization import MINT, WALLET, BLOCKHASH, SIGNATURE

        now = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = now.isoformat()
        mapping = OnChainAssetMapping(
            "pg-solana-usdc-v1", "coingecko:usd-coin", "USDC", "solana-mainnet",
            "SOLANA", "mainnet-beta", "TOKEN", MINT, "SPL_TOKEN", 6,
            "VERIFIED", "OFFICIAL_REGISTRY", "https://solana.com",
            (now - timedelta(hours=2)).isoformat(),
        )
        eligibility = EligibilityDecision(
            status="ELIGIBLE", asset_id="coingecko:usd-coin", symbol="USDC",
            eligible_pairs=("USDCUSDT",), verified_at=stamp,
            identity_proof_status="VERIFIED", identity_proof_source="coingecko_coin_tickers",
            identity_proof_verified_at=stamp, identity_proof_source_timestamp=stamp,
            identity_proof_data_hash="a" * 64,
        )
        observation = OnChainObservation(
            "pg-solana-map-proof", mapping.mapping_id, mapping.asset_id, mapping.network_id,
            "mainnet-beta", "alchemy", "alchemy:solana-mainnet", "TRANSFER", 290,
            BLOCKHASH, SIGNATURE, stamp, stamp, "FINALIZED", "commitment=finalized",
            scope="anchor-observation:" + mapping.mapping_id,
        )
        engine = OnChainIntelligenceEngine(
            freshness_limits_seconds={"solana-mainnet": 30 * 86400},
            receipt_signing_key=b"test-only-onchain-receipt-key-32-bytes-minimum",
            receipt_key_id="test-key-v1",
        )
        mapping_store = PostgresOnChainStore(TEST_DSN, engine=engine, ingestion_store=self.store)
        try:
            from tests.onchain_test_support import seed_accepted_observation_page
            seed_accepted_observation_page(
                self.store, mapping_store, eligibility, mapping, observation,
            )
            provider = FakeSolanaProvider()
            _attach_test_provider_receipt_capture(provider, "alchemy", "solana-mainnet")
            provider.pages = {None: ((history(),), None)}
            worker = SolanaAddressIngestionWorker(
                provider, mapping_store, self.store,
                worker_lease_store=self.worker_lease_store,
                worker_id="postgres-solana-integration", lease_seconds=120,
                monitored_addresses={mapping.mapping_id: (WALLET,)},
                start_slots={mapping.mapping_id: 300}, max_slots_per_run=5,
                page_size=100, reorg_lookback_slots=5, retry_attempts=1,
                sleep=lambda _: None, clock=lambda: now,
            )
            result = worker.run_once()
            scope = f"address:{WALLET}:mapping:{mapping.mapping_id}"
            event = self.store.get_event(
                SIGNATURE + ":outer:0", "solana-mainnet", "alchemy", scope,
            )
            self.assertGreater(result["page_acceptances_signed"], 0, result)
            self.assertEqual(result["page_acceptances_pending"], 0, result)
            self.assertEqual(result["page_acceptances_rejected"], 0, result)
            self.assertEqual(result["events_inserted"], 1)
            self.assertIsNotNone(event)
            self.assertEqual(event.canonical_status, "CANONICAL")
            journal = self.store.get_solana_slot_journal(
                "solana-mainnet", "alchemy", scope, 300, 304,
            )
            self.assertEqual(set(journal), set(range(300, 305)))
            self.assertTrue(all(item["produced"] for item in journal.values()))
            aggregator = OnChainTransferAggregator(
                mapping_store, minimum_amount_by_mapping={mapping.mapping_id: "1"},
            )
            aggregator.bind_ingestion_store(self.store)
            aggregate = aggregator.aggregate_store(self.store, {mapping.asset_id: eligibility}, now=now)
            self.assertEqual(aggregate.rejected_events, 0)
            self.assertEqual(len(aggregate.qualifying_network_summaries), 1)
            self.assertTrue(aggregate.qualifying_network_summaries[0].threshold_met)
        finally:
            mapping_store.close()
            self.store.conn.execute("""
                TRUNCATE TABLE
                    layer1_onchain_observations,
                    layer1_onchain_asset_mappings,
                    layer1_onchain_transfer_events,
                    layer1_onchain_ingestion_blocks,
                    layer1_onchain_solana_slot_journal,
                    layer1_onchain_ingestion_checkpoints
                RESTART IDENTITY CASCADE
            """)

    def test_xrpl_worker_and_aggregator_run_against_real_postgres_adapters(self):
        from datetime import datetime, timedelta, timezone
        from layer1.foundation import EligibilityDecision
        from layer1.onchain import OnChainAssetMapping, OnChainIntelligenceEngine, OnChainObservation
        from layer1.onchain_aggregation import OnChainTransferAggregator
        from layer1.onchain_postgres import PostgresOnChainStore
        from layer1.onchain_xrpl_worker import XrplIssuedCurrencyIngestionWorker
        from tests.test_onchain_xrpl_worker import (
            ACCOUNT, ISSUER, TX_HASH, BLOCK_HASH, FakeXrplProvider, record,
        )

        now = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = now.isoformat()
        mapping = OnChainAssetMapping(
            "pg-xrpl-usdc-v1", "coingecko:usd-coin", "USDC", "xrpl-mainnet",
            "XRPL", "xrpl-mainnet", "TOKEN", None, "XRPL_ISSUED_CURRENCY", 6,
            "VERIFIED", "OFFICIAL_REGISTRY", "https://xrpl.org",
            (now - timedelta(hours=2)).isoformat(), issuer_address=ISSUER, issued_currency="USD",
        )
        eligibility = EligibilityDecision(
            status="ELIGIBLE", asset_id="coingecko:usd-coin", symbol="USDC",
            eligible_pairs=("USDCUSDT",), verified_at=stamp,
            identity_proof_status="VERIFIED", identity_proof_source="coingecko_coin_tickers",
            identity_proof_verified_at=stamp, identity_proof_source_timestamp=stamp,
            identity_proof_data_hash="a" * 64,
        )
        observation = OnChainObservation(
            "pg-xrpl-map-proof", mapping.mapping_id, mapping.asset_id, mapping.network_id,
            "xrpl-mainnet", "chainstack", "chainstack:xrpl-mainnet", "TRANSFER", 499,
            BLOCK_HASH, TX_HASH, stamp, stamp, "FINALIZED", "validated_ledger=true",
            scope="anchor-observation:" + mapping.mapping_id,
        )
        engine = OnChainIntelligenceEngine(
            freshness_limits_seconds={"xrpl-mainnet": 30 * 86400},
            receipt_signing_key=b"test-only-onchain-receipt-key-32-bytes-minimum",
            receipt_key_id="test-key-v1",
        )
        mapping_store = PostgresOnChainStore(TEST_DSN, engine=engine, ingestion_store=self.store)
        try:
            from tests.onchain_test_support import seed_accepted_observation_page
            seed_accepted_observation_page(
                self.store, mapping_store, eligibility, mapping, observation,
            )
            provider = FakeXrplProvider()
            _attach_test_provider_receipt_capture(provider, "chainstack", "xrpl-mainnet")
            provider.pages = {None: ((record(),), None)}
            worker = XrplIssuedCurrencyIngestionWorker(
                provider, mapping_store, self.store,
                worker_lease_store=self.worker_lease_store,
                worker_id="postgres-xrpl-integration", lease_seconds=120,
                monitored_accounts={mapping.mapping_id: (ACCOUNT,)},
                start_ledgers={mapping.mapping_id: 500}, max_ledgers_per_run=3,
                page_size=10, max_pages_per_run=1, reorg_lookback_ledgers=3,
                retry_attempts=1, sleep=lambda _: None, clock=lambda: now,
            )
            result = worker.run_once()
            scope = f"account:{ACCOUNT}:mapping:{mapping.mapping_id}"
            event = self.store.get_event(TX_HASH.lower(), "xrpl-mainnet", "chainstack", scope)
            self.assertGreater(result["page_acceptances_signed"], 0, result)
            self.assertEqual(result["page_acceptances_pending"], 0, result)
            self.assertEqual(result["page_acceptances_rejected"], 0, result)
            self.assertEqual(result["events_inserted"], 1)
            self.assertIsNotNone(event)
            self.assertEqual(event.canonical_status, "CANONICAL")
            aggregator = OnChainTransferAggregator(
                mapping_store, minimum_amount_by_mapping={mapping.mapping_id: "1"},
            )
            aggregator.bind_ingestion_store(self.store)
            aggregate = aggregator.aggregate_store(self.store, {mapping.asset_id: eligibility}, now=now)
            self.assertEqual(aggregate.rejected_events, 0)
            self.assertEqual(len(aggregate.qualifying_network_summaries), 1)
            self.assertTrue(aggregate.qualifying_network_summaries[0].threshold_met)
        finally:
            mapping_store.close()
            self.store.conn.execute("""
                TRUNCATE TABLE
                    layer1_onchain_observations,
                    layer1_onchain_asset_mappings,
                    layer1_onchain_transfer_events,
                    layer1_onchain_ingestion_blocks,
                    layer1_onchain_solana_slot_journal,
                    layer1_onchain_ingestion_checkpoints
                RESTART IDENTITY CASCADE
            """)

    def test_solana_slot_journal_persists_produced_state_consistently(self):
        slot = {
            "network_id": "solana-mainnet", "provider": "alchemy",
            "scope": "wallet:test", "slot": 50, "produced": True,
            "block_hash": "d" * 64, "block_time": "2026-11-11T12:00:00+00:00",
        }
        self.store.commit_page(
            "solana:wallet:test", {"next_slot": 51}, (),
            expected_cursor=None, scope_identity=("solana-mainnet", "alchemy", "wallet:test"),
            canonical_slots=(slot,),
        )
        saved = self.store.get_solana_slot_journal("solana-mainnet", "alchemy", "wallet:test", 50, 50)
        self.assertEqual(saved[50]["block_hash"], "d" * 64)


if __name__ == "__main__":
    unittest.main()


class PostgresInvalidationQueueContractTests(unittest.TestCase):
    def test_postgres_invalidated_page_queue_returns_immutable_signature_and_reason(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        affected = [{"network_id": "bnb-smart-chain-mainnet", "block_number": 100,
                     "canonical_block_hash": "b" * 64, "current_canonical_hash": "c" * 64}]
        class Result:
            def fetchall(self):
                return [("cursor", "a" * 64, "CANONICAL_EVIDENCE_REORGED", affected,
                         "2026-11-27T00:00:00+00:00", "key-v1", "d" * 64, "e" * 64,
                         {"page_id": "a" * 64, "domain": "BINANCE_SQUARE_W2E_ONCHAIN_INGESTION_PAGE_V1"},
                         "2026-11-26T23:59:00+00:00")]
        class Connection:
            def execute(self, query, params=None):
                self.query, self.params = query, params
                return Result()
        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        item, = store.list_invalidated_page_acceptances()
        self.assertEqual(item["status"], "INVALIDATED")
        self.assertEqual(item["reason_code"], "CANONICAL_EVIDENCE_REORGED")
        self.assertEqual(item["signature"], "e" * 64)
        self.assertEqual(item["payload_json"]["page_id"], "a" * 64)
        self.assertEqual(item["accepted_at"], "2026-11-26T23:59:00+00:00")
        self.assertEqual(item["affected_evidence"], affected)


class PostgresRecanonicalizationInvalidationContractTests(unittest.TestCase):
    def test_postgres_recanonicalization_helper_persists_old_and_new_block_hashes(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        identity = ["bnb-smart-chain-mainnet", "alchemy", "contract:0x" + "1" * 40]
        material = {"scope_identity": identity, "events": [], "canonical_blocks": [{
            "network_id": identity[0], "provider": identity[1], "scope": identity[2],
            "block_number": 100, "block_hash": "b" * 64,
            "block_time": "2026-11-11T12:00:00+00:00",
        }], "canonical_slots": []}
        class Result:
            def __init__(self, rows=()): self.rows = rows
            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0] if self.rows else None
        class Connection:
            def __init__(self): self.insert = None; self.material_reads = 0
            def execute(self, query, params=()):
                if "SELECT p.page_id, octet_length(p.page_material_json::text)" in query:
                    self.selection = (query, params)
                    return Result([("page-id", 256)])
                if "SELECT page_material_json FROM layer1_onchain_ingestion_pages" in query:
                    self.material_reads += 1
                    return Result([(material,)])
                if "INSERT INTO layer1_onchain_ingestion_page_acceptance_lifecycle" in query:
                    self.insert = (query, params)
                    return Result()
                raise AssertionError("unexpected SQL in invalidation contract")
        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        store._jsonb = lambda value: value
        changed = store._invalidate_page_acceptances_for_reorg(
            identity[0], identity[1], identity[2], 100, "c" * 64,
        )
        self.assertEqual(changed, 1)
        self.assertEqual(store.conn.material_reads, 1)
        self.assertNotIn("SELECT p.page_id, p.page_material_json", store.conn.selection[0])
        query, params = store.conn.insert
        self.assertIn("CANONICAL_EVIDENCE_REORGED", query)
        self.assertEqual(params[0], "page-id")
        self.assertEqual(params[1][0]["canonical_block_hash"], "b" * 64)
        self.assertEqual(params[1][0]["current_canonical_hash"], "c" * 64)


class PostgresLegacyReceiptFingerprintAcceptanceTests(unittest.TestCase):
    def test_postgres_page_material_rejects_legacy_receipt_without_endpoint_profile_fingerprint(self):
        import hashlib
        from layer1.onchain_ingestion import OnChainIngestionStore
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import ProviderResponseReceipt
        identity = ["ethereum-mainnet", "alchemy", "contract:0x" + "1" * 40]
        material = {
            "cursor_key": "alchemy:ethereum:legacy-profile",
            "scope_identity": identity, "events": [], "canonical_blocks": [{
                "network_id": identity[0], "provider": identity[1], "scope": identity[2],
                "block_number": 10, "block_hash": "b" * 64,
                "block_time": "2026-11-11T12:00:00+00:00",
            }], "canonical_slots": [],
        }
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id=identity[0],
            method="eth_chainId", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=32, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
        )
        receipts = [receipt.__dict__]
        receipts_json = OnChainIngestionStore._canonical(receipts)
        receipt_digest = hashlib.sha256(receipts_json.encode("utf-8")).hexdigest()
        page_id = hashlib.sha256(OnChainIngestionStore._canonical(material).encode("utf-8")).hexdigest()
        class Result:
            def fetchone(self): return (material["cursor_key"], material, receipt_digest, receipts)
        class Connection:
            def execute(self, query, params):
                if "layer1_onchain_ingestion_page_acceptance_lifecycle" in query:
                    class Empty:
                        def fetchone(self): return None
                    return Empty()
                return Result()
        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "endpoint profile fingerprint"):
            store.get_page_acceptance_material(material["cursor_key"], page_id)

    def test_postgres_page_material_rejects_unapproved_persisted_rpc_method(self):
        import hashlib
        from layer1.onchain_ingestion import OnChainIngestionStore
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_providers import ProviderResponseReceipt, _approved_endpoint_profile_sha256
        identity = ["ethereum-mainnet", "alchemy", "contract:0x" + "1" * 40]
        material = {
            "cursor_key": "alchemy:ethereum:unapproved-method",
            "scope_identity": identity, "events": [], "canonical_blocks": [{
                "network_id": identity[0], "provider": identity[1], "scope": identity[2],
                "block_number": 10, "block_hash": "b" * 64,
                "block_time": "2026-11-11T12:00:00+00:00",
            }], "canonical_slots": [],
        }
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id=identity[0],
            method="eth_sendRawTransaction", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=32, http_status=200,
            received_at="2026-11-26T12:00:00+00:00",
            endpoint_profile_sha256=_approved_endpoint_profile_sha256("alchemy", identity[0]),
        )
        receipts = [receipt.__dict__]
        receipt_digest = hashlib.sha256(OnChainIngestionStore._canonical(receipts).encode("utf-8")).hexdigest()
        page_id = hashlib.sha256(OnChainIngestionStore._canonical(material).encode("utf-8")).hexdigest()
        class Result:
            def fetchone(self): return (material["cursor_key"], material, receipt_digest, receipts)
        class Connection:
            def execute(self, query, params):
                if "layer1_onchain_ingestion_page_acceptance_lifecycle" in query:
                    class Empty:
                        def fetchone(self): return None
                    return Empty()
                return Result()
        store = object.__new__(PostgresOnChainIngestionStore)
        store.conn = Connection()
        with self.assertRaisesRegex(ValueError, "unapproved provider method"):
            store.get_page_acceptance_material(material["cursor_key"], page_id)


class PostgresLatestObservationOrderingIntegrityTests(unittest.TestCase):
    def test_latest_accepted_observation_orders_by_signed_payload_timestamp(self):
        from dataclasses import asdict, replace
        from datetime import datetime, timedelta
        from layer1.onchain import OnChainValidationResult
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests

        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        mapping = fixture.mapping
        older_time = datetime.fromisoformat(fixture.observation.observed_at) - timedelta(minutes=2)
        newer_time = older_time + timedelta(minutes=1)
        older = replace(fixture.observation, observed_at=older_time.isoformat())
        newer = replace(
            older, observation_id=older.observation_id + "-newer",
            observed_at=newer_time.isoformat(),
        )
        # Simulate a corrupted denormalized SQL column: the older signed JSON
        # payload is made to sort ahead of the newer signed JSON payload.
        denormalized_sort_keys = {
            older.observation_id: "2027-12-31T00:00:00+00:00",
            newer.observation_id: "2020-01-01T00:00:00+00:00",
        }
        validation = OnChainValidationResult(
            status="ACCEPTED", reason_code="ACCEPTED", reason="fixture",
            observation_id=older.observation_id, asset_id=older.asset_id,
            mapping_id=older.mapping_id, network_id=older.network_id,
            provider=older.provider, provenance_cursor_key="cursor",
            provenance_page_id="a" * 64, provenance_observation_id=older.observation_id,
        )
        newer_validation = replace(
            validation, observation_id=newer.observation_id,
            provenance_observation_id=newer.observation_id,
        )
        malformed = replace(
            older, observation_id=older.observation_id + "-malformed",
            observed_at="not-an-iso-timestamp",
        )
        malformed_validation = replace(
            validation, observation_id=malformed.observation_id,
            provenance_observation_id=malformed.observation_id,
        )
        observation_rows = [
            (row[0]["observation_id"], row[0], row[1]) for row in (
                (asdict(older), asdict(validation)),
                (asdict(newer), asdict(newer_validation)),
                (asdict(malformed), asdict(malformed_validation)),
            )
        ]
        denormalized_sort_keys[malformed.observation_id] = "2030-01-01T00:00:00+00:00"

        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0] if self.rows else None

        class Connection:
            def execute(self, query, params=()):
                if "FROM layer1_onchain_observations" in query:
                    self.asserted_query = query
                    rows = sorted(observation_rows, key=lambda row: row[0])
                    if "observation_id > %s" in query:
                        rows = [row for row in rows if row[0] > params[1]]
                    return Result(rows[:100])
                if "FROM layer1_onchain_asset_mappings" in query:
                    return Result([(asdict(mapping),)])
                raise AssertionError("unexpected SQL in latest-observation ordering test")

        class Engine:
            def verify_persisted_acceptance_receipt(self, observation, validation): return True
            def verify_observation_provenance(self, ingestion_store, provenance, mapping, observation): return True

        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        store.engine = Engine()
        store.ingestion_store = object()

        result = store.get_latest_accepted_observation(mapping.mapping_id)
        self.assertEqual(result.observation_id, newer.observation_id)
        self.assertIn("ORDER BY observation_id LIMIT", store.conn.asserted_query)


class PostgresMappingProjectionIntegrityTests(unittest.TestCase):
    def test_postgres_get_verified_mapping_uses_primary_key_and_revalidates_projection(self):
        from dataclasses import asdict
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests
        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        class Result:
            def fetchone(self):
                return (fixture.mapping.mapping_id, fixture.mapping.asset_id,
                        fixture.mapping.network_id, asdict(fixture.mapping))
        class Connection:
            def __init__(self): self.query = None
            def execute(self, query, params=()):
                self.query = (query, params)
                return Result()
        class Engine:
            @staticmethod
            def _validate_mapping(value): return None
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        store.engine = Engine()
        self.assertEqual(store.get_verified_mapping(fixture.mapping.mapping_id), fixture.mapping)
        self.assertIn("WHERE mapping_id=%s", store.conn.query[0])
        self.assertEqual(store.conn.query[1], (fixture.mapping.mapping_id,))

    def test_postgres_verified_mapping_iterator_uses_bounded_keyset_batches(self):
        from dataclasses import asdict, replace
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests
        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        mappings = [replace(fixture.mapping, mapping_id=f"mapping-{index:04d}") for index in range(237)]
        class Result:
            def __init__(self, rows): self.rows = rows
            def fetchall(self): return self.rows
        class Connection:
            def __init__(self): self.queries = []
            def execute(self, query, params=()):
                self.queries.append((query, params))
                after = params[-2] if "mapping_id > %s" in query else None
                limit = params[-1]
                rows = [m for m in mappings if after is None or m.mapping_id > after][:limit]
                return Result([(m.mapping_id, m.asset_id, m.network_id, asdict(m)) for m in rows])
        class Engine:
            @staticmethod
            def _validate_mapping(value): return None
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        store.engine = Engine()
        result = list(store.iter_verified_mappings("bitcoin-mainnet", page_size=100))
        self.assertEqual(len(result), 237)
        self.assertEqual([m.mapping_id for m in result], sorted(m.mapping_id for m in result))
        self.assertEqual(len(store.conn.queries), 3)
        self.assertTrue(all("ORDER BY mapping_id LIMIT %s" in query for query, _ in store.conn.queries))
        self.assertTrue(any("mapping_id > %s" in query for query, _ in store.conn.queries))

    def test_postgres_verified_mapping_list_rejects_denormalized_identity_mismatch(self):
        from dataclasses import asdict
        from layer1.onchain_postgres import PostgresOnChainStore
        from tests.test_onchain_intelligence import OnChainIntelligenceTests

        fixture = OnChainIntelligenceTests()
        fixture.setUp()
        mapping = fixture.mapping
        class Result:
            def fetchall(self):
                return [(mapping.mapping_id, mapping.asset_id, "ethereum-mainnet", asdict(mapping))]
        class Connection:
            def execute(self, query, params=()): return Result()
        class Engine:
            @staticmethod
            def _validate_mapping(value): return None
        store = object.__new__(PostgresOnChainStore)
        store.conn = Connection()
        store.engine = Engine()
        self.assertEqual(store.list_verified_mappings("ethereum-mainnet"), [])


class PostgresMigrationRunnerRoleTests(unittest.TestCase):
    def test_migration_runner_sets_local_migration_role_before_creating_schema_objects(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from layer1.onchain_postgres import apply_postgres_migrations

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "0001_example.sql").write_text(
                "CREATE TABLE migration_role_probe (id INTEGER);\n", encoding="utf-8",
            )
            psycopg = MagicMock()
            connection = MagicMock()
            connection.__enter__.return_value = connection
            connection.transaction.return_value.__enter__.return_value = None
            psycopg.connect.return_value = connection
            connection.execute.return_value.fetchone.return_value = None
            with patch("layer1.onchain_postgres._driver", return_value=(psycopg, None)):
                applied = apply_postgres_migrations(
                    "postgresql://migrator:secret@example.invalid/db",
                    migrations_dir=tmp,
                    migration_role="binance_publisher_migrator",
                )

        sql_calls = [call.args[0] for call in connection.execute.call_args_list]
        role_index = sql_calls.index('SET LOCAL ROLE "binance_publisher_migrator"')
        ledger_create_index = next(
            i for i, sql in enumerate(sql_calls)
            if "CREATE TABLE IF NOT EXISTS layer1_schema_migrations" in sql
        )
        migration_ddl_index = next(i for i, sql in enumerate(sql_calls) if "CREATE TABLE migration_role_probe" in sql)
        self.assertEqual(applied, ("0001_example.sql",))
        self.assertLess(role_index, ledger_create_index)
        self.assertLess(ledger_create_index, migration_ddl_index)

    def test_migration_runner_rejects_unsafe_migration_role_identifier_before_connecting(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from layer1.onchain_postgres import apply_postgres_migrations

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "0001_example.sql").write_text("SELECT 1;", encoding="utf-8")
            psycopg = MagicMock()
            with patch("layer1.onchain_postgres._driver", return_value=(psycopg, None)):
                with self.assertRaisesRegex(
                    ValueError, "migration_role must be a PostgreSQL role identifier",
                ):
                    apply_postgres_migrations(
                        "postgresql://migrator:secret@example.invalid/db",
                        migrations_dir=tmp,
                        migration_role='migrator; DROP TABLE posts',
                    )
            psycopg.connect.assert_not_called()
