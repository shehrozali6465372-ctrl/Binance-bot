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

    def test_forward_migration_adopts_legacy_lease_table_and_fences_old_owner(self):
        import pathlib
        import psycopg
        from psycopg import sql
        schema = "lease_migration_" + uuid4().hex
        connection = psycopg.connect(TEST_DSN, autocommit=True)
        try:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            connection.execute("""CREATE TABLE layer1_onchain_worker_leases (
                network_id TEXT NOT NULL, provider TEXT NOT NULL, scope TEXT NOT NULL,
                worker_id TEXT, fencing_token BIGINT NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
                expires_at TIMESTAMPTZ NOT NULL DEFAULT '-infinity'::timestamptz,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY (network_id, provider, scope),
                CHECK (length(btrim(network_id)) > 0),
                CHECK (length(btrim(provider)) > 0),
                CHECK (length(btrim(scope)) > 0),
                CHECK (worker_id IS NULL OR length(btrim(worker_id)) > 0)
            )""")
            connection.execute("CREATE INDEX idx_layer1_onchain_worker_lease_expiry ON layer1_onchain_worker_leases(expires_at) WHERE worker_id IS NOT NULL")
            connection.execute(
                "INSERT INTO layer1_onchain_worker_leases(network_id,provider,scope,worker_id,fencing_token,expires_at) VALUES (%s,%s,%s,%s,%s,clock_timestamp()+interval '1 hour')",
                ("ethereum-mainnet", "alchemy", "contract:legacy", "legacy-owner", 7),
            )
            migration = pathlib.Path("layer1/migrations/postgresql/0013_onchain_worker_leases.sql").read_text()
            connection.execute(migration)
            row = connection.execute(
                "SELECT worker_id, owner_token, fencing_token, expires_at <= clock_timestamp() FROM layer1_onchain_worker_leases WHERE scope='contract:legacy'"
            ).fetchone()
            self.assertEqual(row, (None, None, 7, True))
            constraint = connection.execute(
                "SELECT 1 FROM pg_constraint WHERE conname='layer1_onchain_worker_leases_owner_token_check' AND conrelid='layer1_onchain_worker_leases'::regclass"
            ).fetchone()
            self.assertIsNotNone(constraint)
        finally:
            connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
            connection.close()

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
