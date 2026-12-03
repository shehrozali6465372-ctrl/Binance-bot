"""Shared store boundary used by on-chain ingestion workers.

PostgreSQL writes require an injected durable lease store and stable worker ID.
The adapter renews/acquires leases by exact network/provider/monitored scope
and supplies the fencing token to every protected write.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Optional

from .onchain import OnChainStore
from .onchain_ingestion import NormalizedTransferEvent, OnChainIngestionStore, _UNSET
from .onchain_postgres import PostgresOnChainIngestionStore, PostgresOnChainStore
from .onchain_worker_leases import (
    PostgresOnChainWorkerLeaseStore,
    SQLiteOnChainWorkerLeaseStore,
    WorkerLease,
    WorkerLeaseLost,
)


class OnChainMappingStoreAdapter:
    """The verified-mapping contract shared by chain workers."""

    def __init__(self, store):
        self.store = store

    @property
    def engine(self):
        return self.store.engine

    def iter_verified_mappings(self, network_id: Optional[str] = None, *, page_size: int = 100):
        return self.store.iter_verified_mappings(network_id, page_size=page_size)

    def get_verified_mapping(self, mapping_id: str):
        return self.store.get_verified_mapping(mapping_id)

    def get_latest_accepted_observation(self, mapping_id: str):
        return self.store.get_latest_accepted_observation(mapping_id)

    def get_observation(self, observation_id: str):
        return self.store.get_observation(observation_id)

    def list_verified_mappings(self, network_id: Optional[str] = None):
        return list(self.iter_verified_mappings(network_id))


class OnChainIngestionStoreAdapter:
    """Atomic journal/checkpoint adapter with scoped fencing for chain workers."""

    def __init__(
        self,
        store: OnChainIngestionStore | PostgresOnChainIngestionStore,
        *,
        lease_store: Optional[PostgresOnChainWorkerLeaseStore | SQLiteOnChainWorkerLeaseStore] = None,
        worker_id: Optional[str] = None,
        lease_seconds: Optional[float] = None,
    ):
        if isinstance(store, PostgresOnChainIngestionStore):
            if not isinstance(lease_store, PostgresOnChainWorkerLeaseStore):
                raise ValueError("PostgreSQL on-chain workers require a PostgreSQL worker lease store")
            if not isinstance(worker_id, str) or not worker_id.strip():
                raise ValueError("PostgreSQL on-chain workers require an explicit worker_id")
        elif lease_store is not None and not isinstance(
            lease_store, (SQLiteOnChainWorkerLeaseStore, PostgresOnChainWorkerLeaseStore)
        ):
            raise ValueError("lease_store must be a supported durable worker lease store")
        if lease_store is not None and (not isinstance(worker_id, str) or not worker_id.strip()):
            raise ValueError("a durable worker lease store requires an explicit worker_id")
        if lease_store is not None and (
                isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float))
                or not math.isfinite(lease_seconds) or lease_seconds <= 0):
            raise ValueError("an explicit positive finite lease_seconds is required for durable worker leases")
        self.store = store
        self.raw_store = store
        self.lease_store = lease_store
        self.worker_id = worker_id
        self.lease_seconds = float(lease_seconds) if lease_seconds is not None else None
        self.before_mutation = None
        self._leases: dict[tuple[str, str, str], WorkerLease] = {}

    def _lease_for_scope(self, scope_identity, *, allow_acquire: bool = True) -> Optional[WorkerLease]:
        if self.lease_store is None:
            return None
        identity = tuple(scope_identity or ())
        if len(identity) != 3 or any(not isinstance(part, str) or not part.strip() for part in identity):
            raise ValueError("scope_identity must be (network_id, provider, scope)")
        lease = self._leases.get(identity)
        if lease is not None:
            try:
                lease = self.lease_store.renew(lease, lease_seconds=self.lease_seconds)
            except WorkerLeaseLost:
                self._leases.pop(identity, None)
                # A worker that lost its lease must abandon the in-flight scope.
                # Reacquiring here could fence a newer owner and then commit data
                # fetched before ownership was regained.
                raise
        elif allow_acquire:
            lease = self.lease_store.acquire(
                *identity, self.worker_id, lease_seconds=self.lease_seconds
            )
        else:
            raise WorkerLeaseLost(
                "scope lease must be acquired before provider reads and durable mutations"
            )
        self._leases[identity] = lease
        return lease

    def ensure_scope_lease(self, scope_identity) -> Optional[WorkerLease]:
        """Acquire/renew before provider work begins for this monitored scope."""
        return self._lease_for_scope(scope_identity)

    def release_scope_lease(self, scope_identity) -> None:
        """Release one lease after a short shared network-level probe."""
        identity = tuple(scope_identity or ())
        lease = self._leases.pop(identity, None)
        if lease is None:
            return
        try:
            self.lease_store.release(lease)
        except WorkerLeaseLost:
            # Expired or taken over leases are no longer ours to release.
            return

    def release_leases(self) -> None:
        """Release only leases still owned by this worker; stale tokens fail closed."""
        for lease in tuple(self._leases.values()):
            try:
                self.lease_store.release(lease)
            except WorkerLeaseLost:
                pass
        self._leases.clear()

    def __getattr__(self, name):
        # Preserve the complete store protocol surface while interposing on
        # every mutation that must carry a lease/fencing proof.
        return getattr(self.store, name)

    def _check_before_mutation(self) -> None:
        if self.before_mutation is not None:
            self.before_mutation()

    def get_checkpoint(self, cursor_key: str) -> Optional[Any]:
        return self.store.get_checkpoint(cursor_key)

    def advance_checkpoint(self, cursor_key: str, next_cursor: Any, *,
                           expected_cursor: Any, scope_identity):
        self._check_before_mutation()
        lease = self._lease_for_scope(scope_identity, allow_acquire=False)
        kwargs = {"expected_cursor": expected_cursor, "scope_identity": scope_identity}
        if lease is not None:
            kwargs["worker_lease"] = lease
        return self.store.advance_checkpoint(cursor_key, next_cursor, **kwargs)

    def commit_page(
        self, cursor_key: str, next_cursor: Any,
        events: Iterable[NormalizedTransferEvent], *,
        allow_recanonicalized: bool = False,
        canonical_blocks: Iterable[dict] = (),
        canonical_slots: Iterable[dict] = (),
        expected_cursor: Any = _UNSET,
        scope_identity: Any = None,
        **extra,
    ) -> dict:
        self._check_before_mutation()
        kwargs = {
            "allow_recanonicalized": allow_recanonicalized,
            "canonical_blocks": canonical_blocks,
            "canonical_slots": canonical_slots,
            "scope_identity": scope_identity,
        }
        if expected_cursor is not _UNSET:
            kwargs["expected_cursor"] = expected_cursor
        kwargs.update(extra)
        lease = self._lease_for_scope(scope_identity, allow_acquire=False)
        if lease is not None:
            kwargs["worker_lease"] = lease
        return self.store.commit_page(cursor_key, next_cursor, events, **kwargs)

    def get_block_hash(
        self, network_id: str, provider: str, scope: str, block_number: int
    ) -> Optional[str]:
        return self.store.get_block_hash(network_id, provider, scope, block_number)

    def get_solana_slot_journal(
        self, network_id: str, provider: str, scope: str, start_slot: int, end_slot: int
    ):
        return self.store.get_solana_slot_journal(
            network_id, provider, scope, start_slot, end_slot
        )

    def reconcile_block(
        self, network_id: str, block_number: int, canonical_block_hash: str,
        provider: Optional[str] = None, scope: Optional[str] = None,
        **extra,
    ) -> int:
        self._check_before_mutation()
        kwargs = dict(extra)
        if self.lease_store is not None:
            kwargs["worker_lease"] = self._lease_for_scope(
                (network_id, provider, scope), allow_acquire=False,
            )
        return self.store.reconcile_block(
            network_id, block_number, canonical_block_hash,
            provider=provider, scope=scope, **kwargs,
        )


# Backwards-compatible names retained for the existing EVM worker/imports.
EvmMappingStoreAdapter = OnChainMappingStoreAdapter
EvmIngestionStoreAdapter = OnChainIngestionStoreAdapter
