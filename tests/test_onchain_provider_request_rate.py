import os
import tempfile
import time
import unittest

from layer1.onchain_provider_request_rate import (
    ProviderRequestRateConfigurationMismatch,
    ProviderRequestRateUnavailable,
    SQLiteOnChainProviderRequestRateStore,
)
from layer1.onchain_providers import XrplClusterReadOnlyAdapter


class ProviderRequestRateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "request-rate.sqlite")
        self.store = SQLiteOnChainProviderRequestRateStore(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_explicit_burst_and_refill_are_enforced(self):
        first = self.store.reserve("xrpl-egress", requests_per_second=2, burst_requests=3,
                                   config_fingerprint="a" * 64)
        self.assertTrue(first.granted)
        self.store.reserve("xrpl-egress", 2, 3, config_fingerprint="a" * 64)
        self.store.reserve("xrpl-egress", 2, 3, config_fingerprint="a" * 64)
        denied = self.store.reserve("xrpl-egress", 2, 3, config_fingerprint="a" * 64)
        self.assertFalse(denied.granted)
        self.assertGreater(denied.wait_seconds, 0.3)
        time.sleep(0.6)
        self.assertTrue(self.store.reserve("xrpl-egress", 2, 3,
                                           config_fingerprint="a" * 64).granted)

    def test_bucket_rejects_different_rate_burst_or_fingerprint(self):
        self.store.reserve("xrpl-egress", 2, 2, config_fingerprint="a" * 64)
        for rate, burst, fingerprint in ((3, 2, "a" * 64), (2, 3, "a" * 64),
                                         (2, 2, "b" * 64)):
            with self.subTest(rate=rate, burst=burst), self.assertRaises(ProviderRequestRateConfigurationMismatch):
                self.store.reserve("xrpl-egress", rate, burst, config_fingerprint=fingerprint)

    def test_invalid_rate_configuration_fails_closed(self):
        for rate, burst, fingerprint in ((0, 2, "a" * 64), (2, 0, "a" * 64),
                                         (True, 2, "a" * 64), (2, True, "a" * 64),
                                         (2, 2, "bad")):
            with self.subTest(rate=rate, burst=burst), self.assertRaises(ValueError):
                self.store.reserve("xrpl-egress", rate, burst, config_fingerprint=fingerprint)


class XrplAdapterRateGateTests(unittest.TestCase):
    def test_xrpl_counts_each_actual_transport_request(self):
        budget_calls = []
        class Transport:
            def call(self, method, params):
                return {"info": {"validated_ledger": {"seq": 1, "hash": "a" * 64, "age": 1},
                                 "complete_ledgers": "1-1"}}
        adapter = XrplClusterReadOnlyAdapter(
            "https://xrplcluster.com/", transport_factory=lambda endpoint, timeout: Transport(),
            request_budget_callback=lambda: budget_calls.append("request"),
        )
        adapter.probe()
        adapter.probe()
        self.assertEqual(len(budget_calls), 2)

    def test_denied_rate_reservation_prevents_xrpl_network_call(self):
        calls = []
        class Limiter:
            def reserve(self, *args, **kwargs):
                return type("Decision", (), {"granted": False, "wait_seconds": 1.25})()
        class Transport:
            def call(self, *args):
                calls.append(args)
                return {"info": {"validated_ledger": {"seq": 1, "hash": "a" * 64, "age": 1},
                                 "complete_ledgers": "1-1"}}
        adapter = XrplClusterReadOnlyAdapter(
            "https://xrplcluster.com/", transport_factory=lambda endpoint, timeout: Transport(),
            request_limiter=Limiter(), request_bucket_id="xrpl-egress",
            requests_per_second=2, burst_requests=3, request_config_fingerprint="a" * 64,
        )
        with self.assertRaises(ProviderRequestRateUnavailable):
            adapter.probe()
        self.assertEqual(calls, [])

    def test_xrpl_request_reservation_precedes_server_info(self):
        calls = []
        class Limiter:
            def reserve(self, bucket_id, rate, burst, *, config_fingerprint):
                calls.append(("reserve", bucket_id, rate, burst, config_fingerprint))
                return type("Decision", (), {"granted": True, "wait_seconds": 0})()
        class Transport:
            def call(self, method, params):
                calls.append(("network", method))
                return {"info": {"validated_ledger": {"seq": 1, "hash": "a" * 64, "age": 1},
                                 "complete_ledgers": "1-1"}}
        adapter = XrplClusterReadOnlyAdapter(
            "https://xrplcluster.com/", transport_factory=lambda endpoint, timeout: Transport(),
            request_limiter=Limiter(), request_bucket_id="xrpl-egress",
            requests_per_second=2, burst_requests=3, request_config_fingerprint="a" * 64,
        )
        self.assertEqual(adapter.probe().status, "AVAILABLE")
        self.assertEqual(calls[0][0], "reserve")
        self.assertEqual(calls[1], ("network", "server_info"))


if __name__ == "__main__":
    unittest.main()
