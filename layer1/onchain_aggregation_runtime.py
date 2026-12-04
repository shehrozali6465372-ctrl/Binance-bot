"""Fail-closed read-only runtime construction for eligibility-aware aggregation.

No mappings, thresholds, monitored scopes or provider authority are inferred here.
The runtime is opt-in and refuses to start unless the complete Module 9 database,
role, receipt and per-mapping threshold contracts are already satisfied.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from typing import Callable, Mapping, Optional

from .foundation import EligibilityDecision
from .onchain_aggregation import (
    MAX_AGGREGATION_SCRATCH_BYTES, OnChainTransferAggregator, TransferAggregationResult,
)

_THRESHOLD_ENV = "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON"
_SCRATCH_BYTES_ENV = "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES"
_MAX_CONFIG_BYTES = 64 * 1024


class _DuplicateMappingId(ValueError):
    pass


def _unique_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateMappingId(f"duplicate mapping ID in {_THRESHOLD_ENV}")
        result[key] = value
    return result


def load_minimum_amount_by_mapping(environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """Load exact, human-approved mapping thresholds without numeric coercion."""
    source = os.environ if environ is None else environ
    raw = source.get(_THRESHOLD_ENV, "")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{_THRESHOLD_ENV} must be explicitly configured")
    if len(raw.encode("utf-8")) > _MAX_CONFIG_BYTES:
        raise ValueError(f"{_THRESHOLD_ENV} exceeds the 64 KiB configuration limit")
    try:
        values = json.loads(raw, object_pairs_hook=_unique_object_pairs)
    except _DuplicateMappingId as exc:
        raise ValueError(f"{_THRESHOLD_ENV} must be a valid JSON object with unique mapping IDs") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{_THRESHOLD_ENV} must be valid JSON") from exc
    if not isinstance(values, dict) or not values:
        raise ValueError(f"{_THRESHOLD_ENV} must be a non-empty JSON object")
    normalized = {}
    for mapping_id, amount in values.items():
        if (not isinstance(mapping_id, str) or not mapping_id.strip()
                or mapping_id != mapping_id.strip()):
            raise ValueError(f"{_THRESHOLD_ENV} contains a blank or non-canonical mapping ID")
        if not isinstance(amount, str) or not amount.strip():
            raise ValueError(f"threshold for {mapping_id} must be an explicit decimal string")
        normalized[mapping_id] = amount.strip()
    return normalized


def load_max_scratch_bytes(environ: Optional[Mapping[str, str]] = None) -> int:
    """Load the owner-selected per-run scratch database byte ceiling."""
    source = os.environ if environ is None else environ
    raw = source.get(_SCRATCH_BYTES_ENV, "")
    if (not isinstance(raw, str) or not raw or raw != raw.strip()
            or not raw.isascii() or not raw.isdigit()):
        raise ValueError(f"{_SCRATCH_BYTES_ENV} must be an explicit canonical positive base-10 integer")
    value = int(raw)
    if str(value) != raw:
        raise ValueError(f"{_SCRATCH_BYTES_ENV} must use canonical base-10 integer notation")
    if not 1 <= value <= MAX_AGGREGATION_SCRATCH_BYTES:
        raise ValueError(
            f"{_SCRATCH_BYTES_ENV} must be between 1 and SQLite's maximum supported "
            f"scratch database size ({MAX_AGGREGATION_SCRATCH_BYTES} bytes)"
        )
    return value


def build_eligibility_aware_aggregation_builder(
    aggregator: OnChainTransferAggregator, ingestion_store,
) -> Callable[[Mapping[str, EligibilityDecision]], dict[str, TransferAggregationResult]]:
    """Return one bounded aggregation pass, partitioned by canonical asset ID."""
    if not callable(getattr(aggregator, "aggregate_store", None)):
        raise ValueError("a configured OnChainTransferAggregator is required")
    if ingestion_store is None:
        raise ValueError("a canonical ingestion store is required")

    def build(eligibility_by_asset):
        if not isinstance(eligibility_by_asset, Mapping) or not eligibility_by_asset:
            raise ValueError("a non-empty current eligibility snapshot is required")
        for asset_id, decision in eligibility_by_asset.items():
            if (not isinstance(asset_id, str) or not asset_id.startswith("coingecko:")
                    or not isinstance(decision, EligibilityDecision) or decision.asset_id != asset_id):
                raise ValueError("aggregation builder received an invalid current eligibility snapshot")
        result = aggregator.aggregate_store(ingestion_store, dict(eligibility_by_asset))
        if not isinstance(result, TransferAggregationResult):
            raise ValueError("on-chain aggregator must return a TransferAggregationResult")
        rollups = {}
        for rollup in result.assets:
            if rollup.asset_id not in eligibility_by_asset or rollup.asset_id in rollups:
                raise ValueError("aggregator returned a duplicate or ineligible canonical asset rollup")
            rollups[rollup.asset_id] = rollup
        summaries_by_asset = {}
        for summary in result.network_summaries:
            if summary.asset_id not in rollups:
                raise ValueError("aggregator returned a summary without its canonical asset rollup")
            summaries_by_asset.setdefault(summary.asset_id, []).append(summary)
        output = {}
        for asset_id, rollup in rollups.items():
            summaries = tuple(summaries_by_asset.get(asset_id, ()))
            if not summaries:
                raise ValueError("aggregator returned an asset rollup without network summaries")
            output[asset_id] = replace(result, assets=(rollup,), network_summaries=summaries)
        return output

    return build


@dataclass
class OnChainAggregationRuntime:
    builder: Callable[[Mapping[str, EligibilityDecision]], dict[str, TransferAggregationResult]]
    mapping_store: object
    ingestion_store: object

    def close(self) -> None:
        errors = []
        for store in (self.mapping_store, self.ingestion_store):
            close = getattr(store, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:  # pragma: no cover - cleanup boundary
                    errors.append(exc)
        if errors:
            raise RuntimeError("unable to close one or more on-chain aggregation stores") from None


def build_postgres_onchain_aggregation_runtime(
    environ: Optional[Mapping[str, str]] = None, *, persistence_backend: str,
) -> Optional[OnChainAggregationRuntime]:
    """Build a verified PostgreSQL aggregation runtime; performs no writes or provider calls."""
    source = os.environ if environ is None else environ
    enabled = str(source.get("ONCHAIN_AGGREGATION_ENABLED", "")).strip().lower()
    if enabled in {"", "false", "0", "no"}:
        return None
    if enabled != "true":
        raise ValueError("ONCHAIN_AGGREGATION_ENABLED must be explicitly true or false")
    if persistence_backend != "postgresql":
        raise ValueError("on-chain aggregation requires PERSISTENCE_BACKEND=postgresql")

    thresholds = load_minimum_amount_by_mapping(source)
    max_scratch_bytes = load_max_scratch_bytes(source)
    dsn = str(source.get("POSTGRES_DSN", "")).strip()
    from scripts.run_onchain_worker import (
        validate_runtime_dsn, validate_runtime_role_boundary,
    )
    validate_runtime_dsn(
        dsn,
        expected_database_name=source.get("ONCHAIN_EXPECTED_DATABASE_NAME", ""),
        expected_database_host=source.get("ONCHAIN_EXPECTED_DATABASE_HOST", ""),
    )

    from layer1.onchain import OnChainIntelligenceEngine
    from layer1.onchain_postgres import (
        PostgresOnChainIngestionStore, PostgresOnChainStore, verify_postgres_migrations,
    )
    from scripts.audit_onchain_postgres_roles import (
        audit_association_role_boundary, open_postgres_readonly,
    )

    verify_postgres_migrations(dsn)
    role_connection = open_postgres_readonly(dsn)
    try:
        validate_runtime_role_boundary(
            role_connection, source.get("ONCHAIN_MIGRATION_ROLE", ""),
            source.get("ONCHAIN_APPLICATION_ROLE", ""), audit_association_role_boundary,
        )
    finally:
        role_connection.close()

    engine = OnChainIntelligenceEngine.from_env()
    ingestion_store = None
    mapping_store = None
    try:
        ingestion_store = PostgresOnChainIngestionStore(dsn)
        mapping_store = PostgresOnChainStore(dsn, engine=engine, ingestion_store=ingestion_store)
        # This execution path is strictly read-only; make the DB enforce that boundary too.
        ingestion_store.conn.execute("SET default_transaction_read_only = on")
        mapping_store.conn.execute("SET default_transaction_read_only = on")
        aggregator = OnChainTransferAggregator(
            mapping_store, minimum_amount_by_mapping=thresholds,
            max_scratch_bytes=max_scratch_bytes,
        )
        builder = build_eligibility_aware_aggregation_builder(aggregator, ingestion_store)
        return OnChainAggregationRuntime(builder, mapping_store, ingestion_store)
    except Exception:
        if mapping_store is not None:
            mapping_store.close()
        if ingestion_store is not None:
            ingestion_store.close()
        raise
