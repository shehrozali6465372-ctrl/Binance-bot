"""Explicit per-process Module 9 worker budgets; no operational defaults."""
from __future__ import annotations

import math
import time


class OnChainWorkerBudgetExceeded(RuntimeError):
    """Raised before a provider request or monitored scope exceeds its budget."""


class OnChainWorkerBudgetMixin:
    def _configure_worker_budgets(
        self, *, max_scopes_per_run=None, max_provider_requests_per_run=None,
        max_runtime_seconds=None,
    ) -> None:
        for name, value in (
            ("max_scopes_per_run", max_scopes_per_run),
            ("max_provider_requests_per_run", max_provider_requests_per_run),
        ):
            if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError(f"{name} must be a positive integer when configured")
        if max_runtime_seconds is not None and (
                isinstance(max_runtime_seconds, bool)
                or not isinstance(max_runtime_seconds, (int, float))
                or not math.isfinite(max_runtime_seconds) or max_runtime_seconds <= 0):
            raise ValueError("max_runtime_seconds must be a positive finite number when configured")
        self.max_scopes_per_run = max_scopes_per_run
        self.max_provider_requests_per_run = max_provider_requests_per_run
        self.max_runtime_seconds = (
            float(max_runtime_seconds) if max_runtime_seconds is not None else None
        )
        self._begin_worker_run()

    def _begin_worker_run(self) -> None:
        self._worker_run_started_at = time.monotonic()
        self._provider_requests_used = 0
        self._worker_scopes_seen: set[tuple[str, str, str]] = set()
        self._provider_request_budget_in_adapter = bool(
            hasattr(getattr(self, "provider", None), "request_budget_callback")
        )
        if self._provider_request_budget_in_adapter:
            self.provider.request_budget_callback = self._consume_provider_request_budget
        if hasattr(self, "_active_scope_identity"):
            self._active_scope_identity = None

    def _check_worker_runtime_budget(self) -> None:
        if (self.max_runtime_seconds is not None
                and time.monotonic() - self._worker_run_started_at >= self.max_runtime_seconds):
            raise OnChainWorkerBudgetExceeded("Module 9 worker runtime budget exhausted")

    def _consume_provider_request_budget(self) -> None:
        self._check_worker_runtime_budget()
        if (self.max_provider_requests_per_run is not None
                and self._provider_requests_used >= self.max_provider_requests_per_run):
            raise OnChainWorkerBudgetExceeded("Module 9 provider-request budget exhausted")
        self._provider_requests_used += 1

    def _ensure_worker_scope_lease(self, scope_identity, *, monitored_scope: bool = True):
        identity = tuple(scope_identity)
        if monitored_scope and identity not in self._worker_scopes_seen:
            if (self.max_scopes_per_run is not None
                    and len(self._worker_scopes_seen) >= self.max_scopes_per_run):
                raise OnChainWorkerBudgetExceeded("Module 9 monitored-scope budget exhausted")
            self._worker_scopes_seen.add(identity)
        self._check_worker_runtime_budget()
        return self.ingestion_store.ensure_scope_lease(identity)

    def _retry_with_worker_budget(self, operation):
        def owned_operation():
            self._check_worker_runtime_budget()
            if self._active_scope_identity is not None:
                self.ingestion_store.ensure_scope_lease(self._active_scope_identity)
            if not getattr(self, "_provider_request_budget_in_adapter", False):
                self._consume_provider_request_budget()
            result = operation()
            if self._active_scope_identity is not None:
                # A slow call that outlives its lease must not feed a later commit.
                self.ingestion_store.ensure_scope_lease(self._active_scope_identity)
            self._check_worker_runtime_budget()
            return result
        from .onchain_providers import retry_provider_operation
        return retry_provider_operation(
            owned_operation, attempts=self.retry_attempts, sleep=self.sleep,
        )

    def _finish_worker_summary(self, result: dict) -> dict:
        result["provider_attempts_used"] = self._provider_requests_used
        result["scopes_processed"] = len(self._worker_scopes_seen)
        result["runtime_seconds"] = round(time.monotonic() - self._worker_run_started_at, 3)
        return result
