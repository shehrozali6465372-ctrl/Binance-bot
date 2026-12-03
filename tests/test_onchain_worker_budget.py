import time
import unittest
from types import SimpleNamespace

from layer1.onchain_worker_budget import OnChainWorkerBudgetExceeded
from layer1.onchain_evm_worker import EvmTransferIngestionWorker


class OnChainWorkerBudgetTests(unittest.TestCase):
    def worker(self, **kwargs):
        worker = object.__new__(EvmTransferIngestionWorker)
        worker.max_scopes_per_run = kwargs.get("max_scopes_per_run")
        worker.max_provider_requests_per_run = kwargs.get("max_provider_requests_per_run")
        worker.max_runtime_seconds = kwargs.get("max_runtime_seconds")
        worker._worker_run_started_at = time.monotonic()
        worker._worker_scopes_seen = set()
        worker._provider_requests_used = 0
        worker._active_scope_identity = None
        worker.retry_attempts = 1
        worker.sleep = lambda _: None
        worker.ingestion_store = SimpleNamespace(ensure_scope_lease=lambda scope: None)
        return worker

    def test_monitored_scope_budget_stops_before_claiming_next_scope(self):
        worker = self.worker(max_scopes_per_run=1)
        worker._ensure_worker_scope_lease(("ethereum-mainnet", "alchemy", "contract:a"))
        with self.assertRaisesRegex(OnChainWorkerBudgetExceeded, "scope budget"):
            worker._ensure_worker_scope_lease(("ethereum-mainnet", "alchemy", "contract:b"))
        self.assertEqual(len(worker._worker_scopes_seen), 1)

    def test_network_discovery_lease_does_not_consume_monitored_scope_budget(self):
        worker = self.worker(max_scopes_per_run=1)
        worker._ensure_worker_scope_lease(
            ("ethereum-mainnet", "alchemy", "network:discovery"), monitored_scope=False,
        )
        worker._ensure_worker_scope_lease(("ethereum-mainnet", "alchemy", "contract:a"))
        self.assertEqual(len(worker._worker_scopes_seen), 1)

    def test_provider_request_budget_counts_actual_attempts_and_stops_before_next(self):
        worker = self.worker(max_provider_requests_per_run=1)
        self.assertEqual(worker._retry_with_worker_budget(lambda: "ok"), "ok")
        with self.assertRaisesRegex(OnChainWorkerBudgetExceeded, "provider-request budget"):
            worker._retry_with_worker_budget(lambda: "must-not-run")
        self.assertEqual(worker._provider_requests_used, 1)

    def test_runtime_budget_fails_closed_before_provider_request(self):
        worker = self.worker(max_runtime_seconds=0.001)
        worker._worker_run_started_at -= 1
        with self.assertRaisesRegex(OnChainWorkerBudgetExceeded, "runtime budget"):
            worker._retry_with_worker_budget(lambda: "must-not-run")
        self.assertEqual(worker._provider_requests_used, 0)


if __name__ == "__main__":
    unittest.main()
