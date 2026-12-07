"""Real PostgreSQL acceptance for shared provider request-rate buckets."""
from __future__ import annotations

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

TEST_DSN = os.environ.get("TEST_POSTGRES_DSN")


def _validate_test_target():
    if not TEST_DSN:
        return False
    from tests.postgres_test_support import validate_postgres_test_target
    validate_postgres_test_target(TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", ""))
    return True


@unittest.skipUnless(TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresProviderRequestRateIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _validate_test_target():
            raise RuntimeError("request-rate tests require the dedicated PostgreSQL test database")
        from layer1.onchain_postgres import apply_postgres_migrations
        apply_postgres_migrations(TEST_DSN)

    def setUp(self):
        from layer1.onchain_provider_request_rate import PostgresOnChainProviderRequestRateStore
        self.store = PostgresOnChainProviderRequestRateStore(TEST_DSN)
        self.bucket_id = "test-xrpl-egress:" + uuid4().hex

    def tearDown(self):
        self.store.close()

    def test_reservation_is_shared_across_independent_connections(self):
        from layer1.onchain_provider_request_rate import PostgresOnChainProviderRequestRateStore
        self.assertTrue(self.store.reserve(self.bucket_id, 2, 3, config_fingerprint="a" * 64).granted)
        other = PostgresOnChainProviderRequestRateStore(TEST_DSN)
        try:
            self.assertTrue(other.reserve(self.bucket_id, 2, 3, config_fingerprint="a" * 64).granted)
            self.assertTrue(other.reserve(self.bucket_id, 2, 3, config_fingerprint="a" * 64).granted)
            denied = other.reserve(self.bucket_id, 2, 3, config_fingerprint="a" * 64)
            self.assertFalse(denied.granted)
        finally:
            other.close()

    def test_concurrent_reservations_cannot_exceed_configured_burst(self):
        barrier = Barrier(2)
        def reserve(_):
            from layer1.onchain_provider_request_rate import PostgresOnChainProviderRequestRateStore
            store = PostgresOnChainProviderRequestRateStore(TEST_DSN)
            try:
                barrier.wait()
                return store.reserve(self.bucket_id, 1, 1, config_fingerprint="b" * 64).granted
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, (1, 2)))
        self.assertEqual(sorted(results), [False, True])

    def test_configuration_drift_fails_closed(self):
        from layer1.onchain_provider_request_rate import ProviderRequestRateConfigurationMismatch
        self.store.reserve(self.bucket_id, 2, 3, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderRequestRateConfigurationMismatch):
            self.store.reserve(self.bucket_id, 3, 3, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderRequestRateConfigurationMismatch):
            self.store.reserve(self.bucket_id, 2, 3, config_fingerprint="b" * 64)


if __name__ == "__main__":
    unittest.main()
