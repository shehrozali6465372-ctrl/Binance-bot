"""Bounded, restart-safe Bitcoin address-history ingestion.

This worker is deliberately address-seeded: it is not a network-wide whale
feed. Bitcoin confirmation policy is supplied explicitly by the caller.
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
from .onchain_ingestion import OnChainFinalitySnapshot, normalize_bitcoin_transaction_outputs
from .onchain_providers import (
    BitcoinAddressTransaction, ProviderTransportError, retry_provider_operation,
    _is_valid_bitcoin_mainnet_address,
    _capture_provider_run_receipts, drain_provider_run_receipts,
    include_provider_receipts_in_current_scope,
)
from .onchain_evm_store import OnChainIngestionStoreAdapter, OnChainMappingStoreAdapter
from .onchain_worker_budget import OnChainWorkerBudgetMixin
from .onchain_protocols import (
    OnChainIngestionStoreProtocol, OnChainMappingStoreProtocol,
    require_ingestion_store, require_mapping_store,
)


_RETRYABLE = {"TIMEOUT", "NETWORK_ERROR", "RATE_LIMITED"}


class BitcoinAddressIngestionWorker(OnChainWorkerBudgetMixin):
    def __init__(
        self, provider, mapping_store: OnChainMappingStoreProtocol,
        ingestion_store: OnChainIngestionStoreProtocol, *,
        monitored_addresses: dict[str, tuple[str, ...]],
        start_blocks: dict[str, int],
        minimum_confirmations: int,
        max_blocks_per_run: int,
        page_size: int,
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
        if not isinstance(monitored_addresses, dict) or not monitored_addresses:
            raise ValueError("explicit monitored address seeds are required")
        if not isinstance(start_blocks, dict) or not start_blocks:
            raise ValueError("explicit start block per verified mapping is required")
        if isinstance(minimum_confirmations, bool) or not isinstance(minimum_confirmations, int) or minimum_confirmations < 1:
            raise ValueError("minimum_confirmations must be explicitly configured as a positive integer")
        if isinstance(max_blocks_per_run, bool) or not isinstance(max_blocks_per_run, int) or not 1 <= max_blocks_per_run <= 1000:
            raise ValueError("max_blocks_per_run must be between 1 and 1000")
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")
        if isinstance(reorg_lookback_blocks, bool) or not isinstance(reorg_lookback_blocks, int) or reorg_lookback_blocks < 0:
            raise ValueError("reorg_lookback_blocks must be a non-negative integer")
        if isinstance(retry_attempts, bool) or not isinstance(retry_attempts, int) or not 1 <= retry_attempts <= 5:
            raise ValueError("retry_attempts must be between 1 and 5")
        for mapping_id, addresses in monitored_addresses.items():
            if (not isinstance(mapping_id, str) or not mapping_id.strip()
                    or not isinstance(addresses, (tuple, list)) or not addresses
                    or any(not _is_valid_bitcoin_mainnet_address(a) for a in addresses)
                    or len(set(addresses)) != len(addresses)):
                raise ValueError("each mapping requires unique, checksum-valid Bitcoin mainnet address seeds")
        for mapping_id, height in start_blocks.items():
            if not isinstance(mapping_id, str) or not mapping_id.strip() or isinstance(height, bool) or not isinstance(height, int) or height < 0:
                raise ValueError("start block mapping IDs and heights are invalid")
        if set(monitored_addresses) != set(start_blocks):
            raise ValueError("monitored address seeds and explicit start blocks must cover the same mapping IDs")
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
        self.monitored_addresses = {key: tuple(value) for key, value in monitored_addresses.items()}
        self.start_blocks = dict(start_blocks)
        self.minimum_confirmations = minimum_confirmations
        self.max_blocks_per_run, self.page_size = max_blocks_per_run, page_size
        self.reorg_lookback_blocks, self.retry_attempts = reorg_lookback_blocks, retry_attempts
        if event_manifest_signer is not None and not callable(getattr(event_manifest_signer, "sign", None)):
            raise ValueError("event manifest signer must expose a sign(manifest) client")
        self.event_manifest_signer = event_manifest_signer
        self.sleep, self.clock = sleep, clock

    def _retry(self, operation):
        return self._retry_with_worker_budget(operation)

    @staticmethod
    def _validate_mapping(mapping: OnChainAssetMapping):
        if (mapping.network_id != "bitcoin-mainnet" or mapping.network_family != "UTXO"
                or mapping.chain_id != "bitcoin-mainnet" or mapping.mapping_status != "VERIFIED"
                or mapping.representation != "NATIVE" or mapping.contract_address is not None
                or mapping.token_standard is not None or mapping.decimals != 8):
            raise ValueError("Bitcoin worker requires a verified native BTC asset mapping")

    @staticmethod
    def _cursor_key(address: str) -> str:
        return f"alchemy:bitcoin-mainnet:address:{address}"

    def _header(self, height: int) -> dict:
        header = self._retry(lambda: self.provider.fetch_bitcoin_block_header(height))
        if (not isinstance(header, dict) or isinstance(header.get("number"), bool)
                or header.get("number") != height
                or not isinstance(header.get("hash"), str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", header["hash"]) is None
                or (height == 0 and header.get("previous_block_hash") is not None)
                or (height > 0 and (not isinstance(header.get("previous_block_hash"), str)
                    or re.fullmatch(r"[0-9a-f]{64}", header["previous_block_hash"]) is None))
                or isinstance(header.get("timestamp"), bool)
                or not isinstance(header.get("timestamp"), int)
                or not 1 <= header["timestamp"] <= 0xFFFFFFFF):
            raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin provider returned a malformed canonical block header")
        return header

    def _reconcile(self, address: str, next_block: int, initial_block: int):
        if self.reorg_lookback_blocks == 0 or next_block <= initial_block:
            return 0, None, 0
        scope = f"address:{address}"
        first = max(initial_block, next_block - self.reorg_lookback_blocks)
        tombstoned = detected = 0
        earliest = None
        for height in range(first, next_block):
            stored = self.ingestion_store.get_block_hash("bitcoin-mainnet", "alchemy", scope, height)
            if stored is None:
                continue
            header = self._header(height)
            if stored.lower() != header["hash"].lower():
                detected += 1
                tombstoned += self.ingestion_store.reconcile_block(
                    "bitcoin-mainnet", height, header["hash"].lower(), provider="alchemy", scope=scope,
                    expected_stored_hash=stored)
                if earliest is None:
                    earliest = height
        return tombstoned, earliest, detected

    @staticmethod
    def _receipt_rpc_params(receipt):
        parameters = getattr(receipt, "request_parameters", None)
        if not isinstance(parameters, dict):
            return None
        values = parameters.get("rpc_params")
        return values if isinstance(values, list) else None

    def _build_event_derivation_manifests(
        self, events, page, receipt_batch, mapping, address, range_start, range_end, tip,
    ):
        """Bind each Bitcoin output to its tx detail, address history, headers and confirmation tip."""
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
            raise ValueError("encrypted Bitcoin evidence cannot be committed without an isolated event manifest signer")

        def unique_receipt(candidates, label):
            matches = tuple(candidates)
            if len(matches) != 1:
                raise ValueError(f"Bitcoin event provenance requires exactly one {label} receipt")
            return matches[0]

        page_receipts = tuple(getattr(page, "response_receipts", ()) or ())
        address_receipt = unique_receipt((
            receipt for receipt in page_receipts
            if getattr(receipt, "method", None) == "GET api/v2/address"
            and isinstance(getattr(receipt, "request_parameters", None), dict)
            and receipt.request_parameters.get("address") == address
            and isinstance(receipt.request_parameters.get("query"), dict)
            and receipt.request_parameters["query"].get("page") == getattr(page, "page_number", None)
            and receipt.request_parameters["query"].get("from") == range_start
            and receipt.request_parameters["query"].get("to") == range_end
            and receipt.request_parameters["query"].get("details") == "txs"
        ), "exact monitored-address history page")
        tip_receipt = unique_receipt((
            receipt for receipt in receipts
            if getattr(receipt, "method", None) == "getblockcount"
            and self._receipt_rpc_params(receipt) == []
        ), "Bitcoin tip-height")
        if isinstance(tip, bool) or not isinstance(tip, int) or tip <= 0:
            raise ValueError("Bitcoin event provenance requires the exact positive captured tip height")
        field_names = {
            "EVENT_PAYLOAD": ("from_addresses", "from_addresses_complete", "to_address", "amount_raw", "event_index"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "event_index"),
        }
        history_records = tuple(getattr(page, "records", ()) or ())
        manifests = []
        for event in events:
            history_matches = tuple(
                record for record in history_records
                if getattr(record, "txid", "").lower() == event.transaction_hash.lower()
                and getattr(record, "block_height", None) == event.block_number
                and str(getattr(record, "block_hash", "")).lower() == event.block_hash.lower()
            )
            if len(history_matches) != 1:
                raise ValueError("Bitcoin event is not uniquely bound to its exact address-history transaction")
            history = history_matches[0]
            confirmations = history.confirmations
            if (isinstance(confirmations, bool) or not isinstance(confirmations, int)
                    or confirmations < self.minimum_confirmations
                    or tip - event.block_number + 1 < self.minimum_confirmations):
                raise ValueError("Bitcoin event confirmation evidence is below the configured threshold")
            detail_receipt = unique_receipt((
                receipt for receipt in receipts
                if getattr(receipt, "method", None) == "GET api/v2/tx"
                and isinstance(getattr(receipt, "request_parameters", None), dict)
                and receipt.request_parameters.get("txid", "").lower() == event.transaction_hash.lower()
                and receipt.request_parameters.get("query") == {"spending": "false"}
            ), f"transaction detail for {event.transaction_hash}")
            block_hash_receipt = unique_receipt((
                receipt for receipt in receipts
                if getattr(receipt, "method", None) == "getblockhash"
                and self._receipt_rpc_params(receipt) == [event.block_number]
            ), f"canonical block hash at height {event.block_number}")
            block_header_receipt = unique_receipt((
                receipt for receipt in receipts
                if getattr(receipt, "method", None) == "getblockheader"
                and (params := self._receipt_rpc_params(receipt)) is not None
                and len(params) == 2 and str(params[0]).lower() == event.block_hash.lower()
                and params[1] is True
            ), f"canonical block header at height {event.block_number}")
            if event.finality_snapshot is None or event.finality_snapshot.reference != (
                f"confirmations-policy:min={self.minimum_confirmations}"
            ):
                raise ValueError("Bitcoin event finality snapshot does not match the active confirmation policy")
            bindings = {
                "EVENT_PAYLOAD": ((detail_receipt, event_record_locator(event)),),
                "CANONICAL_HEADER": (
                    (block_hash_receipt, {"kind": "bitcoin_block_hash", "selector": {
                        "height": event.block_number, "block_hash": event.block_hash.lower(),
                    }}),
                    (block_header_receipt, {"kind": "bitcoin_block_header", "selector": {
                        "height": event.block_number, "block_hash": event.block_hash.lower(),
                    }}),
                ),
                "FINALITY": ((tip_receipt, {"kind": "bitcoin_confirmation_tip", "selector": {
                    "network_id": "bitcoin-mainnet", "status": "CONFIRMED",
                    "tip_height": tip, "minimum_confirmations": self.minimum_confirmations,
                }}),),
                "TRANSACTION_IDENTITY": ((address_receipt, {
                    "kind": "bitcoin_address_history_transaction", "selector": {
                        "address": address, "txid": event.transaction_hash.lower(),
                        "block_height": event.block_number, "block_hash": event.block_hash.lower(),
                        "confirmations": confirmations,
                    },
                }),),
            }
            manifest = build_event_derivation_manifest(
                event, parser_id="bitcoin-utxo-output", parser_version="1.0.0",
                mapping_record=mapping, field_names_by_group=field_names,
                receipt_bindings_by_group=bindings,
            )
            signed = self.event_manifest_signer.sign(manifest)
            if (not isinstance(signed, SignedEventManifest)
                    or signed.payload != manifest.canonical_bytes
                    or len(signed.signature) != 64):
                raise ValueError("isolated signer returned an invalid or mismatched Bitcoin event manifest")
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
        mappings = self.mapping_store.iter_verified_mappings("bitcoin-mainnet")
        summary = {"mappings": 0, "addresses": 0, "blocks_scanned": 0,
                   "events_inserted": 0, "transactions_skipped_orphaned": 0,
                   "duplicates": 0, "tombstoned": 0,
                   "reorg_blocks_detected": 0, "reorg_events_tombstoned": 0,
                   "pages_committed": 0, "checkpoints_advanced": 0}
        summary.update({"page_acceptances_signed": 0, "page_acceptances_pending": 0,
                        "page_acceptances_rejected": 0})
        for mapping in mappings:
            drain_provider_run_receipts()  # discard any uncommitted evidence from a prior mapping
            self._validate_mapping(mapping)
            if mapping.mapping_id not in self.start_blocks or mapping.mapping_id not in self.monitored_addresses:
                raise ValueError(f"verified Bitcoin mapping {mapping.mapping_id} has no explicit seed/start block")
            summary["mappings"] += 1
            discovery_scope = ("bitcoin-mainnet", "alchemy", "network:discovery:tip")
            self._active_scope_identity = discovery_scope
            self._ensure_worker_scope_lease(discovery_scope, monitored_scope=False)
            tip = self._retry(self.provider.fetch_bitcoin_tip_height)
            tip_receipts = drain_provider_run_receipts()
            if isinstance(tip, bool) or not isinstance(tip, int) or tip <= 0:
                raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin tip height is invalid")
            # A transaction at height H has tip-H+1 confirmations.
            safe_height = tip - self.minimum_confirmations + 1
            self.ingestion_store.release_scope_lease(discovery_scope)
            self._active_scope_identity = None
            for address in self.monitored_addresses[mapping.mapping_id]:
                drain_provider_run_receipts()  # isolate the next address scope
                include_provider_receipts_in_current_scope(tip_receipts)
                summary["addresses"] += 1
                cursor_key, scope = self._cursor_key(address), f"address:{address}"
                self._active_scope_identity = ("bitcoin-mainnet", "alchemy", scope)
                self._ensure_worker_scope_lease(self._active_scope_identity)
                initial = self.start_blocks[mapping.mapping_id]
                cursor = self.ingestion_store.get_checkpoint(cursor_key)
                if cursor is None:
                    next_block = initial
                    page_number = 1
                    range_start = range_end = None
                else:
                    if (not isinstance(cursor, dict)
                            or cursor.get("mapping_id") != mapping.mapping_id
                            or cursor.get("network_id") != "bitcoin-mainnet"
                            or cursor.get("address") != address
                            or isinstance(cursor.get("minimum_confirmations"), bool)
                            or not isinstance(cursor.get("minimum_confirmations"), int)
                            or cursor.get("minimum_confirmations") != self.minimum_confirmations
                            or isinstance(cursor.get("next_block"), bool)
                            or not isinstance(cursor.get("next_block"), int)
                            or cursor.get("next_block") < initial
                            or isinstance(cursor.get("observed_tip_height"), bool)
                            or not isinstance(cursor.get("observed_tip_height"), int)
                            or cursor.get("observed_tip_height") <= 0
                            or isinstance(cursor.get("total_pages"), bool)
                            or not isinstance(cursor.get("total_pages"), int)
                            or cursor.get("total_pages") < 0):
                        raise ValueError("stored Bitcoin checkpoint is malformed")
                    next_block = cursor["next_block"]
                    range_start, range_end = cursor.get("from_block"), cursor.get("to_block")
                    page_number = cursor.get("page", 1)
                    total_pages = cursor.get("total_pages")
                    if range_start is None:
                        if (range_end is not None or page_number != 1
                                or isinstance(page_number, bool)
                                or not isinstance(page_number, int)):
                            raise ValueError("stored Bitcoin page checkpoint is malformed")
                    elif (
                        isinstance(range_start, bool) or not isinstance(range_start, int)
                        or isinstance(range_end, bool) or not isinstance(range_end, int)
                        or not initial <= range_start <= next_block <= range_end
                        or range_end - range_start + 1 > self.max_blocks_per_run
                        or isinstance(page_number, bool) or not isinstance(page_number, int)
                        or page_number < 2
                        or isinstance(total_pages, bool) or not isinstance(total_pages, int)
                        or total_pages < page_number
                    ):
                        raise ValueError("stored Bitcoin page checkpoint is malformed")
                reorg_tombstones, rewind, reorg_blocks = self._reconcile(address, next_block, initial)
                summary["reorg_events_tombstoned"] += reorg_tombstones
                summary["reorg_blocks_detected"] += reorg_blocks
                if rewind is not None:
                    next_block, range_start, range_end, page_number = rewind, None, None, 1
                    rewind_cursor = {
                        "mapping_id": mapping.mapping_id, "network_id": "bitcoin-mainnet",
                        "address": address, "next_block": rewind,
                        "minimum_confirmations": self.minimum_confirmations,
                        "observed_tip_height": tip, "total_pages": 0,
                        "reorg_rewind": True,
                    }
                    self.ingestion_store.commit_page(
                        cursor_key, rewind_cursor, (), expected_cursor=cursor,
                        scope_identity=("bitcoin-mainnet", "alchemy", scope))
                    cursor = rewind_cursor
                if range_start is None:
                    if next_block > safe_height:
                        continue
                    range_start = next_block
                    range_end = min(safe_height, range_start + self.max_blocks_per_run - 1)
                    page_number = 1
                # A resumed fixed range may have been selected under an older,
                # higher tip. Do not continue its page offset or persist headers
                # until the current tip again satisfies the confirmation policy.
                if range_end > safe_height:
                    continue
                headers = {height: self._header(height) for height in range(range_start, range_end + 1)}
                previous_header_hash = None
                if range_start > 0:
                    # The configured scan start is not itself a canonical trust
                    # anchor: bind its parent to the independently fetched prior
                    # header on first ingestion as well as on resumed ranges.
                    previous_header_hash = self._header(range_start - 1)["hash"].lower()
                for height in range(range_start, range_end + 1):
                    header = headers[height]
                    if (previous_header_hash is not None
                            and header["previous_block_hash"] != previous_header_hash):
                        raise ProviderTransportError(
                            "BITCOIN_PARENT_HASH_MISMATCH",
                            "Bitcoin block previousblockhash does not match the preceding fetched block hash",
                        )
                    previous_header_hash = header["hash"].lower()
                # A page-level restart may resume inside a range that itself was
                # reorganized. Reconcile its already-journaled headers before
                # trusting the saved page number; if any changed, replay page 1.
                active_range_changed = False
                for height, header in headers.items():
                    prior_hash = self.ingestion_store.get_block_hash(
                        "bitcoin-mainnet", "alchemy", scope, height)
                    if prior_hash is not None and prior_hash.lower() != header["hash"].lower():
                        summary["reorg_blocks_detected"] += 1
                        summary["reorg_events_tombstoned"] += self.ingestion_store.reconcile_block(
                            "bitcoin-mainnet", height, header["hash"].lower(),
                            provider="alchemy", scope=scope, expected_stored_hash=prior_hash)
                        active_range_changed = True
                if active_range_changed:
                    page_number = 1
                expected_total_pages = cursor.get("total_pages") if (
                    cursor is not None and range_start is not None and page_number > 1
                    and not active_range_changed
                ) else None
                page = self._retry(lambda: self.provider.fetch_bitcoin_address_transactions(
                    address, page_number, self.page_size, range_start, range_end))
                # Fixed block bounds prevent new-tip pagination drift. If the
                # provider's page count nevertheless changes (reindexing), do
                # not continue from a stale offset: restart this fixed range.
                if (expected_total_pages is not None
                        and getattr(page, "total_pages", None) != expected_total_pages):
                    page_number = 1
                    page = self._retry(lambda: self.provider.fetch_bitcoin_address_transactions(
                        address, page_number, self.page_size, range_start, range_end))
                records = getattr(page, "records", None)
                total_pages = getattr(page, "total_pages", None)
                if (not isinstance(records, tuple) or getattr(page, "provider", None) != "alchemy"
                        or getattr(page, "network_id", None) != "bitcoin-mainnet"
                        or getattr(page, "scope", None) != address
                        or getattr(page, "page_number", None) != page_number
                        or isinstance(total_pages, bool) or not isinstance(total_pages, int)
                        or total_pages < 0 or page_number > max(total_pages, 1)
                        or (total_pages == 0 and bool(records))
                        or (getattr(page, "next_cursor", None) is not None) != (page_number < total_pages)
                        or (page_number < total_pages and getattr(page, "next_cursor", None) != page_number + 1)):
                    raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin address-history page is malformed or outside the requested address/page scope")
                if len(records) > self.page_size:
                    raise ProviderTransportError(
                        "PAGE_LIMIT_EXCEEDED",
                        "Bitcoin provider returned more transactions than the configured page size",
                    )
                normalized = []
                observed = self.clock()
                if observed.tzinfo is None or observed.utcoffset() is None:
                    raise ValueError("worker clock must return a timezone-aware datetime")
                observed_at = observed.astimezone(timezone.utc).isoformat()
                for record in records:
                    if not isinstance(record, BitcoinAddressTransaction):
                        raise ProviderTransportError("INVALID_PROVIDER_DATA", "Bitcoin address-history page contains a malformed transaction")
                    if record.finality == "ORPHANED":
                        summary["transactions_skipped_orphaned"] += 1
                        continue
                    if (
                        record.finality != "CONFIRMED"
                        or not isinstance(record.txid, str)
                        or re.fullmatch(r"[0-9a-fA-F]{64}", record.txid) is None
                        or isinstance(record.block_height, bool)
                        or not isinstance(record.block_height, int)
                        or record.block_height <= 0
                        or not isinstance(record.block_hash, str)
                        or re.fullmatch(r"[0-9a-fA-F]{64}", record.block_hash) is None
                        or isinstance(record.block_time, bool)
                        or not isinstance(record.block_time, int)
                        or record.block_time <= 0
                        or isinstance(record.confirmations, bool)
                        or not isinstance(record.confirmations, int)
                    ):
                        raise ProviderTransportError(
                            "INVALID_PROVIDER_DATA",
                            "confirmed Bitcoin address-history record has malformed transaction/block identity",
                        )
                    if (not range_start <= record.block_height <= range_end
                            or record.confirmations < self.minimum_confirmations):
                        raise ProviderTransportError("BITCOIN_CONFIRMATIONS_INSUFFICIENT", "Bitcoin page contains a transaction outside the fixed range or below the configured confirmation threshold")
                    header = headers[record.block_height]
                    if record.block_hash.lower() != header["hash"].lower():
                        raise ProviderTransportError(
                            "BITCOIN_BLOCK_HASH_MISMATCH",
                            "Bitcoin address-history blockHash does not match the independently fetched canonical header",
                        )
                    if record.block_time != header["timestamp"]:
                        raise ProviderTransportError(
                            "BITCOIN_BLOCK_TIME_MISMATCH",
                            "Bitcoin address-history blockTime does not match the independently fetched canonical header",
                        )
                    detail = self._retry(lambda txid=record.txid: self.provider.fetch_bitcoin_transaction(txid))
                    block_time = datetime.fromtimestamp(header["timestamp"], timezone.utc).isoformat()
                    normalized.extend(
                        replace(event, finality_snapshot=OnChainFinalitySnapshot(
                            version=1, network_id="bitcoin-mainnet", status="CONFIRMED",
                            reference=f"confirmations-policy:min={self.minimum_confirmations}",
                        ))
                        for event in normalize_bitcoin_transaction_outputs(
                            record, detail, asset_id=mapping.asset_id, mapping_id=mapping.mapping_id,
                            monitored_address=address, canonical_block_hash=header["hash"],
                            block_time=block_time, observed_at=observed_at,
                            minimum_confirmations=self.minimum_confirmations)
                    )
                has_more = page_number < total_pages
                next_cursor = {
                    "mapping_id": mapping.mapping_id, "network_id": "bitcoin-mainnet",
                    "address": address,
                    "from_block": range_start if has_more else None,
                    "to_block": range_end if has_more else None,
                    "page": page_number + 1 if has_more else 1,
                    "total_pages": total_pages, "next_block": range_start if has_more else range_end + 1,
                    "minimum_confirmations": self.minimum_confirmations,
                    "observed_tip_height": tip,
                }
                blocks = tuple({
                    "network_id": "bitcoin-mainnet", "provider": "alchemy", "scope": scope,
                    "block_number": height, "block_hash": header["hash"].lower(),
                    "block_time": datetime.fromtimestamp(header["timestamp"], timezone.utc).isoformat(),
                } for height, header in headers.items())
                receipt_batch = drain_provider_run_receipts()
                event_manifests = self._build_event_derivation_manifests(
                    normalized, page, receipt_batch, mapping, address,
                    range_start, range_end, tip,
                )
                committed = self.ingestion_store.commit_page(
                    cursor_key, next_cursor, normalized, allow_recanonicalized=True,
                    canonical_blocks=blocks, expected_cursor=cursor,
                    scope_identity=("bitcoin-mainnet", "alchemy", scope),
                    provider_receipts=receipt_batch,
                    event_derivation_manifests=event_manifests)
                cursor = next_cursor
                summary["events_inserted"] += committed["inserted"]
                summary["duplicates"] += committed["duplicates"]
                summary["tombstoned"] += committed["tombstoned"]
                summary["blocks_scanned"] += len(headers)
                summary["pages_committed"] += 1
                summary["checkpoints_advanced"] += 1
        self._finalize_page_acceptances(summary)
        return summary
