import os
import tempfile
import unittest

from layer1.onchain import OnChainIntelligenceEngine, OnChainStore
from layer1.onchain_ingestion import OnChainIngestionStore
from layer1.onchain_worker_leases import SQLiteOnChainWorkerLeaseStore
from layer1.onchain_evm_store import OnChainIngestionStoreAdapter, OnChainMappingStoreAdapter


class ChainStoreAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "onchain.sqlite3")
        self.mapping_store = OnChainStore(self.db, OnChainIntelligenceEngine())
        self.ingestion_store = OnChainIngestionStore(self.db)
        self.lease_store = SQLiteOnChainWorkerLeaseStore(self.db)

    def tearDown(self):
        self.lease_store.close()
        self.ingestion_store.close()
        self.mapping_store.close()
        self.tmp.cleanup()

    def test_generic_mapping_adapter_delegates_verified_mapping_reads(self):
        adapter = OnChainMappingStoreAdapter(self.mapping_store)
        self.assertEqual(adapter.list_verified_mappings("bitcoin-mainnet"), [])

    def test_generic_ingestion_adapter_fences_page_commits_and_releases_scope(self):
        adapter = OnChainIngestionStoreAdapter(
            self.ingestion_store, lease_store=self.lease_store,
            worker_id="bitcoin-worker", lease_seconds=30,
        )
        scope = ("bitcoin-mainnet", "alchemy", "address:bc1q-test")
        lease = adapter.ensure_scope_lease(scope)
        self.assertEqual(lease.scope_identity, scope)
        result = adapter.commit_page(
            "cursor:btc", {"next_block": 1}, (), expected_cursor=None,
            scope_identity=scope,
        )
        self.assertEqual(result["inserted"], 0)
        adapter.release_leases()
        replacement = self.lease_store.acquire(*scope, "replacement-worker", lease_seconds=30)
        self.assertGreater(replacement.fencing_token, lease.fencing_token)

    def test_mutation_cannot_acquire_lease_after_provider_read_path_was_skipped(self):
        from layer1.onchain_worker_leases import WorkerLeaseLost
        adapter = OnChainIngestionStoreAdapter(
            self.ingestion_store, lease_store=self.lease_store,
            worker_id="unfenced-worker", lease_seconds=30,
        )
        scope = ("bitcoin-mainnet", "alchemy", "address:unleased")
        with self.assertRaisesRegex(WorkerLeaseLost, "must be acquired before provider reads"):
            adapter.commit_page(
                "cursor:unleased", {"next_block": 1}, (), expected_cursor=None,
                scope_identity=scope,
            )
        self.assertIsNone(self.ingestion_store.get_checkpoint("cursor:unleased"))
        row = self.lease_store.conn.execute(
            "SELECT worker_id FROM layer1_onchain_worker_leases WHERE network_id=? AND provider=? AND scope=?",
            scope,
        ).fetchone()
        self.assertIsNone(row)

    def test_expired_lease_is_not_silently_reacquired_by_stale_worker(self):
        import time
        from layer1.onchain_worker_leases import WorkerLeaseLost
        adapter = OnChainIngestionStoreAdapter(
            self.ingestion_store, lease_store=self.lease_store,
            worker_id="stale-worker", lease_seconds=0.01,
        )
        scope = ("bitcoin-mainnet", "alchemy", "address:expiry")
        old = adapter.ensure_scope_lease(scope)
        time.sleep(0.03)
        with self.assertRaises(WorkerLeaseLost):
            adapter.commit_page(
                "cursor:expired", {"next_block": 1}, (), expected_cursor=None,
                scope_identity=scope,
            )
        replacement = self.lease_store.acquire(*scope, "new-worker", lease_seconds=30)
        self.assertGreater(replacement.fencing_token, old.fencing_token)

    def test_runtime_budget_callback_blocks_commit_before_store_mutation(self):
        class BudgetExceeded(RuntimeError):
            pass
        adapter = OnChainIngestionStoreAdapter(self.ingestion_store)
        adapter.before_mutation = lambda: (_ for _ in ()).throw(BudgetExceeded("runtime budget"))
        scope = ("ethereum-mainnet", "alchemy", "address:budget")
        with self.assertRaisesRegex(BudgetExceeded, "runtime budget"):
            adapter.commit_page(
                "budget-cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=scope,
            )
        self.assertIsNone(self.ingestion_store.get_checkpoint("budget-cursor"))

    def test_generic_ingestion_adapter_requires_worker_identity_for_durable_leases(self):
        with self.assertRaises(ValueError):
            OnChainIngestionStoreAdapter(
                self.ingestion_store, lease_store=self.lease_store,
            )


if __name__ == "__main__":
    unittest.main()
