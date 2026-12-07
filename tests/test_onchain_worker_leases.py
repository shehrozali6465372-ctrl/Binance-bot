import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from layer1.onchain_worker_leases import (
    SQLiteOnChainWorkerLeaseStore,
    WorkerLeaseLost,
    WorkerLeaseUnavailable,
)


class SQLiteWorkerLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "leases.sqlite")
        self.leases = SQLiteOnChainWorkerLeaseStore(self.path)

    def tearDown(self):
        self.leases.close()
        self.temp.cleanup()

    def acquire(self, worker="worker-a", scope="address:one", ttl=30):
        return self.leases.acquire(
            "ethereum-mainnet", "alchemy", scope, worker, lease_seconds=ttl
        )

    def test_existing_sqlite_lease_table_is_upgraded_and_legacy_owner_is_fenced(self):
        import sqlite3
        legacy_path = os.path.join(self.temp.name, "legacy-leases.sqlite")
        conn = sqlite3.connect(legacy_path)
        conn.execute("""CREATE TABLE layer1_onchain_worker_leases (
            network_id TEXT NOT NULL, provider TEXT NOT NULL, scope TEXT NOT NULL,
            worker_id TEXT, fencing_token INTEGER NOT NULL, expires_at REAL NOT NULL,
            updated_at REAL NOT NULL, PRIMARY KEY(network_id, provider, scope)
        )""")
        conn.execute(
            "INSERT INTO layer1_onchain_worker_leases VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("ethereum-mainnet", "alchemy", "address:one", "legacy-owner", 5, 9999999999, 1),
        )
        conn.commit(); conn.close()
        upgraded = SQLiteOnChainWorkerLeaseStore(legacy_path)
        try:
            row = upgraded.conn.execute(
                "SELECT worker_id, owner_token, fencing_token FROM layer1_onchain_worker_leases"
            ).fetchone()
            self.assertEqual(row, (None, None, 5))
            lease = upgraded.acquire(
                "ethereum-mainnet", "alchemy", "address:one", "new-owner", lease_seconds=30,
            )
            self.assertEqual(lease.fencing_token, 6)
        finally:
            upgraded.close()

    def test_acquires_scoped_lease_with_first_fencing_token(self):
        lease = self.acquire()
        self.assertEqual(lease.worker_id, "worker-a")
        self.assertEqual(lease.scope_identity, (
            "ethereum-mainnet", "alchemy", "address:one"
        ))
        self.assertEqual(lease.fencing_token, 1)

    def test_competing_worker_cannot_acquire_active_scope(self):
        self.acquire()
        with self.assertRaises(WorkerLeaseUnavailable):
            self.acquire(worker="worker-b")

    def test_current_owner_can_renew_without_changing_fencing_token(self):
        lease = self.acquire()
        renewed = self.leases.renew(lease, lease_seconds=60)
        self.assertEqual(renewed.fencing_token, lease.fencing_token)
        self.assertGreater(renewed.expires_at, lease.expires_at)

    def test_wrong_owner_cannot_renew(self):
        lease = self.acquire()
        forged = type(lease)(
            lease.network_id, lease.provider, lease.scope, "worker-b",
            lease.fencing_token, lease.expires_at, lease.owner_token,
        )
        with self.assertRaises(WorkerLeaseLost):
            self.leases.renew(forged, lease_seconds=60)

    def test_same_worker_id_cannot_forge_random_owner_token(self):
        lease = self.acquire()
        forged = type(lease)(
            lease.network_id, lease.provider, lease.scope, lease.worker_id,
            lease.fencing_token, lease.expires_at, "x" * 43,
        )
        with self.assertRaises(WorkerLeaseLost):
            self.leases.renew(forged, lease_seconds=60)
        with self.assertRaises(WorkerLeaseLost):
            self.leases.release(forged)

    def test_current_owner_can_release(self):
        lease = self.acquire()
        self.leases.release(lease)
        replacement = self.acquire(worker="worker-b")
        self.assertEqual(replacement.fencing_token, lease.fencing_token + 1)

    def test_wrong_owner_cannot_release(self):
        lease = self.acquire()
        forged = type(lease)(
            lease.network_id, lease.provider, lease.scope, "worker-b",
            lease.fencing_token, lease.expires_at, lease.owner_token,
        )
        with self.assertRaises(WorkerLeaseLost):
            self.leases.release(forged)

    def test_expired_lease_can_be_taken_over_with_higher_fencing_token(self):
        old = self.acquire(ttl=0.01)
        import time
        time.sleep(0.03)
        new = self.acquire(worker="worker-b")
        self.assertGreater(new.fencing_token, old.fencing_token)
        with self.assertRaises(WorkerLeaseLost):
            self.leases.renew(old, lease_seconds=30)

    def test_scopes_are_independent_by_network_provider_and_monitored_scope(self):
        first = self.acquire(scope="address:one")
        second = self.acquire(worker="worker-b", scope="address:two")
        third = self.leases.acquire(
            "bitcoin-mainnet", "alchemy", "address:one", "worker-c",
            lease_seconds=30,
        )
        fourth = self.leases.acquire(
            "ethereum-mainnet", "other-provider", "address:one", "worker-d",
            lease_seconds=30,
        )
        self.assertEqual(
            {first.scope_identity, second.scope_identity,
             third.scope_identity, fourth.scope_identity},
            {
                ("ethereum-mainnet", "alchemy", "address:one"),
                ("ethereum-mainnet", "alchemy", "address:two"),
                ("bitcoin-mainnet", "alchemy", "address:one"),
                ("ethereum-mainnet", "other-provider", "address:one"),
            },
        )

    def test_concurrent_competing_workers_have_exactly_one_winner(self):
        barrier = Barrier(2)

        def compete(worker):
            contender = SQLiteOnChainWorkerLeaseStore(self.path)
            barrier.wait()
            try:
                return contender.acquire(
                    "ethereum-mainnet", "alchemy", "address:one", worker,
                    lease_seconds=30,
                )
            except WorkerLeaseUnavailable:
                return None
            finally:
                contender.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, ("worker-a", "worker-b")))
        winners = [result for result in results if result is not None]
        self.assertEqual(len(winners), 1)

    def test_fenced_commit_rejects_old_owner_after_takeover(self):
        from layer1.onchain_ingestion import OnChainIngestionStore
        store = OnChainIngestionStore(self.path)
        try:
            old = self.acquire(ttl=0.01)
            import time
            time.sleep(0.03)
            new = self.acquire(worker="worker-b")
            with self.assertRaises(WorkerLeaseLost):
                store.commit_page(
                    "cursor", {"next": 1}, (), expected_cursor=None,
                    scope_identity=old.scope_identity, worker_lease=old,
                )
            store.commit_page(
                "cursor", {"next": 1}, (), expected_cursor=None,
                scope_identity=new.scope_identity, worker_lease=new,
            )
            self.assertEqual(store.get_checkpoint("cursor"), {"next": 1})
        finally:
            store.close()

    def test_checkpoint_recovery_is_fenced_after_lease_takeover(self):
        from layer1.onchain_ingestion import OnChainIngestionStore
        store = OnChainIngestionStore(self.path)
        try:
            old = self.acquire(ttl=0.01)
            import time
            time.sleep(0.03)
            current = self.acquire(worker="worker-b")
            with self.assertRaises(WorkerLeaseLost):
                store.advance_checkpoint(
                    "recovery-cursor", {"next": 1}, expected_cursor=None,
                    scope_identity=old.scope_identity, worker_lease=old,
                )
            self.assertIsNone(store.get_checkpoint("recovery-cursor"))
            store.advance_checkpoint(
                "recovery-cursor", {"next": 1}, expected_cursor=None,
                scope_identity=current.scope_identity, worker_lease=current,
            )
            self.assertEqual(store.get_checkpoint("recovery-cursor"), {"next": 1})
        finally:
            store.close()

    def test_reorg_reconciliation_is_fenced_after_lease_takeover(self):
        from layer1.onchain_ingestion import OnChainIngestionStore
        store = OnChainIngestionStore(self.path)
        try:
            old = self.acquire(ttl=0.01)
            import time
            time.sleep(0.03)
            current = self.acquire(worker="worker-b")
            store.commit_page(
                "reorg-cursor", {"next": 11}, (), expected_cursor=None,
                scope_identity=current.scope_identity,
                canonical_blocks=({
                    "network_id": current.network_id, "provider": current.provider,
                    "scope": current.scope, "block_number": 10,
                    "block_hash": "a" * 64, "block_time": "2026-11-11T12:00:00+00:00",
                },), worker_lease=current,
            )
            with self.assertRaises(WorkerLeaseLost):
                store.reconcile_block(
                    old.network_id, 10, "b" * 64, provider=old.provider,
                    scope=old.scope, expected_stored_hash="a" * 64,
                    worker_lease=old,
                )
            self.assertEqual(
                store.get_block_hash(current.network_id, current.provider, current.scope, 10),
                "a" * 64,
            )
        finally:
            store.close()

    def test_fenced_commit_rejects_a_lease_for_another_scope(self):
        from layer1.onchain_ingestion import OnChainIngestionStore
        store = OnChainIngestionStore(self.path)
        try:
            lease = self.acquire(scope="address:one")
            with self.assertRaises(WorkerLeaseLost):
                store.commit_page(
                    "cursor", {"next": 1}, (), expected_cursor=None,
                    scope_identity=("ethereum-mainnet", "alchemy", "address:two"),
                    worker_lease=lease,
                )
            self.assertIsNone(store.get_checkpoint("cursor"))
        finally:
            store.close()

    def test_fenced_page_failure_rolls_back_events_journal_and_checkpoint(self):
        from layer1.onchain_ingestion import OnChainIngestionStore, NormalizedTransferEvent
        store = OnChainIngestionStore(self.path)
        try:
            lease = self.acquire()
            event = NormalizedTransferEvent(
                event_id="event-1", network_id="ethereum-mainnet",
                provider="alchemy", scope="address:one", asset_id="asset:one",
                mapping_id="mapping:one", transaction_hash="a" * 64,
                block_number=10, block_hash="b" * 64, event_index=0,
                from_address="0x" + "1" * 40, to_address="0x" + "2" * 40,
                amount_raw="1", decimals=18,
                block_time="2026-11-11T12:00:00+00:00",
                observed_at="2026-11-11T12:00:01+00:00",
                canonical_status="CANONICAL", provenance="test",
            )
            original_block = {
                "network_id": "ethereum-mainnet", "provider": "alchemy",
                "scope": "address:one", "block_number": 10,
                "block_hash": "c" * 64, "block_time": "2026-11-11T12:00:00+00:00",
            }
            conflicting_block = {**original_block, "block_hash": "b" * 64}
            store.commit_page(
                "cursor", {"next": 10}, (), expected_cursor=None,
                scope_identity=lease.scope_identity,
                canonical_blocks=(original_block,), worker_lease=lease,
            )
            with self.assertRaisesRegex(ValueError, "canonical block hash conflict"):
                store.commit_page(
                    "cursor", {"next": 11}, [event], expected_cursor={"next": 10},
                    scope_identity=lease.scope_identity,
                    canonical_blocks=(conflicting_block,), worker_lease=lease,
                )
            self.assertIsNone(store.get_event("event-1", "ethereum-mainnet", "alchemy", "address:one"))
            self.assertEqual(store.get_checkpoint("cursor"), {"next": 10})
            self.assertEqual(
                store.get_block_hash("ethereum-mainnet", "alchemy", "address:one", 10),
                "c" * 64,
            )
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
