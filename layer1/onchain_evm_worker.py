"""Bounded, restart-safe ingestion of mapped Ethereum and BNB ERC-20 logs.

Both networks use eth_getLogs and the stable transaction_hash:log_index
identity. Alchemy Ethereum transfer summaries are intentionally not used.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable

from .onchain import OnChainAssetMapping
from .onchain_evidence_security import (
    build_event_derivation_manifest, event_record_locator, SignedEventManifest,
)
from .onchain_ingestion import (
    OnChainFinalitySnapshot, normalize_evm_transfer_log, _is_uint256_decimal,
)
from .onchain_providers import (
    MAX_DATETIME_UNIX_TIMESTAMP,
    EvmTokenTransferLog, ProviderTransportError, retry_provider_operation,
    TRANSFER_EVENT_TOPIC,
    _capture_provider_run_receipts, drain_provider_run_receipts,
    include_provider_receipts_in_current_scope,
)
from .onchain_evm_store import OnChainIngestionStoreAdapter, OnChainMappingStoreAdapter
from .onchain_worker_budget import OnChainWorkerBudgetMixin
from .onchain_protocols import (
    OnChainIngestionStoreProtocol, OnChainMappingStoreProtocol,
    require_ingestion_store, require_mapping_store,
)


EVM_NETWORKS = {
    "ethereum-mainnet": {"chain_id": "1", "provider_prefix": "ethereum"},
    "bnb-smart-chain-mainnet": {"chain_id": "56", "provider_prefix": "bnb"},
}
MAX_PROVIDER_BLOCK_SPAN = 10
_RETRYABLE = {"TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED"}


class EvmTransferIngestionWorker(OnChainWorkerBudgetMixin):
    """Ingest bounded finalized Ethereum/BNB token ranges into the existing atomic store."""

    def __init__(
        self,
        provider,
        mapping_store: OnChainMappingStoreProtocol,
        ingestion_store: OnChainIngestionStoreProtocol,
        *,
        start_blocks: dict[str, int],
        max_blocks_per_run: int,
        reorg_lookback_blocks: int,
        retry_attempts: int = 3,
        worker_lease_store=None, worker_id: str | None = None,
        lease_seconds: float | None = None,
        max_scopes_per_run: int | None = None,
        max_provider_requests_per_run: int | None = None,
        max_runtime_seconds: float | None = None,
        event_manifest_signer=None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        require_mapping_store(mapping_store)
        require_ingestion_store(ingestion_store)
        if not isinstance(start_blocks, dict) or not start_blocks:
            raise ValueError("explicit start_blocks are required for each verified mapping")
        for mapping_id, height in start_blocks.items():
            if not isinstance(mapping_id, str) or not mapping_id.strip():
                raise ValueError("start block mapping IDs must be non-empty strings")
            if isinstance(height, bool) or not isinstance(height, int) or height < 0:
                raise ValueError("start blocks must be non-negative integers")
        if isinstance(max_blocks_per_run, bool) or not isinstance(max_blocks_per_run, int) or not 1 <= max_blocks_per_run <= 1000:
            raise ValueError("max_blocks_per_run must be between 1 and 1000")
        if max_blocks_per_run < 1:
            raise ValueError("max_blocks_per_run must be positive")
        if isinstance(reorg_lookback_blocks, bool) or not isinstance(reorg_lookback_blocks, int) or reorg_lookback_blocks < 0:
            raise ValueError("reorg_lookback_blocks must be a non-negative integer")
        if isinstance(retry_attempts, bool) or not isinstance(retry_attempts, int) or not 1 <= retry_attempts <= 5:
            raise ValueError("retry_attempts must be between 1 and 5")
        self.provider = provider
        self.mapping_store = OnChainMappingStoreAdapter(mapping_store)
        self.ingestion_store = OnChainIngestionStoreAdapter(
            ingestion_store, lease_store=worker_lease_store,
            worker_id=worker_id, lease_seconds=lease_seconds,
        )
        self._active_scope_identity = None
        self._configure_worker_budgets(
            max_scopes_per_run=max_scopes_per_run,
            max_provider_requests_per_run=max_provider_requests_per_run,
            max_runtime_seconds=max_runtime_seconds,
        )
        self.ingestion_store.before_mutation = self._check_worker_runtime_budget
        self.start_blocks = dict(start_blocks)
        self.max_blocks_per_run = max_blocks_per_run
        self.reorg_lookback_blocks = reorg_lookback_blocks
        self.retry_attempts = retry_attempts
        if event_manifest_signer is not None and not callable(getattr(event_manifest_signer, "sign", None)):
            raise ValueError("event manifest signer must expose a sign(manifest) client")
        self.event_manifest_signer = event_manifest_signer
        self.sleep = sleep
        self.clock = clock

    def _retry(self, operation):
        return self._retry_with_worker_budget(operation)

    @staticmethod
    def _cursor_key(mapping: OnChainAssetMapping) -> str:
        return f"alchemy:{mapping.network_id}:contract:{mapping.contract_address.lower()}"

    @staticmethod
    def _validate_mapping(mapping: OnChainAssetMapping) -> None:
        network = EVM_NETWORKS.get(mapping.network_id)
        if (network is None or mapping.network_family != "EVM"
                or mapping.chain_id != network["chain_id"] or mapping.mapping_status != "VERIFIED"
                or mapping.representation not in {"TOKEN", "WRAPPED", "BRIDGED", "DERIVATIVE"}
                or not isinstance(mapping.token_standard, str)
                or mapping.token_standard not in {"ERC20", "ERC-20"}
                or isinstance(mapping.decimals, bool) or not isinstance(mapping.decimals, int)
                or not 0 <= mapping.decimals <= 36
                or not isinstance(mapping.contract_address, str)
                or re.fullmatch(r"0x[0-9a-fA-F]{40}", mapping.contract_address) is None):
            raise ValueError("worker encountered a mapping outside the verified Ethereum/BNB token scope")

    def _header(self, mapping: OnChainAssetMapping, height: int) -> dict:
        prefix = EVM_NETWORKS[mapping.network_id]["provider_prefix"]
        method = getattr(self.provider, f"fetch_{prefix}_block_header")
        header = self._retry(lambda: method(height))
        if (not isinstance(header, dict)
                or isinstance(header.get("number"), bool)
                or not isinstance(header.get("number"), int)
                or header.get("number") != height
                or not isinstance(header.get("hash"), str)
                or re.fullmatch(r"0x[0-9a-fA-F]{64}", header["hash"]) is None
                or not isinstance(header.get("parent_hash"), str)
                or re.fullmatch(r"0x[0-9a-f]{64}", header["parent_hash"]) is None
                or not isinstance(header.get("transaction_hashes"), tuple)
                or any(not isinstance(item, str) or re.fullmatch(r"0x[0-9a-f]{64}", item) is None
                       for item in header["transaction_hashes"])
                or len(set(header["transaction_hashes"])) != len(header["transaction_hashes"])
                or isinstance(header.get("timestamp"), bool)
                or not isinstance(header.get("timestamp"), int) or not 0 <= header["timestamp"] <= MAX_DATETIME_UNIX_TIMESTAMP):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "provider returned a malformed canonical block header")
        return header

    def _reconcile_recent(self, mapping: OnChainAssetMapping, next_block: int, initial_block: int):
        if self.reorg_lookback_blocks == 0 or next_block <= initial_block:
            return 0, None, 0
        first = max(initial_block, next_block - self.reorg_lookback_blocks)
        changed = 0
        earliest_changed = None
        detected_blocks = 0
        scope = f"contract:{mapping.contract_address.lower()}"
        for height in range(first, next_block):
            stored_hash = self.ingestion_store.get_block_hash(
                mapping.network_id, "alchemy", scope, height
            )
            if stored_hash is None:
                continue
            header = self._header(mapping, height)
            if stored_hash.lower() != header["hash"].lower():
                detected_blocks += 1
                count = self.ingestion_store.reconcile_block(
                    mapping.network_id, height, header["hash"].lower(),
                    provider="alchemy", scope=scope, expected_stored_hash=stored_hash,
                )
                changed += count
                if earliest_changed is None:
                    earliest_changed = height
        return changed, earliest_changed, detected_blocks

    @staticmethod
    def _receipt_rpc_params(receipt):
        parameters = getattr(receipt, "request_parameters", None)
        if not isinstance(parameters, dict):
            return None
        values = parameters.get("rpc_params")
        return values if isinstance(values, list) else None

    def _build_event_derivation_manifests(
        self, events, page, receipt_batch, headers, mapping, range_start, range_end,
    ):
        """Bind each EVM event to its exact encrypted log/header/finality receipts and mapping."""
        receipts = tuple(getattr(receipt_batch, "receipts", ()) or ())
        if not events:
            return ()
        has_encrypted_evidence = any(
            getattr(receipt, "evidence_object_id", None)
            or getattr(receipt, "evidence_encryption_key_id", None)
            for receipt in receipts
        )
        if not has_encrypted_evidence and self.event_manifest_signer is None:
            return ()
        if self.event_manifest_signer is None:
            raise ValueError("encrypted EVM evidence cannot be committed without an isolated event manifest signer")
        page_receipts = tuple(getattr(page, "response_receipts", ()) or ())

        def unique_receipt(candidates, label):
            matches = tuple(candidates)
            if len(matches) != 1:
                raise ValueError(f"EVM event provenance requires exactly one {label} receipt")
            return matches[0]

        log_receipt = unique_receipt((
            receipt for receipt in page_receipts
            if getattr(receipt, "method", None) == "eth_getLogs"
            and (params := self._receipt_rpc_params(receipt)) is not None
            and len(params) == 1 and isinstance(params[0], dict)
            and params[0].get("fromBlock") == hex(range_start)
            and params[0].get("toBlock") == hex(range_end)
            and str(params[0].get("address", "")).lower() == mapping.contract_address.lower()
            and params[0].get("topics") == [TRANSFER_EVENT_TOPIC]
        ), "exact eth_getLogs page")
        if mapping.network_id == "ethereum-mainnet":
            finality_match = lambda receipt: (
                getattr(receipt, "method", None) == "eth_getBlockByNumber"
                and self._receipt_rpc_params(receipt) == ["finalized", False]
            )
        else:
            finality_match = lambda receipt: (
                getattr(receipt, "method", None) == "eth_getFinalizedHeader"
                and self._receipt_rpc_params(receipt) == [-3]
            )
        finality_receipt = unique_receipt(
            (receipt for receipt in page_receipts if finality_match(receipt)),
            "exact finalized-checkpoint",
        )
        field_names = {
            "EVENT_PAYLOAD": ("from_address", "to_address", "amount_raw"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "event_index"),
        }
        manifests = []
        for event in events:
            header = headers.get(event.block_number)
            if not isinstance(header, dict):
                raise ValueError("EVM event has no independently fetched canonical block header")
            transaction_hashes = header.get("transaction_hashes")
            try:
                transaction_index = transaction_hashes.index(event.transaction_hash.lower())
            except (AttributeError, ValueError):
                raise ValueError("EVM event transaction is absent from its canonical block header") from None
            header_receipt = unique_receipt((
                receipt for receipt in receipts
                if getattr(receipt, "method", None) == "eth_getBlockByNumber"
                and self._receipt_rpc_params(receipt) == [hex(event.block_number), False]
            ), f"canonical header for block {event.block_number}")
            finality = event.finality_snapshot
            if (finality is None or getattr(page, "finality_reference", None) != finality.reference
                    or isinstance(getattr(page, "finalized_height", None), bool)
                    or not isinstance(getattr(page, "finalized_height", None), int)
                    or page.finalized_height < event.block_number):
                raise ValueError("EVM event page has no matching finalized checkpoint receipt/height")
            bindings = {
                "EVENT_PAYLOAD": ((log_receipt, event_record_locator(event)),),
                "CANONICAL_HEADER": ((header_receipt, {
                    "kind": "evm_block_header", "selector": {
                        "block_number": event.block_number,
                        "block_hash": event.block_hash.lower(),
                    },
                }),),
                "FINALITY": ((finality_receipt, {
                    "kind": "evm_finality_checkpoint", "selector": {
                        "network_id": event.network_id,
                        "status": finality.status,
                        "reference": finality.reference,
                        "finalized_height": page.finalized_height,
                    },
                }),),
                "TRANSACTION_IDENTITY": ((header_receipt, {
                    "kind": "evm_block_transaction_identity", "selector": {
                        "block_number": event.block_number,
                        "block_hash": event.block_hash.lower(),
                        "transaction_hash": event.transaction_hash.lower(),
                        "event_index": event.event_index,
                        "transaction_index": transaction_index,
                    },
                }),),
            }
            manifest = build_event_derivation_manifest(
                event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=mapping, field_names_by_group=field_names,
                receipt_bindings_by_group=bindings,
            )
            signed = self.event_manifest_signer.sign(manifest)
            if (not isinstance(signed, SignedEventManifest)
                    or signed.payload != manifest.canonical_bytes
                    or len(signed.signature) != 64):
                raise ValueError("isolated signer returned an invalid or mismatched signed event manifest")
            manifests.append(signed)
        return tuple(manifests)

    def _finalize_page_acceptances(self, summary: dict) -> None:
        self._check_worker_runtime_budget()
        result = self.mapping_store.engine.sign_pending_ingestion_pages(self.ingestion_store.raw_store)
        summary["page_acceptances_signed"] = result["signed"]
        summary["page_acceptances_pending"] = result["pending"]
        summary["page_acceptances_rejected"] = result["rejected"]

    @_capture_provider_run_receipts
    def run_once(self) -> dict:
        self._begin_worker_run()
        try:
            return self._finish_worker_summary(self._run_once())
        finally:
            self.ingestion_store.release_leases()

    def _run_once(self) -> dict:
        from itertools import chain
        mappings = chain.from_iterable(
            self.mapping_store.iter_verified_mappings(network_id)
            for network_id in EVM_NETWORKS
        )
        summary = {
            "mappings": 0, "blocks_scanned": 0, "events_inserted": 0,
            "duplicates": 0, "tombstoned": 0, "removed_logs_ignored": 0,
            "reorg_blocks_detected": 0, "reorg_events_tombstoned": 0,
            "checkpoints_advanced": 0,
        }
        summary.update({"page_acceptances_signed": 0, "page_acceptances_pending": 0,
                        "page_acceptances_rejected": 0})
        for mapping in mappings:
            drain_provider_run_receipts()  # isolate this contract from prior mapping failures
            self._validate_mapping(mapping)
            if mapping.mapping_id not in self.start_blocks:
                raise ValueError(f"no explicit start block configured for mapping {mapping.mapping_id}")
            summary["mappings"] += 1
            cursor_key = self._cursor_key(mapping)
            scope = f"contract:{mapping.contract_address.lower()}"
            self._active_scope_identity = (mapping.network_id, "alchemy", scope)
            self._ensure_worker_scope_lease(self._active_scope_identity)
            checkpoint = self.ingestion_store.get_checkpoint(cursor_key)
            initial_block = self.start_blocks[mapping.mapping_id]
            if checkpoint is None:
                next_block = initial_block
            else:
                if (not isinstance(checkpoint, dict)
                        or checkpoint.get("mapping_id") != mapping.mapping_id
                        or checkpoint.get("network_id") != mapping.network_id
                        or checkpoint.get("scope") != scope
                        or isinstance(checkpoint.get("next_block"), bool)
                        or not isinstance(checkpoint.get("next_block"), int)
                        or checkpoint.get("next_block") < initial_block):
                    raise ValueError("stored EVM checkpoint is malformed")
                next_block = checkpoint["next_block"]
            reorg_count, rewind_to, reorg_blocks = self._reconcile_recent(mapping, next_block, initial_block)
            summary["reorg_events_tombstoned"] += reorg_count
            summary["reorg_blocks_detected"] += reorg_blocks
            if rewind_to is not None:
                # Rewind the durable cursor before replaying the changed finalized range.
                # A crash here is safe: the next run repeats this bounded reconciliation.
                next_block = rewind_to
                rewind_checkpoint = {
                    "mapping_id": mapping.mapping_id, "network_id": mapping.network_id,
                    "scope": scope, "next_block": rewind_to, "reorg_rewind": True,
                }
                self.ingestion_store.commit_page(
                    cursor_key, rewind_checkpoint, (), expected_cursor=checkpoint,
                    scope_identity=(mapping.network_id, "alchemy", scope))
                checkpoint = rewind_checkpoint
            prefix = EVM_NETWORKS[mapping.network_id]["provider_prefix"]
            finalized_method = getattr(self.provider, f"fetch_{prefix}_finalized_height")
            logs_method = getattr(self.provider, f"fetch_{prefix}_erc20_transfer_logs")
            finalized_height = self._retry(finalized_method)
            if isinstance(finalized_height, bool) or not isinstance(finalized_height, int) or finalized_height < 0:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "provider finalized height is invalid")
            bounded_end = min(finalized_height, next_block + self.max_blocks_per_run - 1)
            if next_block > bounded_end:
                continue
            previous_header_hash = None
            previous_header_timestamp = None
            if next_block > initial_block:
                anchor_header = self._header(mapping, next_block - 1)
                previous_header_hash = anchor_header["hash"].lower()
                previous_header_timestamp = anchor_header["timestamp"]
            for range_start in range(next_block, bounded_end + 1, MAX_PROVIDER_BLOCK_SPAN):
                range_end = min(bounded_end, range_start + MAX_PROVIDER_BLOCK_SPAN - 1)
                page = self._retry(lambda: logs_method(
                    mapping.contract_address, range_start, range_end
                ))
                records = getattr(page, "records", None)
                expected_finality = (
                    "eth_getBlockByNumber:finalized"
                    if mapping.network_id == "ethereum-mainnet"
                    else "eth_getFinalizedHeader:verifiedValidatorNum=-3"
                )
                if (not isinstance(records, tuple)
                        or getattr(page, "provider", None) != "alchemy"
                        or getattr(page, "network_id", None) != mapping.network_id
                        or str(getattr(page, "scope", "")).lower() != mapping.contract_address.lower()
                        or getattr(page, "from_block", None) != range_start
                        or getattr(page, "to_block", None) != range_end
                        or isinstance(getattr(page, "finalized_height", None), bool)
                        or not isinstance(getattr(page, "finalized_height", None), int)
                        or page.finalized_height < range_end
                        or getattr(page, "finality_reference", None) != expected_finality):
                    raise ProviderTransportError("INVALID_PROVIDER_DATA", "provider log page is malformed or not finalized for the requested scope/range")
                headers = {
                    height: self._header(mapping, height)
                    for height in range(range_start, range_end + 1)
                }
                for height in range(range_start, range_end + 1):
                    header = headers[height]
                    if (previous_header_hash is not None
                            and header["parent_hash"].lower() != previous_header_hash):
                        raise ProviderTransportError(
                            "EVM_PARENT_HASH_MISMATCH",
                            "EVM finalized block parentHash does not match the preceding fetched block hash",
                        )
                    if previous_header_timestamp is not None:
                        invalid_time_order = (
                            header["timestamp"] <= previous_header_timestamp
                            if mapping.network_id == "ethereum-mainnet"
                            else header["timestamp"] < previous_header_timestamp
                        )
                        if invalid_time_order:
                            raise ProviderTransportError(
                                "EVM_BLOCK_TIMESTAMP_NOT_MONOTONIC",
                                "EVM finalized block timestamp is not monotonic relative to its parent",
                            )
                    previous_header_hash = header["hash"].lower()
                    previous_header_timestamp = header["timestamp"]
                normalized = []
                seen_log_positions = set()
                seen_removed_log_positions = set()
                observed = self.clock()
                if observed.tzinfo is None or observed.utcoffset() is None:
                    raise ValueError("worker clock must return a timezone-aware datetime")
                observed_at = observed.astimezone(timezone.utc).isoformat()
                for record in records:
                    if not isinstance(record, EvmTokenTransferLog):
                        raise ProviderTransportError("INVALID_PROVIDER_DATA", "provider log page contains a malformed record")
                    if (
                        not isinstance(record.network_id, str)
                        or not isinstance(record.contract_address, str)
                        or re.fullmatch(r"0x[0-9a-fA-F]{40}", record.contract_address) is None
                        or not isinstance(record.from_address, str)
                        or re.fullmatch(r"0x[0-9a-fA-F]{40}", record.from_address) is None
                        or not isinstance(record.to_address, str)
                        or re.fullmatch(r"0x[0-9a-fA-F]{40}", record.to_address) is None
                        or not _is_uint256_decimal(record.amount_raw)
                        or isinstance(record.block_number, bool)
                        or not isinstance(record.block_number, int)
                        or record.block_number < 0
                        or not isinstance(record.block_hash, str)
                        or re.fullmatch(r"0x[0-9a-fA-F]{64}", record.block_hash) is None
                        or not isinstance(record.transaction_hash, str)
                        or re.fullmatch(r"0x[0-9a-fA-F]{64}", record.transaction_hash) is None
                        or isinstance(record.log_index, bool)
                        or not isinstance(record.log_index, int)
                        or record.log_index < 0
                        or not isinstance(record.removed, bool)
                        or isinstance(record.transaction_index, bool)
                        or not isinstance(record.transaction_index, int)
                        or record.transaction_index < 0
                    ):
                        raise ProviderTransportError(
                            "INVALID_PROVIDER_DATA",
                            "provider EVM transfer log contains malformed identity, address, amount, index or flag fields",
                        )
                    if (record.network_id != mapping.network_id
                            or record.contract_address.lower() != mapping.contract_address.lower()
                            or not range_start <= record.block_number <= range_end):
                        raise ProviderTransportError("PROVIDER_SCOPE_MISMATCH", "provider log is outside the requested mapping/range")
                    header = headers[record.block_number]
                    if record.removed:
                        # A removed notification belongs to an old fork. Its
                        # transaction index/hash must not be checked against the
                        # replacement canonical header. Reconcile previously
                        # persisted identities from the canonical block journal;
                        # unknown old-fork identities are deliberately ignored.
                        if record.block_hash.lower() == header["hash"].lower():
                            raise ProviderTransportError(
                                "EVM_REMOVED_LOG_CANONICAL_HASH_MISMATCH",
                                "provider marked a log removed while reporting the current canonical block hash",
                            )
                        removed_position = (
                            record.block_number, record.block_hash.lower(), record.log_index,
                        )
                        if removed_position in seen_removed_log_positions:
                            raise ProviderTransportError(
                                "DUPLICATE_EVM_LOG_INDEX",
                                "provider returned duplicate removed-log positions for the same fork block",
                            )
                        seen_removed_log_positions.add(removed_position)
                        summary["removed_logs_ignored"] += 1
                        continue
                    transaction_index = record.transaction_index
                    if (isinstance(transaction_index, bool) or not isinstance(transaction_index, int)
                            or transaction_index < 0
                            or transaction_index >= len(header["transaction_hashes"])
                            or header["transaction_hashes"][transaction_index] != record.transaction_hash.lower()):
                        raise ProviderTransportError(
                            "EVM_TRANSACTION_INDEX_MISMATCH",
                            "EVM log transactionHash does not match the canonical block transaction at transactionIndex",
                        )
                    log_position = (record.block_number, record.log_index)
                    if log_position in seen_log_positions:
                        raise ProviderTransportError(
                            "DUPLICATE_EVM_LOG_INDEX",
                            "provider returned more than one log for the same block-global logIndex",
                        )
                    seen_log_positions.add(log_position)
                    header = headers[record.block_number]
                    block_time = datetime.fromtimestamp(header["timestamp"], timezone.utc).isoformat()
                    normalized.append(replace(
                        normalize_evm_transfer_log(
                            record, asset_id=mapping.asset_id, mapping_id=mapping.mapping_id,
                            expected_contract_address=mapping.contract_address,
                            canonical_block_hash=header["hash"], decimals=mapping.decimals,
                            block_time=block_time, observed_at=observed_at, scope=scope,
                        ),
                        finality_snapshot=OnChainFinalitySnapshot(
                            version=1, network_id=mapping.network_id, status="FINALIZED",
                            reference=page.finality_reference,
                        ),
                    ))
                next_cursor = {
                    "mapping_id": mapping.mapping_id,
                    "network_id": mapping.network_id,
                    "scope": scope,
                    "from_block": range_start,
                    "to_block": range_end,
                    "next_block": range_end + 1,
                    "finalized_height": finalized_height,
                    "finality_reference": page.finality_reference,
                }
                receipt_batch = drain_provider_run_receipts()
                event_manifests = self._build_event_derivation_manifests(
                    normalized, page, receipt_batch, headers, mapping, range_start, range_end,
                )
                committed = self.ingestion_store.commit_page(
                    cursor_key, next_cursor, normalized, allow_recanonicalized=True,
                    canonical_blocks=tuple({
                        "network_id": mapping.network_id, "provider": "alchemy", "scope": scope,
                        "block_number": height, "block_hash": header["hash"].lower(),
                        "block_time": datetime.fromtimestamp(header["timestamp"], timezone.utc).isoformat(),
                    } for height, header in headers.items()),
                    expected_cursor=checkpoint,
                    scope_identity=(mapping.network_id, "alchemy", scope),
                    provider_receipts=receipt_batch,
                    event_derivation_manifests=event_manifests,
                )
                checkpoint = next_cursor
                summary["events_inserted"] += committed["inserted"]
                summary["duplicates"] += committed["duplicates"]
                summary["tombstoned"] += committed["tombstoned"]
                summary["blocks_scanned"] += range_end - range_start + 1
                summary["checkpoints_advanced"] += 1
        self._finalize_page_acceptances(summary)
        return summary
