"""Real PostgreSQL acceptance for scoped Module 9 worker leases.

Only runs against the dedicated binance_onchain_test database. SQLite tests
are not a substitute for these PostgreSQL locking/transaction assertions.
"""
from __future__ import annotations

import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

TEST_DSN = os.environ.get("TEST_POSTGRES_DSN")


def _validate_test_target():
    if not TEST_DSN:
        return False
    from tests.postgres_test_support import validate_postgres_test_target
    validate_postgres_test_target(
        TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "")
    )
    return True


@unittest.skipUnless(TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresWorkerLeaseIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _validate_test_target():
            raise RuntimeError("PostgreSQL worker lease tests require the dedicated test database")
        from layer1.onchain_postgres import apply_postgres_migrations
        apply_postgres_migrations(TEST_DSN)

    def setUp(self):
        from layer1.onchain_worker_leases import PostgresOnChainWorkerLeaseStore
        self.leases = PostgresOnChainWorkerLeaseStore(TEST_DSN)
        self.identity = ("ethereum-mainnet", "alchemy", "contract:" + uuid4().hex)

    def tearDown(self):
        self.leases.close()

    def test_acquire_compete_renew_release_and_scope_isolation(self):
        from layer1.onchain_worker_leases import WorkerLeaseLost, WorkerLeaseUnavailable
        first = self.leases.acquire(*self.identity, "worker-a", lease_seconds=30)
        with self.assertRaises(WorkerLeaseUnavailable):
            self.leases.acquire(*self.identity, "worker-b", lease_seconds=30)
        renewed = self.leases.renew(first, lease_seconds=60)
        self.assertEqual(renewed.fencing_token, first.fencing_token)
        forged = type(first)(*first.scope_identity, "worker-b", first.fencing_token, first.expires_at, first.owner_token)
        with self.assertRaises(WorkerLeaseLost):
            self.leases.renew(forged, lease_seconds=30)
        with self.assertRaises(WorkerLeaseLost):
            self.leases.release(forged)
        self.leases.release(renewed)
        next_owner = self.leases.acquire(*self.identity, "worker-b", lease_seconds=30)
        self.assertGreater(next_owner.fencing_token, first.fencing_token)
        other_scope = self.leases.acquire(
            self.identity[0], self.identity[1], self.identity[2] + ":other",
            "worker-c", lease_seconds=30,
        )
        self.assertNotEqual(next_owner.scope_identity, other_scope.scope_identity)

    def test_concurrent_acquisition_has_exactly_one_winner(self):
        from layer1.onchain_worker_leases import (
            PostgresOnChainWorkerLeaseStore, WorkerLeaseUnavailable,
        )
        barrier = Barrier(2)

        def compete(worker_id):
            store = PostgresOnChainWorkerLeaseStore(TEST_DSN)
            try:
                barrier.wait()
                try:
                    return store.acquire(*self.identity, worker_id, lease_seconds=30)
                except WorkerLeaseUnavailable:
                    return None
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(compete, ("contender-a", "contender-b")))
        self.assertEqual(sum(item is not None for item in outcomes), 1)

    def test_expired_takeover_increments_fence_and_old_owner_cannot_commit(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_worker_leases import WorkerLeaseLost
        old = self.leases.acquire(*self.identity, "old-owner", lease_seconds=0.05)
        time.sleep(0.10)
        current = self.leases.acquire(*self.identity, "new-owner", lease_seconds=30)
        self.assertGreater(current.fencing_token, old.fencing_token)
        store = PostgresOnChainIngestionStore(TEST_DSN)
        cursor_key = "lease-test:" + uuid4().hex
        try:
            with self.assertRaises(WorkerLeaseLost):
                store.commit_page(
                    cursor_key, {"next": 1}, (), expected_cursor=None,
                    scope_identity=self.identity, worker_lease=old,
                )
            store.commit_page(
                cursor_key, {"next": 1}, (), expected_cursor=None,
                scope_identity=self.identity, worker_lease=current,
            )
            self.assertEqual(store.get_checkpoint(cursor_key), {"next": 1})
        finally:
            store.close()
            self.leases.release(current)

    def test_checkpoint_recovery_requires_and_checks_current_lease(self):
        from layer1.onchain_postgres import PostgresOnChainIngestionStore
        from layer1.onchain_worker_leases import WorkerLeaseLost
        store = PostgresOnChainIngestionStore(TEST_DSN)
        cursor_key = "lease-recovery-test:" + uuid4().hex
        lease = self.leases.acquire(*self.identity, "recovery-worker", lease_seconds=30)
        try:
            with self.assertRaisesRegex(ValueError, "requires an active scoped worker lease"):
                store.advance_checkpoint(
                    cursor_key, {"next": 1}, expected_cursor=None,
                    scope_identity=self.identity,
                )
            store.advance_checkpoint(
                cursor_key, {"next": 1}, expected_cursor=None,
                scope_identity=self.identity, worker_lease=lease,
            )
            self.assertEqual(store.get_checkpoint(cursor_key), {"next": 1})
            self.leases.release(lease)
            replacement = self.leases.acquire(*self.identity, "replacement", lease_seconds=30)
            with self.assertRaises(WorkerLeaseLost):
                store.advance_checkpoint(
                    cursor_key, {"next": 2}, expected_cursor={"next": 1},
                    scope_identity=self.identity, worker_lease=lease,
                )
            self.assertEqual(store.get_checkpoint(cursor_key), {"next": 1})
            self.leases.release(replacement)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
