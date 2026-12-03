"""Fail-closed aggregation of canonical on-chain transfer events.

Amounts are normalized only within the exact verified asset mapping and remain
segmented by network/mapping. Cross-network USD or quantity totals are never
summed: wrapped/bridged representations can double-count the same economic
movement and no price/oracle proof is available in this layer.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict
import json
import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Iterable, Mapping, Optional

from .foundation import BinanceListingEligibilityEngine, EligibilityDecision
from .onchain import NETWORK_PROVIDERS, OnChainAssetMapping, _parse_timestamp
from .onchain_ingestion import DEFAULT_ONCHAIN_READ_PAGE_SIZE, NormalizedTransferEvent
from .onchain_protocols import (
    OnChainIngestionStoreProtocol, OnChainMappingStoreProtocol,
    require_ingestion_store, require_mapping_store,
)


MAX_AGGREGATION_MAPPING_CACHE_ENTRIES = 128
AGGREGATION_SCRATCH_PAGE_SIZE = 4096
SQLITE_MAX_PAGE_COUNT = 2**32 - 2
MAX_AGGREGATION_SCRATCH_BYTES = AGGREGATION_SCRATCH_PAGE_SIZE * SQLITE_MAX_PAGE_COUNT


class AggregationScratchBudgetExceeded(RuntimeError):
    """Raised when aggregation scratch storage cannot remain within its configured cap."""


class AggregationScratchBudget:
    """One shared SQLite page budget for every temporary DB in one aggregation run."""

    def __init__(self, max_bytes: int):
        if (isinstance(max_bytes, bool) or not isinstance(max_bytes, int)
                or not 1 <= max_bytes <= MAX_AGGREGATION_SCRATCH_BYTES):
            raise ValueError(
                "max_scratch_bytes must be a positive integer within SQLite's 4096-byte-page limit"
            )
        self.max_bytes = max_bytes
        self._temporary_directory = tempfile.TemporaryDirectory(prefix="onchain-aggregation-run-")
        self.database_paths: list[str] = []

    def database_path(self, filename: str) -> str:
        if (not isinstance(filename, str) or not filename or os.path.basename(filename) != filename):
            raise ValueError("scratch database filename must be a plain filename")
        path = os.path.join(self._temporary_directory.name, filename)
        self.database_paths.append(path)
        return path

    def used_bytes(self) -> int:
        total = 0
        root = getattr(self._temporary_directory, "name", None)
        if root is None:
            return total
        for directory, _, filenames in os.walk(root):
            for filename in filenames:
                try:
                    total += os.path.getsize(os.path.join(directory, filename))
                except FileNotFoundError:
                    continue
        return total

    def register_connection(self, connection: sqlite3.Connection, path: str) -> None:
        self.prepare_write(connection, path)
        self.check()

    def prepare_write(self, connection: sqlite3.Connection, path: str) -> None:
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        current_pages = int(connection.execute("PRAGMA page_count").fetchone()[0])
        other_bytes = self.used_bytes() - (os.path.getsize(path) if os.path.exists(path) else 0)
        available = self.max_bytes - other_bytes
        maximum_pages = available // page_size
        if maximum_pages < current_pages or maximum_pages < 1:
            raise AggregationScratchBudgetExceeded(
                "Module 9 aggregation scratch-byte budget exhausted"
            )
        connection.execute(f"PRAGMA max_page_count = {maximum_pages}")
        actual_limit = int(connection.execute("PRAGMA max_page_count").fetchone()[0])
        if actual_limit < current_pages:
            raise AggregationScratchBudgetExceeded(
                "Module 9 aggregation scratch-byte budget exhausted"
            )

    def check(self) -> None:
        if self.used_bytes() > self.max_bytes:
            raise AggregationScratchBudgetExceeded(
                "Module 9 aggregation scratch-byte budget exhausted"
            )

    def handle_sqlite_error(self, error: sqlite3.Error) -> None:
        if "full" in str(error).lower() or "max_page_count" in str(error).lower():
            raise AggregationScratchBudgetExceeded(
                "Module 9 aggregation scratch storage exhausted; check the configured byte cap and filesystem free space"
            ) from error
        raise error

    def close(self) -> None:
        directory = getattr(self, "_temporary_directory", None)
        if directory is not None:
            directory.cleanup()
            self._temporary_directory = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


class AcceptedEventKeyIndex:
    """Disk-backed membership index for signed page event lineage.

    Page histories can grow for the lifetime of a monitored scope. Keeping every
    accepted event key in a Python set made aggregation memory grow with history;
    this temporary SQLite index bounds Python-side key retention and is deleted
    when aggregation completes or fails.
    """

    def __init__(self, *, scratch_budget: Optional[AggregationScratchBudget] = None):
        self._scratch_budget = scratch_budget
        self._temporary_directory = (
            None if scratch_budget is not None
            else tempfile.TemporaryDirectory(prefix="onchain-accepted-event-keys-")
        )
        self.database_path = (
            scratch_budget.database_path("accepted-event-keys.sqlite3")
            if scratch_budget is not None
            else os.path.join(self._temporary_directory.name, "accepted-event-keys.sqlite3")
        )
        self._connection = None
        try:
            self._connection = sqlite3.connect(self.database_path)
            self._connection.execute(f"PRAGMA page_size = {AGGREGATION_SCRATCH_PAGE_SIZE}")
            if scratch_budget is not None:
                scratch_budget.register_connection(self._connection, self.database_path)
            self._connection.execute("PRAGMA journal_mode=OFF")
            self._connection.execute("PRAGMA synchronous=OFF")
            self._connection.execute("PRAGMA temp_store=MEMORY")
            self._connection.execute(
                """CREATE TABLE accepted_event_keys (
                       event_id TEXT NOT NULL,
                       network_id TEXT NOT NULL,
                       provider TEXT NOT NULL,
                       scope TEXT NOT NULL,
                       PRIMARY KEY (event_id, network_id, provider, scope)
                   )"""
            )
            if self._scratch_budget is not None:
                self._scratch_budget.check()
        except Exception as exc:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            if self._temporary_directory is not None:
                self._temporary_directory.cleanup()
                self._temporary_directory = None
            if self._scratch_budget is not None and isinstance(exc, sqlite3.Error):
                self._scratch_budget.handle_sqlite_error(exc)
            raise

    def add_many(self, keys):
        rows = []
        for key in keys:
            if (not isinstance(key, (tuple, list)) or len(key) != 4
                    or any(not isinstance(part, str) or not part.strip() for part in key)):
                raise ValueError("accepted event key must contain four non-empty identity strings")
            rows.append(tuple(key))
        if rows:
            try:
                if self._scratch_budget is not None:
                    self._scratch_budget.prepare_write(self._connection, self.database_path)
                self._connection.executemany(
                    "INSERT OR IGNORE INTO accepted_event_keys VALUES (?, ?, ?, ?)", rows,
                )
                self._connection.commit()
                if self._scratch_budget is not None:
                    self._scratch_budget.check()
            except sqlite3.Error as exc:
                if self._scratch_budget is not None:
                    self._scratch_budget.handle_sqlite_error(exc)
                raise

    def contains(self, key) -> bool:
        if not isinstance(key, (tuple, list)) or len(key) != 4:
            return False
        row = self._connection.execute(
            """SELECT 1 FROM accepted_event_keys
               WHERE event_id=? AND network_id=? AND provider=? AND scope=?""",
            tuple(key),
        ).fetchone()
        return row is not None

    def close(self):
        connection = getattr(self, "_connection", None)
        if connection is not None:
            connection.close()
            self._connection = None
        directory = getattr(self, "_temporary_directory", None)
        if directory is not None:
            directory.cleanup()
            self._temporary_directory = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


class AggregationEventSpool:
    """Temporary SQLite spool for deduplicated aggregation input and rollups."""

    def __init__(self, *, scratch_budget: Optional[AggregationScratchBudget] = None):
        self._scratch_budget = scratch_budget
        self._temporary_directory = (
            None if scratch_budget is not None
            else tempfile.TemporaryDirectory(prefix="onchain-aggregation-spool-")
        )
        self.database_path = (
            scratch_budget.database_path("aggregation.sqlite3")
            if scratch_budget is not None
            else os.path.join(self._temporary_directory.name, "aggregation.sqlite3")
        )
        self.connection = None
        try:
            self.connection = sqlite3.connect(self.database_path)
            self.connection.execute(f"PRAGMA page_size = {AGGREGATION_SCRATCH_PAGE_SIZE}")
            if scratch_budget is not None:
                scratch_budget.register_connection(self.connection, self.database_path)
            self.connection.execute("PRAGMA journal_mode=OFF")
            self.connection.execute("PRAGMA synchronous=OFF")
            self.connection.execute("PRAGMA temp_store=MEMORY")
            self.connection.executescript("""
                CREATE TABLE events (
                    network_id TEXT NOT NULL, mapping_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL, fingerprint TEXT NOT NULL, event_json TEXT NOT NULL,
                    amount_raw TEXT NOT NULL, block_time_epoch REAL NOT NULL, block_time_iso TEXT NOT NULL,
                    block_hash TEXT NOT NULL, from_address TEXT, from_addresses_json TEXT NOT NULL,
                    from_addresses_complete INTEGER NOT NULL, to_address TEXT NOT NULL,
                    PRIMARY KEY(network_id, mapping_id, event_id)
                );
                CREATE INDEX events_group_order ON events(asset_id, network_id, mapping_id, event_id);
                CREATE TABLE group_addresses (
                    asset_id TEXT NOT NULL, network_id TEXT NOT NULL, mapping_id TEXT NOT NULL,
                    kind TEXT NOT NULL, address TEXT NOT NULL,
                    PRIMARY KEY(asset_id, network_id, mapping_id, kind, address)
                );
                CREATE TABLE group_block_hashes (
                    asset_id TEXT NOT NULL, network_id TEXT NOT NULL, mapping_id TEXT NOT NULL,
                    block_hash TEXT NOT NULL,
                    PRIMARY KEY(asset_id, network_id, mapping_id, block_hash)
                );
            """)
            if scratch_budget is not None:
                scratch_budget.check()
        except Exception as exc:
            if self.connection is not None:
                self.connection.close()
                self.connection = None
            if self._temporary_directory is not None:
                self._temporary_directory.cleanup()
                self._temporary_directory = None
            if scratch_budget is not None and isinstance(exc, sqlite3.Error):
                scratch_budget.handle_sqlite_error(exc)
            raise

    def add(self, event: NormalizedTransferEvent) -> bool:
        identity = (event.network_id, event.mapping_id, event.event_id)
        fingerprint = json.dumps(OnChainTransferAggregator._event_fingerprint(event), separators=(",", ":"))
        existing = self.connection.execute(
            "SELECT fingerprint FROM events WHERE network_id=? AND mapping_id=? AND event_id=?", identity,
        ).fetchone()
        if existing is not None:
            if existing[0] != fingerprint:
                raise ValueError("conflicting duplicate transfer event across monitored account scopes")
            return False
        event_data = {
            "event_id": event.event_id, "transaction_hash": event.transaction_hash,
            "block_number": event.block_number, "block_hash": event.block_hash,
            "event_index": event.event_index, "from_address": event.from_address,
            "from_addresses": list(event.from_addresses),
            "from_addresses_complete": event.from_addresses_complete,
            "to_address": event.to_address, "amount_raw": event.amount_raw,
            "decimals": event.decimals, "block_time": event.block_time,
        }
        block_time = _parse_timestamp(event.block_time)
        group = (event.asset_id, event.network_id, event.mapping_id)
        try:
            if self._scratch_budget is not None:
                self._scratch_budget.prepare_write(self.connection, self.database_path)
            self.connection.execute(
                """INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*identity, event.asset_id, fingerprint,
                 json.dumps(event_data, sort_keys=True, separators=(",", ":")),
                 event.amount_raw, block_time.timestamp(), block_time.isoformat(), event.block_hash,
                 event.from_address, json.dumps(list(event.from_addresses), separators=(",", ":")),
                 int(event.from_addresses_complete), event.to_address),
            )
            if event.from_addresses_complete:
                senders = event.from_addresses or ((event.from_address,) if event.from_address else ())
                self.connection.executemany(
                    "INSERT OR IGNORE INTO group_addresses VALUES (?, ?, ?, 'sender', ?)",
                    ((*group, address) for address in senders if address.strip()),
                )
            self.connection.execute(
                "INSERT OR IGNORE INTO group_addresses VALUES (?, ?, ?, 'receiver', ?)",
                (*group, event.to_address),
            )
            self.connection.execute(
                "INSERT OR IGNORE INTO group_block_hashes VALUES (?, ?, ?, ?)",
                (*group, event.block_hash),
            )
            if self._scratch_budget is not None:
                self.connection.commit()
                self._scratch_budget.check()
        except sqlite3.Error as exc:
            if self._scratch_budget is not None:
                self._scratch_budget.handle_sqlite_error(exc)
            raise
        return True

    def groups(self):
        return self.connection.execute(
            "SELECT DISTINCT asset_id, network_id, mapping_id FROM events ORDER BY asset_id, network_id, mapping_id"
        )

    def group_summary(self, group, mapping: OnChainAssetMapping, threshold: Decimal):
        asset_id, network_id, mapping_id = group
        rows = self.connection.execute(
            """SELECT event_json, amount_raw, block_time_epoch, block_time_iso
               FROM events WHERE asset_id=? AND network_id=? AND mapping_id=? ORDER BY event_id""",
            group,
        )
        transfer_count = 0
        total_raw = 0
        first_epoch = None
        last_epoch = None
        first_iso = last_iso = None
        digest = hashlib.sha256()
        def write_bytes(value: bytes):
            digest.update(value)
        def write_value(value):
            write_bytes(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        write_bytes(b'{"asset_id":')
        write_value(asset_id)
        write_bytes(b',"block_hashes":[')
        first = True
        for (block_hash,) in self.connection.execute(
            """SELECT block_hash FROM group_block_hashes
               WHERE asset_id=? AND network_id=? AND mapping_id=? ORDER BY block_hash""", group,
        ):
            if not first:
                write_bytes(b",")
            write_value(block_hash)
            first = False
        write_bytes(b'],"decimals":')
        write_value(mapping.decimals)
        write_bytes(b',"events":[')
        first = True
        for event_json, amount_raw, epoch, stamp in rows:
            if not first:
                write_bytes(b",")
            write_bytes(event_json.encode("utf-8"))
            first = False
            transfer_count += 1
            total_raw += int(amount_raw)
            if first_epoch is None or epoch < first_epoch:
                first_epoch, first_iso = epoch, stamp
            if last_epoch is None or epoch > last_epoch:
                last_epoch, last_iso = epoch, stamp
        write_bytes(b'],"first_block_time":')
        write_value(first_iso)
        write_bytes(b',"last_block_time":')
        write_value(last_iso)
        write_bytes(b',"mapping_id":')
        write_value(mapping_id)
        write_bytes(b',"minimum_amount":')
        write_value(format(threshold.normalize(), "f"))
        write_bytes(b',"network_id":')
        write_value(network_id)
        with localcontext() as context:
            context.prec = max(80, len(str(total_raw)) + mapping.decimals + 8)
            total = Decimal(total_raw).scaleb(-mapping.decimals)
        total_text = format(total.normalize(), "f")
        write_bytes(b',"total_amount":')
        write_value(total_text)
        write_bytes(b',"transfer_count":')
        write_value(transfer_count)
        write_bytes(b"}")
        summary_id = digest.hexdigest()
        sender_count = self.connection.execute(
            """SELECT count(*) FROM group_addresses
               WHERE asset_id=? AND network_id=? AND mapping_id=? AND kind='sender'""", group,
        ).fetchone()[0]
        receiver_count = self.connection.execute(
            """SELECT count(*) FROM group_addresses
               WHERE asset_id=? AND network_id=? AND mapping_id=? AND kind='receiver'""", group,
        ).fetchone()[0]
        return NetworkTransferSummary(
            summary_id=summary_id, asset_id=asset_id, binance_symbol=mapping.binance_symbol,
            network_id=network_id, mapping_id=mapping_id,
            representation=mapping.representation, decimals=mapping.decimals,
            transfer_count=transfer_count, total_amount=total_text,
            minimum_amount=format(threshold.normalize(), "f"), threshold_met=total >= threshold,
            unique_source_address_count=sender_count, unique_destination_address_count=receiver_count,
            first_block_time=first_iso, last_block_time=last_iso,
        )

    def close(self):
        connection = getattr(self, "connection", None)
        if connection is not None:
            connection.close()
            self.connection = None
        directory = getattr(self, "_temporary_directory", None)
        if directory is not None:
            directory.cleanup()
            self._temporary_directory = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


def iter_ingestion_pages(ingestion_store, *, page_size: int = DEFAULT_ONCHAIN_READ_PAGE_SIZE):
    """Yield durable page identities through bounded keyset reads."""
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
        raise ValueError("ingestion page read size must be a positive integer")
    after_page_id = None
    while True:
        page = ingestion_store.list_ingestion_pages(
            limit=page_size, after_page_id=after_page_id,
        )
        if not page:
            return
        next_after = page[-1][1]
        if next_after == after_page_id:
            raise RuntimeError("ingestion page keyset did not advance")
        yield from page
        after_page_id = next_after
        if len(page) < page_size:
            return


def iter_all_events(ingestion_store, *, canonical_only: bool = True,
                    page_size: int = 1):
    """Yield events one row at a time by default to bound variable-size payload memory.

    Each persisted event is part of an ingestion page whose complete material is
    capped at MAX_ONCHAIN_PAGE_MATERIAL_BYTES. A row-count batch of 100 could
    therefore retain roughly 100 times that payload ceiling before object overhead.
    Callers may explicitly opt into larger batches when their event-size profile is
    independently constrained; production aggregation uses this safe default.
    """
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
        raise ValueError("event read page size must be a positive integer")
    after = None
    while True:
        page = ingestion_store.list_all_events_page(
            canonical_only=canonical_only, limit=page_size, after=after,
        )
        if not page:
            return
        next_after = ingestion_store.event_page_cursor(page[-1])
        if next_after == after:
            raise RuntimeError("canonical event keyset did not advance")
        yield from page
        after = next_after
        if len(page) < page_size:
            return


@dataclass(frozen=True)
class NetworkTransferSummary:
    summary_id: str
    asset_id: str
    binance_symbol: str
    network_id: str
    mapping_id: str
    representation: str
    decimals: int
    transfer_count: int
    total_amount: str
    minimum_amount: str
    threshold_met: bool
    unique_source_address_count: int
    unique_destination_address_count: int
    first_block_time: str
    last_block_time: str


@dataclass(frozen=True)
class AssetTransferRollup:
    asset_id: str
    binance_symbol: str
    network_count: int
    observation_count: int
    network_summaries: tuple[NetworkTransferSummary, ...]


@dataclass(frozen=True)
class TransferAggregationResult:
    generated_at: str
    assets: tuple[AssetTransferRollup, ...]
    network_summaries: tuple[NetworkTransferSummary, ...]
    deduplicated_events: int
    rejected_events: int
    rejection_counts: tuple[tuple[str, int], ...]
    # Deliberately absent: summing token units or USD value across networks is unsafe.
    cross_network_total_amount: Optional[str] = None

    @property
    def qualifying_network_summaries(self) -> tuple[NetworkTransferSummary, ...]:
        return tuple(row for row in self.network_summaries if row.threshold_met)

    @property
    def qualifying_assets(self) -> tuple[AssetTransferRollup, ...]:
        qualified = {row.asset_id for row in self.qualifying_network_summaries}
        return tuple(row for row in self.assets if row.asset_id in qualified)


class OnChainTransferAggregator:
    """Aggregate canonical transfer evidence after current Binance Spot gating.

    A positive threshold is mandatory for every verified mapping. It is an
    explicit human-unit amount for that mapping, not an inferred whale cutoff.
    """

    def __init__(
        self,
        mapping_store: OnChainMappingStoreProtocol,
        *,
        minimum_amount_by_mapping: Mapping[str, str | int | Decimal],
        eligibility_max_age_seconds: int = 300,
        identity_proof_max_age_seconds: int = 900,
        max_scratch_bytes: Optional[int] = None,
    ):
        require_mapping_store(mapping_store)
        if (isinstance(eligibility_max_age_seconds, bool)
                or not isinstance(eligibility_max_age_seconds, int)
                or eligibility_max_age_seconds <= 0
                or isinstance(identity_proof_max_age_seconds, bool)
                or not isinstance(identity_proof_max_age_seconds, int)
                or identity_proof_max_age_seconds <= 0):
            raise ValueError("eligibility freshness limits must be positive integer seconds")
        if not isinstance(minimum_amount_by_mapping, Mapping) or not minimum_amount_by_mapping:
            raise ValueError("explicit positive minimum amounts are required for every verified mapping")
        thresholds: dict[str, Decimal] = {}
        for mapping_id, value in minimum_amount_by_mapping.items():
            if not isinstance(mapping_id, str) or not mapping_id.strip():
                raise ValueError("threshold mapping IDs must be non-empty strings")
            try:
                threshold_text = str(value)
                if len(threshold_text) > 256:
                    raise ValueError("threshold representation is too long")
                amount = Decimal(threshold_text)
            except (InvalidOperation, ValueError):
                raise ValueError(f"threshold for {mapping_id} must be a decimal amount") from None
            if not amount.is_finite() or amount <= 0:
                raise ValueError(f"threshold for {mapping_id} must be a positive finite decimal")
            # Summary serialization uses fixed-point formatting. Bound the
            # effective scale/magnitude so a tiny exponent or huge integer
            # cannot expand one configured threshold into unbounded output.
            _, digits, exponent = amount.as_tuple()
            significant_digits = list(digits)
            while len(significant_digits) > 1 and significant_digits[-1] == 0:
                significant_digits.pop()
                exponent += 1
            adjusted_exponent = len(significant_digits) + exponent - 1
            if exponent < -36 or adjusted_exponent > 255:
                raise ValueError(
                    f"threshold for {mapping_id} must be a bounded decimal amount "
                    "(at most 256 integer digits and 36 fractional places)"
                )
            thresholds[mapping_id] = amount
        verified_threshold_ids: set[str] = set()
        verified_count = 0
        for mapping in mapping_store.iter_verified_mappings():
            verified_count += 1
            if mapping.mapping_id not in thresholds:
                raise ValueError(
                    "threshold configuration must exactly cover verified mappings: "
                    f"unknown={mapping.mapping_id}"
                )
            verified_threshold_ids.add(mapping.mapping_id)
        if not verified_count:
            raise ValueError("at least one verified asset mapping is required before aggregation")
        missing_thresholds = thresholds.keys() - verified_threshold_ids
        if missing_thresholds:
            raise ValueError(
                "threshold configuration must exactly cover verified mappings: "
                "missing=" + ",".join(sorted(missing_thresholds))
            )
        self.mapping_store = mapping_store
        self.minimum_amount_by_mapping = thresholds
        self._ingestion_store: Optional[OnChainIngestionStoreProtocol] = None
        self.eligibility_max_age_seconds = eligibility_max_age_seconds
        self.identity_proof_max_age_seconds = identity_proof_max_age_seconds
        if max_scratch_bytes is not None and (
                isinstance(max_scratch_bytes, bool) or not isinstance(max_scratch_bytes, int)
                or max_scratch_bytes < 1):
            raise ValueError("max_scratch_bytes must be a positive integer when configured")
        self.max_scratch_bytes = max_scratch_bytes

    @staticmethod
    def _now(value: Optional[datetime]) -> datetime:
        current = value or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("aggregation clock must be timezone-aware")
        return current.astimezone(timezone.utc)

    def _eligibility_error(
        self, mapping: OnChainAssetMapping,
        decisions: Mapping[str, EligibilityDecision], now: datetime,
    ) -> Optional[str]:
        decision = decisions.get(mapping.asset_id)
        if not isinstance(decision, EligibilityDecision) or decision.status != "ELIGIBLE":
            return "BINANCE_SPOT_ELIGIBILITY_REQUIRED"
        if (decision.asset_id != mapping.asset_id or decision.symbol != mapping.binance_symbol
                or decision.source != BinanceListingEligibilityEngine.SOURCE
                or decision.identity_proof_status != "VERIFIED"
                or decision.identity_proof_source != "coingecko_coin_tickers"
                or not isinstance(decision.identity_proof_data_hash, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", decision.identity_proof_data_hash) is None
                or not isinstance(decision.eligible_pairs, tuple) or not decision.eligible_pairs
                or any(not isinstance(pair, str) or not pair.isalnum() or pair != pair.upper()
                       or not pair.startswith(mapping.binance_symbol)
                       or len(pair) <= len(mapping.binance_symbol)
                       for pair in decision.eligible_pairs)):
            return "BINANCE_SPOT_ELIGIBILITY_PROOF_INVALID"
        try:
            decision_time = _parse_timestamp(decision.verified_at)
            proof_verified = _parse_timestamp(decision.identity_proof_verified_at)
            proof_source = _parse_timestamp(decision.identity_proof_source_timestamp)
        except (TypeError, ValueError):
            return "BINANCE_SPOT_ELIGIBILITY_PROOF_INVALID"
        if ((now - decision_time).total_seconds() < -300
                or (now - decision_time).total_seconds() > self.eligibility_max_age_seconds
                or (now - proof_verified).total_seconds() < -300
                or (now - proof_verified).total_seconds() > self.identity_proof_max_age_seconds
                or (now - proof_source).total_seconds() < -300
                or (now - proof_source).total_seconds() > self.identity_proof_max_age_seconds):
            return "BINANCE_SPOT_ELIGIBILITY_STALE"
        observation = self.mapping_store.get_latest_accepted_observation(mapping.mapping_id)
        if observation is None:
            return "ONCHAIN_MAPPING_LACKS_ACCEPTED_SPOT_PROOF"
        stored = self.mapping_store.get_observation(observation.observation_id)
        if stored is None or stored[1].status != "ACCEPTED":
            return "ONCHAIN_MAPPING_LACKS_ACCEPTED_SPOT_PROOF"
        from .onchain import OnChainObservationProvenance
        validation_receipt = stored[1]
        provenance = OnChainObservationProvenance(
            validation_receipt.provenance_cursor_key,
            validation_receipt.provenance_page_id,
            validation_receipt.provenance_observation_id,
        )
        validated = self.mapping_store.engine.validate(
            decision, mapping, observation, now=now.isoformat(),
            ingestion_store=getattr(self.mapping_store, "ingestion_store", None),
            provenance=provenance,
        )
        if validated.status != "ACCEPTED":
            return validated.reason_code
        return None

    @staticmethod
    def _event_fingerprint(event: NormalizedTransferEvent) -> tuple:
        # scope and observed_at differ when the same transfer is discovered from
        # multiple monitored accounts. All economic/canonical identity must match.
        return (
            event.event_id, event.network_id, event.asset_id, event.mapping_id,
            event.transaction_hash, event.block_number, event.block_hash,
            event.event_index, event.from_address, event.to_address,
            event.amount_raw, event.decimals, event.block_time,
            tuple(event.from_addresses), event.from_addresses_complete,
            event.canonical_status,
        )

    def bind_ingestion_store(self, ingestion_store: OnChainIngestionStoreProtocol) -> None:
        """Bind the canonical block journal required to verify each event's hash."""
        require_ingestion_store(ingestion_store)
        self._ingestion_store = ingestion_store

    def aggregate(
        self,
        events: Iterable[NormalizedTransferEvent],
        eligibility_by_asset: Mapping[str, EligibilityDecision],
        *,
        now: Optional[datetime] = None,
        scratch_budget: Optional[AggregationScratchBudget] = None,
    ) -> TransferAggregationResult:
        current = self._now(now)
        if self._ingestion_store is None:
            raise ValueError("canonical ingestion store must be bound before aggregation")
        if not isinstance(eligibility_by_asset, Mapping):
            raise ValueError("current Binance eligibility decisions must be supplied by canonical asset ID")
        mapping_cache: OrderedDict[str, OnChainAssetMapping] = OrderedDict()
        eligibility_cache: OrderedDict[str, Optional[str]] = OrderedDict()
        spool = AggregationEventSpool(scratch_budget=scratch_budget)
        deduplicated = 0
        rejected: dict[str, int] = {}

        def reject(reason: str):
            rejected[reason] = rejected.get(reason, 0) + 1

        try:
            for event in events:
                if not isinstance(event, NormalizedTransferEvent):
                    raise ValueError("aggregation input contains a non-normalized event")
                if event.canonical_status != "CANONICAL":
                    reject("NON_CANONICAL_EVENT")
                    continue
                mapping = mapping_cache.get(event.mapping_id)
                if mapping is None:
                    mapping = self.mapping_store.get_verified_mapping(event.mapping_id)
                    if mapping is None:
                        raise ValueError(f"event references an unknown or unverified mapping: {event.mapping_id}")
                    mapping_cache[event.mapping_id] = mapping
                    if len(mapping_cache) > MAX_AGGREGATION_MAPPING_CACHE_ENTRIES:
                        mapping_cache.popitem(last=False)
                else:
                    mapping_cache.move_to_end(event.mapping_id)
                if (event.asset_id != mapping.asset_id or event.network_id != mapping.network_id
                        or event.decimals != mapping.decimals):
                    raise ValueError("event asset/network/decimal metadata conflicts with its verified mapping")
                if (event.provider not in NETWORK_PROVIDERS.get(event.network_id, frozenset())
                        or not isinstance(event.scope, str) or not event.scope.strip()
                        or not isinstance(event.event_id, str) or not event.event_id.strip()
                        or not isinstance(event.transaction_hash, str)
                        or not isinstance(event.to_address, str) or not event.to_address.strip()
                        or (event.from_address is not None and (not isinstance(event.from_address, str)
                            or not event.from_address.strip()))
                        or not isinstance(event.from_addresses_complete, bool)
                        or not isinstance(event.from_addresses, (tuple, list))
                        or any(not isinstance(address, str) or not address.strip()
                               for address in event.from_addresses)):
                    raise ValueError("event provider, stable identity or transfer account evidence is invalid")
                identity_patterns = {
                    "bitcoin-mainnet": (r"[0-9a-fA-F]{64}", r"[0-9a-fA-F]{64}", r"[0-9a-fA-F]{64}:\d+"),
                    "ethereum-mainnet": (r"0x[0-9a-fA-F]{64}", r"0x[0-9a-fA-F]{64}", r"0x[0-9a-fA-F]{64}:\d+"),
                    "bnb-smart-chain-mainnet": (r"0x[0-9a-fA-F]{64}", r"0x[0-9a-fA-F]{64}", r"0x[0-9a-fA-F]{64}:\d+"),
                    "solana-mainnet": (r"[1-9A-HJ-NP-Za-km-z]{64,90}", r"[1-9A-HJ-NP-Za-km-z]{32,44}", r"[1-9A-HJ-NP-Za-km-z]{64,90}:(?:outer:\d+|inner:\d+:\d+)"),
                    "xrpl-mainnet": (r"[0-9a-fA-F]{64}", r"[0-9a-fA-F]{64}", r"[0-9a-fA-F]{64}"),
                }
                tx_pattern, block_pattern, event_pattern = identity_patterns[event.network_id]
                if (re.fullmatch(tx_pattern, event.transaction_hash) is None
                        or re.fullmatch(block_pattern, event.block_hash) is None
                        or re.fullmatch(event_pattern, event.event_id) is None):
                    raise ValueError("event transaction, block or event identity does not match its network format")
                if event.network_id == "xrpl-mainnet" and event.event_id.lower() != event.transaction_hash.lower():
                    raise ValueError("XRPL Payment event identity must equal its transaction hash")
                if event.network_id in {"bitcoin-mainnet", "ethereum-mainnet", "bnb-smart-chain-mainnet"}:
                    if event.event_id.rsplit(":", 1)[0].lower() != event.transaction_hash.lower():
                        raise ValueError("transaction-scoped event identity does not match transaction hash")
                    if event.event_index != int(event.event_id.rsplit(":", 1)[1]):
                        raise ValueError("event index does not match the stable transaction event identity")
                if event.network_id == "solana-mainnet":
                    if event.event_id.split(":", 1)[0] != event.transaction_hash:
                        raise ValueError("Solana instruction event identity does not match transaction signature")
                    if event.event_index is not None:
                        raise ValueError("Solana instruction event index must remain null; trace coordinates are encoded in event_id")
                if (not isinstance(event.amount_raw, str) or len(event.amount_raw) > 256
                        or re.fullmatch(r"[0-9]+", event.amount_raw) is None
                        or int(event.amount_raw) <= 0
                        or isinstance(event.decimals, bool) or not isinstance(event.decimals, int)
                        or not 0 <= event.decimals <= 36
                        or isinstance(event.block_number, bool) or not isinstance(event.block_number, int)
                        or event.block_number < 0
                        or (event.event_index is not None and (isinstance(event.event_index, bool)
                            or not isinstance(event.event_index, int) or event.event_index < 0))):
                    raise ValueError("event amount must be a positive integer base-unit string with valid decimals")
                try:
                    block_time = _parse_timestamp(event.block_time)
                    observed_at = _parse_timestamp(event.observed_at)
                except (TypeError, ValueError):
                    raise ValueError("event timestamps must be timezone-aware ISO-8601") from None
                freshness = self.mapping_store.engine.freshness_limits_seconds.get(event.network_id)
                if freshness is None:
                    reject("NETWORK_FRESHNESS_POLICY_MISSING")
                    continue
                age = (current - block_time).total_seconds()
                if age < -300:
                    reject("EVENT_FROM_FUTURE")
                    continue
                if age > freshness:
                    reject("EVENT_STALE")
                    continue
                if (observed_at - current).total_seconds() > 300:
                    reject("EVENT_OBSERVATION_FROM_FUTURE")
                    continue
                persisted_event = self._ingestion_store.get_event(
                    event.event_id, event.network_id, event.provider, event.scope)
                if persisted_event is None:
                    reject("EVENT_NOT_PERSISTED")
                    continue
                if persisted_event != event:
                    raise ValueError("aggregation event payload differs from its persisted canonical record")
                journaled_hash = self._ingestion_store.get_block_hash(
                    event.network_id, event.provider, event.scope, event.block_number)
                if journaled_hash is None:
                    reject("CANONICAL_BLOCK_EVIDENCE_MISSING")
                    continue
                if journaled_hash.lower() != event.block_hash.lower():
                    reject("CANONICAL_BLOCK_HASH_MISMATCH")
                    continue
                if mapping.mapping_id not in eligibility_cache:
                    eligibility_cache[mapping.mapping_id] = self._eligibility_error(
                        mapping, eligibility_by_asset, current)
                    if len(eligibility_cache) > MAX_AGGREGATION_MAPPING_CACHE_ENTRIES:
                        eligibility_cache.popitem(last=False)
                else:
                    eligibility_cache.move_to_end(mapping.mapping_id)
                eligibility_error = eligibility_cache[mapping.mapping_id]
                if eligibility_error:
                    reject(eligibility_error)
                    continue
                if not spool.add(event):
                    deduplicated += 1

        except Exception:
            spool.close()
            raise
        summaries: list[NetworkTransferSummary] = []
        try:
            for group in spool.groups():
                group = tuple(group)
                mapping = self.mapping_store.get_verified_mapping(group[2])
                if mapping is None:
                    raise ValueError("aggregation mapping disappeared or became unverified before summary emission")
                summaries.append(spool.group_summary(
                    group, mapping, self.minimum_amount_by_mapping[group[2]],
                ))
        finally:
            spool.close()

        by_asset: dict[str, list[NetworkTransferSummary]] = {}
        for summary in summaries:
            by_asset.setdefault(summary.asset_id, []).append(summary)
        assets = tuple(
            AssetTransferRollup(
                asset_id=asset_id, binance_symbol=rows[0].binance_symbol,
                network_count=len({row.network_id for row in rows}),
                observation_count=sum(row.transfer_count for row in rows),
                network_summaries=tuple(rows),
            )
            for asset_id, rows in sorted(by_asset.items())
        )
        return TransferAggregationResult(
            generated_at=current.isoformat(), assets=assets, network_summaries=tuple(summaries),
            deduplicated_events=deduplicated, rejected_events=sum(rejected.values()),
            rejection_counts=tuple(sorted(rejected.items())),
            cross_network_total_amount=None,
        )

    def aggregate_store(
        self,
        ingestion_store: OnChainIngestionStoreProtocol,
        eligibility_by_asset: Mapping[str, EligibilityDecision],
        *,
        now: Optional[datetime] = None,
    ) -> TransferAggregationResult:
        require_ingestion_store(ingestion_store)
        if (not callable(getattr(ingestion_store, "list_all_events_page", None))
                or not callable(getattr(ingestion_store, "event_page_cursor", None))):
            raise ValueError("bounded canonical event keyset reader is required before aggregation")
        acceptance_verifier = getattr(self.mapping_store.engine, "verify_ingestion_page_acceptance", None)
        if not callable(acceptance_verifier):
            raise ValueError("trusted ingestion page acceptance verifier is required before aggregation")

        scratch_budget_context = (
            AggregationScratchBudget(self.max_scratch_bytes)
            if self.max_scratch_bytes is not None else None
        )
        if scratch_budget_context is not None:
            scratch_budget_context.__enter__()
        try:
            with AcceptedEventKeyIndex(scratch_budget=scratch_budget_context) as accepted_event_keys:
                for cursor_key, page_id in iter_ingestion_pages(ingestion_store):
                    if not acceptance_verifier(ingestion_store, cursor_key, page_id):
                        continue
                    material = ingestion_store.get_page_acceptance_material(cursor_key, page_id)
                    page_material = material.get("page_material")
                    page_events = page_material.get("events") if isinstance(page_material, dict) else None
                    if not isinstance(page_events, list):
                        raise ValueError("verified ingestion page acceptance has malformed event lineage")
                    accepted_event_keys.add_many(
                        (page_event["event_id"], page_event["network_id"],
                         page_event["provider"], page_event["scope"])
                        for page_event in page_events
                        if isinstance(page_event, dict)
                    )
                    if any(not isinstance(page_event, dict) for page_event in page_events):
                        raise ValueError("verified ingestion page acceptance has malformed event identity")

                def verified_events():
                    for event in iter_all_events(ingestion_store, canonical_only=True):
                        event_key = (event.event_id, event.network_id, event.provider, event.scope)
                        if not accepted_event_keys.contains(event_key):
                            raise ValueError("canonical event lacks a valid signed ingestion page acceptance")
                        yield event

                self._ingestion_store = ingestion_store
                return self.aggregate(
                    verified_events(), eligibility_by_asset, now=now,
                    scratch_budget=scratch_budget_context,
                )
        finally:
            if scratch_budget_context is not None:
                scratch_budget_context.close()
