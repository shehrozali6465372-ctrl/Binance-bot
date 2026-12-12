import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from layer1.onchain_providers import AlchemyReadOnlyAdapter
from layer1.onchain_provider_quota import (
    ProviderQuotaConfigurationMismatch,
    ProviderQuotaCostExceedsCapacity,
    SQLiteOnChainProviderQuotaStore,
)


class AlchemyProviderQuotaAdapterTests(unittest.TestCase):
    def test_alchemy_rpc_reserves_method_cost_before_network_transport(self):
        calls = []
        class Limiter:
            def reserve(self, bucket_id, cu_per_second, cost_cu, *, config_fingerprint):
                calls.append((bucket_id, cu_per_second, cost_cu, config_fingerprint))
                return type("Decision", (), {"granted": True, "wait_seconds": 0})()
        class Transport:
            def call(self, method, params):
                calls.append(("network", method))
                return "0x1"
        adapter = AlchemyReadOnlyAdapter(
            "test-key", transport_factory=lambda endpoint, timeout: Transport(),
            quota_limiter=Limiter(), quota_bucket_id="account", quota_cu_per_second=100,
            quota_method_costs={"eth_chainId": 5}, quota_config_fingerprint="a" * 64,
        )
        self.assertEqual(adapter._call("ethereum-mainnet", "eth_chainId"), "0x1")
        self.assertEqual(calls[0], ("account", 100, 5, "a" * 64))
        self.assertEqual(calls[1], ("network", "eth_chainId"))

    def test_alchemy_counts_each_actual_rpc_transport_request(self):
        budget_calls = []
        class Transport:
            def call(self, method, params): return "0x1"
        adapter = AlchemyReadOnlyAdapter(
            "test-key", transport_factory=lambda endpoint, timeout: Transport(),
            request_budget_callback=lambda: budget_calls.append("request"),
        )
        adapter._call("ethereum-mainnet", "eth_chainId")
        adapter._call("ethereum-mainnet", "eth_getBlockByNumber", ["finalized", False])
        self.assertEqual(len(budget_calls), 2)

    def test_alchemy_quota_denial_prevents_network_transport(self):
        calls = []
        class Limiter:
            def reserve(self, *args, **kwargs):
                return type("Decision", (), {"granted": False, "wait_seconds": 0.5})()
        class Transport:
            def call(self, *args):
                calls.append("network")
                return "0x1"
        adapter = AlchemyReadOnlyAdapter(
            "test-key", transport_factory=lambda endpoint, timeout: Transport(),
            quota_limiter=Limiter(), quota_bucket_id="account", quota_cu_per_second=100,
            quota_method_costs={"eth_chainId": 5}, quota_config_fingerprint="a" * 64,
        )
        from layer1.onchain_provider_quota import ProviderQuotaUnavailable
        with self.assertRaises(ProviderQuotaUnavailable):
            adapter._call("ethereum-mainnet", "eth_chainId")
        self.assertEqual(calls, [])

    def test_alchemy_quota_requires_cost_for_every_actual_method(self):
        adapter = AlchemyReadOnlyAdapter(
            "test-key", transport_factory=lambda endpoint, timeout: None,
            quota_limiter=object(), quota_bucket_id="account", quota_cu_per_second=100,
            quota_method_costs={"eth_chainId": 5}, quota_config_fingerprint="a" * 64,
        )
        with self.assertRaisesRegex(ValueError, "no verified throughput-CU cost"):
            adapter._call("ethereum-mainnet", "eth_getLogs", [])


class OnChainProviderQuotaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "quota.sqlite")
        self.store = SQLiteOnChainProviderQuotaStore(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_reserves_shared_compute_units_from_ten_second_bucket(self):
        result = self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=60, config_fingerprint="a" * 64)
        self.assertTrue(result.granted)
        self.assertAlmostEqual(result.remaining_cu, 40, places=3)
        denied = self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=50, config_fingerprint="a" * 64)
        self.assertFalse(denied.granted)
        self.assertGreater(denied.wait_seconds, 0.8)
        self.assertLess(denied.wait_seconds, 1.2)

    def test_refills_using_database_clock_and_allows_later_reservation(self):
        self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=100, config_fingerprint="a" * 64)
        time.sleep(1.1)
        result = self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=10, config_fingerprint="a" * 64)
        self.assertTrue(result.granted)

    def test_bucket_is_shared_between_independent_store_instances(self):
        from unittest.mock import patch

        other = SQLiteOnChainProviderQuotaStore(self.path)
        try:
            # Freeze both connections to the same database-clock instant. Otherwise
            # scheduler load can refill 1 CU between reservations and make this
            # cross-instance sharing assertion timing-dependent.
            with (
                patch.object(self.store, "_now", return_value=1_000_000.0),
                patch.object(other, "_now", return_value=1_000_000.0),
            ):
                self.assertTrue(self.store.reserve("alchemy-team", 10, 100, config_fingerprint="a" * 64).granted)
                result = other.reserve("alchemy-team", 10, 1, config_fingerprint="a" * 64)
            self.assertFalse(result.granted)
        finally:
            other.close()

    def test_concurrent_reservations_cannot_overspend_bucket(self):
        barrier = threading.Barrier(2)
        def reserve(_):
            store = SQLiteOnChainProviderQuotaStore(self.path)
            try:
                barrier.wait()
                return store.reserve("alchemy-team", 10, 60, config_fingerprint="a" * 64).granted
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, (1, 2)))
        self.assertEqual(sorted(results), [False, True])

    def test_rejects_different_account_quota_configuration(self):
        self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=1, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderQuotaConfigurationMismatch):
            self.store.reserve("alchemy-team", cu_per_second=20, cost_cu=1, config_fingerprint="a" * 64)
        with self.assertRaises(ProviderQuotaConfigurationMismatch):
            self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=1, config_fingerprint="b" * 64)

    def test_rejects_single_request_cost_above_ten_second_capacity(self):
        with self.assertRaises(ProviderQuotaCostExceedsCapacity):
            self.store.reserve("alchemy-team", cu_per_second=10, cost_cu=101, config_fingerprint="a" * 64)

    def test_rejects_invalid_bucket_identity_rate_and_cost(self):
        for args in (("", 10, 1), ("alchemy-team", 0, 1), ("alchemy-team", 10, 0),
                     ("alchemy-team", True, 1), ("alchemy-team", 10, True)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.store.reserve(*args, config_fingerprint="a" * 64)


if __name__ == "__main__":
    unittest.main()
