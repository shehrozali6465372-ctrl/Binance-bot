"""Real PostgreSQL acceptance for the shared account-wide provider quota bucket."""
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
    validate_postgres_test_target(
        TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "")
    )
    return True


@unittest.skipUnless(TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresProviderQuotaIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _validate_test_target():
            raise RuntimeError("provider quota tests require the dedicated PostgreSQL test database")
        from layer1.onchain_postgres import apply_postgres_migrations
        apply_postgres_migrations(TEST_DSN)

    def setUp(self):
        from layer1.onchain_provider_quota import PostgresOnChainProviderQuotaStore
        self.store = PostgresOnChainProviderQuotaStore(TEST_DSN)
        self.bucket_id = "test-alchemy:" + uuid4().hex

    def tearDown(self):
        self.store.close()

    def test_reservation_and_denial_are_shared_across_independent_connections(self):
        from layer1.onchain_provider_quota import PostgresOnChainProviderQuotaStore
        self.assertTrue(self.store.reserve(self.bucket_id, 10, 60, config_fingerprint="a" * 64).granted)
        other = PostgresOnChainProviderQuotaStore(TEST_DSN)
        try:
            denied = other.reserve(self.bucket_id, 10, 50, config_fingerprint="a" * 64)
            self.assertFalse(denied.granted)
            self.assertGreater(denied.wait_seconds, 0)
        finally:
            other.close()

    def test_concurrent_reservations_cannot_overspend_shared_account_bucket(self):
        barrier = Barrier(2)
        def reserve(_):
            from layer1.onchain_provider_quota import PostgresOnChainProviderQuotaStore
            store = PostgresOnChainProviderQuotaStore(TEST_DSN)
            try:
                barrier.wait()
                return store.reserve(self.bucket_id, 10, 60, config_fingerprint="a" * 64).granted
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, (1, 2)))
        self.assertEqual(sorted(results), [False, True])

    def test_bucket_rejects_inconsistent_method_cost_fingerprint(self):
        from layer1.onchain_provider_quota import ProviderQuotaConfigurationMismatch
        self.store.reserve(self.bucket_id, 10, 1, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderQuotaConfigurationMismatch):
            self.store.reserve(self.bucket_id, 10, 1, config_fingerprint="b" * 64)

    def test_bucket_rejects_different_account_rate_configuration(self):
        from layer1.onchain_provider_quota import ProviderQuotaConfigurationMismatch
        self.store.reserve(self.bucket_id, 10, 1, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderQuotaConfigurationMismatch):
            self.store.reserve(self.bucket_id, 20, 1, config_fingerprint="a" * 64)


if __name__ == "__main__":
    unittest.main()
