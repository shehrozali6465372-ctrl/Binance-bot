#!/usr/bin/env python3
"""One-shot, fail-closed Module 9 worker entrypoint.

This command does not migrate schemas, enable publishers, or select monitored
accounts implicitly. A deployment must explicitly enable the worker and supply
its chain seeds, workload limits, freshness policy, lease duration and secure
PostgreSQL DSN. Run one chain per dedicated worker process.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from uuid import uuid4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_PROVIDER_TIMEOUT_SECONDS = 10  # Alchemy/XRPL read-only adapters' current constructor default.
_MAX_CONFIG_BYTES = 64 * 1024


class _DuplicateWorkerConfigKey(ValueError):
    pass


def _unique_worker_config_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateWorkerConfigKey("duplicate JSON object key in ONCHAIN_WORKER_CONFIG_JSON")
        result[key] = value
    return result


_ALCHEMY_METHODS_BY_CHAIN = {
    "evm": ("eth_chainId", "eth_getBlockByNumber", "alchemy_getAssetTransfers",
            "eth_getLogs", "eth_getFinalizedHeader"),
    "bitcoin": ("getblockcount", "getblockhash", "getblockheader",
                "GET api/v2/tx", "GET api/v2/address"),
    "solana": ("getGenesisHash", "getSlot", "getBlock", "getBlocks",
               "getTransactionsForAddress"),
}
_ALCHEMY_ALL_METHODS = tuple(sorted({
    method for methods in _ALCHEMY_METHODS_BY_CHAIN.values() for method in methods
}))
_REQUIRED_NETWORKS_BY_CHAIN = {
    "evm": frozenset({"ethereum-mainnet", "bnb-smart-chain-mainnet"}),
    "bitcoin": frozenset({"bitcoin-mainnet"}),
    "solana": frozenset({"solana-mainnet"}),
    "xrpl": frozenset({"xrpl-mainnet"}),
}
_SUPPORTED_ONCHAIN_NETWORKS = frozenset().union(*_REQUIRED_NETWORKS_BY_CHAIN.values())
_REQUIRED_CHAIN_FIELDS = {
    "evm": ("start_blocks", "max_blocks_per_run", "reorg_lookback_blocks", "retry_attempts"),
    "bitcoin": ("monitored_addresses", "start_blocks", "minimum_confirmations",
                "max_blocks_per_run", "page_size", "reorg_lookback_blocks", "retry_attempts"),
    "solana": ("monitored_addresses", "start_slots", "max_slots_per_run", "page_size",
               "reorg_lookback_slots", "retry_attempts"),
    "xrpl": ("monitored_accounts", "start_ledgers", "max_ledgers_per_run", "page_size",
             "max_pages_per_run", "reorg_lookback_ledgers", "retry_attempts"),
}


def _require_integer_range(value, *, name: str, minimum: int, maximum: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or (maximum is not None and value > maximum):
        bound = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
        raise ValueError(f"{name} must be an integer {bound}")


def _validate_chain_limits(chain: str, selected: dict) -> None:
    """Reject malformed chain-specific bounds before any DB or provider setup."""
    common_retry = selected.get("retry_attempts")
    _require_integer_range(common_retry, name="retry_attempts", minimum=1, maximum=5)
    if chain == "evm":
        _require_integer_range(selected.get("max_blocks_per_run"), name="max_blocks_per_run", minimum=1, maximum=1000)
        _require_integer_range(selected.get("reorg_lookback_blocks"), name="reorg_lookback_blocks", minimum=0)
        starts = selected.get("start_blocks")
        if not isinstance(starts, dict) or not starts:
            raise ValueError("start_blocks must explicitly map verified mapping IDs to non-negative heights")
        for mapping_id, height in starts.items():
            if not isinstance(mapping_id, str) or not mapping_id.strip():
                raise ValueError("start_blocks mapping IDs must be non-empty strings")
            _require_integer_range(height, name="start_blocks heights", minimum=0)
        return

    seeds_key = "monitored_accounts" if chain == "xrpl" else "monitored_addresses"
    starts_key = {"bitcoin": "start_blocks", "solana": "start_slots", "xrpl": "start_ledgers"}[chain]
    seeds, starts = selected.get(seeds_key), selected.get(starts_key)
    if not isinstance(seeds, dict) or not seeds or not isinstance(starts, dict) or not starts:
        raise ValueError(f"{seeds_key} and {starts_key} must be explicit non-empty mapping objects")
    if set(seeds) != set(starts):
        raise ValueError(f"{seeds_key} and {starts_key} must cover the same mapping IDs")
    for mapping_id, items in seeds.items():
        if not isinstance(mapping_id, str) or not mapping_id.strip() or not isinstance(items, (list, tuple)) or not items:
            raise ValueError(f"every {seeds_key} mapping must contain a non-empty seed list")
        if any(not isinstance(item, str) or not item.strip() for item in items) or len(set(items)) != len(items):
            raise ValueError(f"every {seeds_key} mapping must contain unique non-empty string seeds")
    for mapping_id, position in starts.items():
        if not isinstance(mapping_id, str) or not mapping_id.strip():
            raise ValueError(f"{starts_key} mapping IDs must be non-empty strings")
        _require_integer_range(position, name=f"{starts_key} positions", minimum=1 if chain == "xrpl" else 0,
                               maximum=0xFFFFFFFF if chain == "xrpl" else None)

    if chain == "bitcoin":
        _require_integer_range(selected.get("minimum_confirmations"), name="minimum_confirmations", minimum=1)
        _require_integer_range(selected.get("max_blocks_per_run"), name="max_blocks_per_run", minimum=1, maximum=1000)
        _require_integer_range(selected.get("page_size"), name="page_size", minimum=1, maximum=1000)
        _require_integer_range(selected.get("reorg_lookback_blocks"), name="reorg_lookback_blocks", minimum=0)
    elif chain == "solana":
        _require_integer_range(selected.get("max_slots_per_run"), name="max_slots_per_run", minimum=1, maximum=1000)
        _require_integer_range(selected.get("page_size"), name="page_size", minimum=1, maximum=100)
        _require_integer_range(selected.get("reorg_lookback_slots"), name="reorg_lookback_slots", minimum=0, maximum=10000)
    else:
        _require_integer_range(selected.get("max_ledgers_per_run"), name="max_ledgers_per_run", minimum=1, maximum=100)
        _require_integer_range(selected.get("page_size"), name="page_size", minimum=1, maximum=1000)
        _require_integer_range(selected.get("max_pages_per_run"), name="max_pages_per_run", minimum=1, maximum=20)
        _require_integer_range(selected.get("reorg_lookback_ledgers"), name="reorg_lookback_ledgers", minimum=0, maximum=1000)


def load_worker_config(environ: dict[str, str], chain: str) -> dict:
    """Validate the explicit, non-secret workload configuration without I/O."""
    if chain not in _REQUIRED_CHAIN_FIELDS:
        raise ValueError("chain must be one of evm, bitcoin, solana or xrpl")
    if str(environ.get("ONCHAIN_WORKER_ENABLED", "")).strip().lower() != "true":
        raise ValueError("ONCHAIN_WORKER_ENABLED must be explicitly set to true")
    raw = environ.get("ONCHAIN_WORKER_CONFIG_JSON", "")
    if not isinstance(raw, str):
        raise ValueError("ONCHAIN_WORKER_CONFIG_JSON is required")
    if len(raw.encode("utf-8")) > _MAX_CONFIG_BYTES:
        raise ValueError("ONCHAIN_WORKER_CONFIG_JSON exceeds the 64 KiB configuration limit")
    if not raw.strip():
        raise ValueError("ONCHAIN_WORKER_CONFIG_JSON is required")
    try:
        config = json.loads(raw, object_pairs_hook=_unique_worker_config_pairs)
    except _DuplicateWorkerConfigKey as exc:
        raise ValueError(str(exc)) from None
    except (TypeError, ValueError) as exc:
        raise ValueError("ONCHAIN_WORKER_CONFIG_JSON must be valid JSON") from exc
    if not isinstance(config, dict):
        raise ValueError("worker configuration must be a JSON object")
    ttl = config.get("lease_seconds")
    if (isinstance(ttl, bool) or not isinstance(ttl, (int, float))
            or not math.isfinite(ttl) or ttl <= _PROVIDER_TIMEOUT_SECONDS):
        raise ValueError(
            "lease_seconds must be explicitly configured above the provider's 10-second request timeout"
        )
    freshness = config.get("freshness_limits_seconds")
    max_scopes = config.get("max_scopes_per_run")
    max_requests = config.get("max_provider_requests_per_run")
    max_runtime = config.get("max_runtime_seconds")
    if isinstance(max_scopes, bool) or not isinstance(max_scopes, int) or max_scopes < 1:
        raise ValueError("max_scopes_per_run must be an explicit positive integer")
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
        raise ValueError("max_provider_requests_per_run must be an explicit positive integer")
    if (isinstance(max_runtime, bool) or not isinstance(max_runtime, (int, float))
            or not math.isfinite(max_runtime) or max_runtime <= _PROVIDER_TIMEOUT_SECONDS):
        raise ValueError("max_runtime_seconds must be explicitly configured above the provider's 10-second request timeout")
    if not isinstance(freshness, dict) or not freshness:
        raise ValueError("freshness_limits_seconds must be explicitly configured")
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in freshness.values()):
        raise ValueError("freshness limits must be positive integer seconds")
    required_networks = _REQUIRED_NETWORKS_BY_CHAIN[chain]
    unsupported_networks = set(freshness) - _SUPPORTED_ONCHAIN_NETWORKS
    if unsupported_networks:
        raise ValueError("freshness_limits_seconds contains unsupported network IDs")
    if not required_networks.issubset(freshness):
        raise ValueError("freshness_limits_seconds must cover every selected worker network")
    confirmations = config.get("minimum_confirmations_by_network", {})
    if not isinstance(confirmations, dict):
        raise ValueError("minimum_confirmations_by_network must be a JSON object")
    chains = config.get("chains")
    if not isinstance(chains, dict) or not isinstance(chains.get(chain), dict):
        raise ValueError(f"chains.{chain} must contain an explicit chain configuration")
    selected = chains[chain]
    missing = [name for name in _REQUIRED_CHAIN_FIELDS[chain] if name not in selected]
    if missing:
        raise ValueError("chain configuration is missing required fields: " + ", ".join(missing))
    _validate_chain_limits(chain, selected)
    alchemy_quota = None
    if chain != "xrpl":
        alchemy_quota = config.get("alchemy_quota")
        if not isinstance(alchemy_quota, dict):
            raise ValueError("alchemy_quota must explicitly configure the shared account CU bucket")
        bucket_id = alchemy_quota.get("bucket_id")
        rate = alchemy_quota.get("cu_per_second")
        costs = alchemy_quota.get("method_costs")
        if not isinstance(bucket_id, str) or not bucket_id.strip() or len(bucket_id) > 128:
            raise ValueError("alchemy_quota.bucket_id must be a non-empty stable account identifier")
        if (isinstance(rate, bool) or not isinstance(rate, (int, float))
                or not math.isfinite(rate) or rate <= 0):
            raise ValueError("alchemy_quota.cu_per_second must be the verified account throughput allowance")
        if not isinstance(costs, dict):
            raise ValueError("alchemy_quota.method_costs must provide explicit throughput-CU costs")
        missing_methods = [method for method in _ALCHEMY_ALL_METHODS if method not in costs]
        if missing_methods:
            raise ValueError("alchemy_quota.method_costs is missing methods: " + ", ".join(missing_methods))
        for method, cost in costs.items():
            if (not isinstance(method, str) or not method.strip()
                    or isinstance(cost, bool) or not isinstance(cost, (int, float))
                    or not math.isfinite(cost) or cost <= 0):
                raise ValueError("every Alchemy method cost must be a positive finite throughput-CU value")
            if cost > float(rate) * 10.0:
                raise ValueError("an Alchemy method cost exceeds the configured ten-second throughput bucket")
        normalized_costs = {str(k): float(v) for k, v in costs.items()}
        fingerprint_material = json.dumps(normalized_costs, sort_keys=True, separators=(",", ":"))
        alchemy_quota = {
            "bucket_id": bucket_id.strip(), "cu_per_second": float(rate),
            "method_costs": normalized_costs,
            "config_fingerprint": hashlib.sha256(fingerprint_material.encode("utf-8")).hexdigest(),
        }
    xrpl_quota = None
    if chain == "xrpl":
        xrpl_quota = config.get("xrpl_quota")
        if not isinstance(xrpl_quota, dict):
            raise ValueError("xrpl_quota must explicitly configure the shared egress request-rate bucket")
        bucket_id = xrpl_quota.get("bucket_id")
        rate = xrpl_quota.get("requests_per_second")
        burst = xrpl_quota.get("burst_requests")
        if not isinstance(bucket_id, str) or not bucket_id.strip() or len(bucket_id) > 128:
            raise ValueError("xrpl_quota.bucket_id must be a stable egress identity")
        if (isinstance(rate, bool) or not isinstance(rate, (int, float))
                or not math.isfinite(rate) or rate <= 0):
            raise ValueError("xrpl_quota.requests_per_second must be an explicit positive finite value")
        if isinstance(burst, bool) or not isinstance(burst, int) or burst < 1:
            raise ValueError("xrpl_quota.burst_requests must be an explicit positive integer")
        fingerprint_material = json.dumps(
            {"requests_per_second": float(rate), "burst_requests": burst},
            sort_keys=True, separators=(",", ":"),
        )
        xrpl_quota = {
            "bucket_id": bucket_id.strip(), "requests_per_second": float(rate),
            "burst_requests": burst,
            "config_fingerprint": hashlib.sha256(fingerprint_material.encode("utf-8")).hexdigest(),
        }
    if chain == "bitcoin":
        if config.get("minimum_confirmations_by_network", {}).get("bitcoin-mainnet") != selected.get("minimum_confirmations"):
            raise ValueError("Bitcoin worker and mapping freshness confirmation policies must match")
    if chain == "evm":
        scopes_count = len(selected["start_blocks"]) if isinstance(selected["start_blocks"], dict) else 0
    else:
        seeds_key = "monitored_accounts" if chain == "xrpl" else "monitored_addresses"
        seeds = selected.get(seeds_key)
        if not isinstance(seeds, dict) or not seeds:
            raise ValueError(f"{seeds_key} must explicitly identify monitored scopes")
        if any(not isinstance(items, (list, tuple)) or not items for items in seeds.values()):
            raise ValueError(f"every {seeds_key} mapping must contain a non-empty list")
        scopes_count = sum(len(items) for items in seeds.values())
    if scopes_count < 1:
        raise ValueError("selected chain configuration must identify at least one monitored scope")
    if scopes_count > max_scopes:
        raise ValueError("configured monitored scopes exceed max_scopes_per_run")
    return {
        "lease_seconds": float(ttl),
        "max_scopes_per_run": max_scopes,
        "max_provider_requests_per_run": max_requests,
        "max_runtime_seconds": float(max_runtime),
        "freshness_limits_seconds": dict(freshness),
        "minimum_confirmations_by_network": dict(confirmations),
        "alchemy_quota": alchemy_quota,
        "xrpl_quota": xrpl_quota,
        "chain": dict(selected),
    }


def validate_runtime_dsn(
    dsn: str, *, expected_database_name: Optional[str] = None,
    expected_database_host: Optional[str] = None,
) -> None:
    """Require verified TLS and pin the DSN to an explicitly approved target."""
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("POSTGRES_DSN is required")
    if not isinstance(expected_database_name, str) or not expected_database_name.strip():
        raise ValueError("ONCHAIN_EXPECTED_DATABASE_NAME is required")
    if not isinstance(expected_database_host, str) or not expected_database_host.strip():
        raise ValueError("ONCHAIN_EXPECTED_DATABASE_HOST is required")
    from psycopg.conninfo import conninfo_to_dict
    options = conninfo_to_dict(dsn.strip())
    if options.get("sslmode") != "verify-full":
        raise ValueError("Module 9 worker PostgreSQL connections require sslmode=verify-full")
    ca_bundle = options.get("sslrootcert")
    if not ca_bundle or not Path(ca_bundle).is_file():
        raise ValueError("Module 9 worker PostgreSQL connections require an existing sslrootcert CA bundle")
    database_name = options.get("dbname") or options.get("database")
    database_host = options.get("host")
    if not isinstance(database_name, str) or database_name != expected_database_name.strip():
        raise ValueError("POSTGRES_DSN does not match ONCHAIN_EXPECTED_DATABASE_NAME")
    if (not isinstance(database_host, str) or "," in database_host
            or database_host.rstrip(".").lower() != expected_database_host.strip().rstrip(".").lower()):
        raise ValueError("POSTGRES_DSN does not match ONCHAIN_EXPECTED_DATABASE_HOST")


def validate_runtime_role_boundary(connection, migration_role: str, application_role: str, audit_function) -> dict:
    """Require the DSN to use the audited application role and least-privilege grants."""
    if not isinstance(migration_role, str) or not migration_role.strip():
        raise ValueError("ONCHAIN_MIGRATION_ROLE is required")
    if not isinstance(application_role, str) or not application_role.strip():
        raise ValueError("ONCHAIN_APPLICATION_ROLE is required")
    current = connection.execute("SELECT current_user AS role").fetchone()["role"]
    if current != application_role.strip():
        raise ValueError("POSTGRES_DSN must authenticate as ONCHAIN_APPLICATION_ROLE")
    report = audit_function(
        connection, migration_role=migration_role.strip(),
        application_role=application_role.strip(),
    )
    if report.get("status") != "PASS":
        raise RuntimeError("Module 9 PostgreSQL application-role privilege audit failed")
    return report


def build_event_manifest_signer_from_env(engine, environ, *, signer_transport=None):
    """Build the public-key-verifying client for the separately isolated Ed25519 signer."""
    key_id = str(environ.get("ONCHAIN_EVENT_MANIFEST_KEY_ID", "")).strip()
    authority_id = str(environ.get("ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID", "")).strip()
    socket_path = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_SOCKET", "")).strip()
    on_render = (str(environ.get("RENDER", "")).strip().lower() == "true"
                 or bool(str(environ.get("RENDER_SERVICE_ID", "")).strip()))
    if not key_id or not authority_id:
        raise ValueError("isolated event-manifest signer key and authority configuration is incomplete")
    if on_render and signer_transport is not None:
        raise ValueError("Render signer transport must be constructed from authenticated mTLS configuration")
    if on_render and signer_transport is None:
        host = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_HOST", "")).strip()
        port_raw = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_PORT", "")).strip()
        ca_file = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_CA_FILE", "")).strip()
        cert_file = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_CLIENT_CERT_FILE", "")).strip()
        key_file = str(environ.get("ONCHAIN_EVENT_MANIFEST_SIGNER_CLIENT_KEY_FILE", "")).strip()
        try:
            port = int(port_raw)
        except (TypeError, ValueError):
            port = 0
        if not all((host, ca_file, cert_file, key_file)) or not port:
            raise ValueError("Render requires signer host, port, trusted CA, client certificate and client key for mTLS")
        from layer1.onchain_isolated_signer import MutualTLSManifestSigningTransport
        signer_transport = MutualTLSManifestSigningTransport(host, port, ca_file, cert_file, key_file)
    if not on_render and signer_transport is None:
        if not socket_path:
            raise ValueError("isolated event-manifest signer Unix socket configuration is incomplete")
        from layer1.onchain_isolated_signer import UnixSocketManifestSigningTransport
        signer_transport = UnixSocketManifestSigningTransport(socket_path)
    if authority_id != getattr(engine, "event_manifest_authority_id", None):
        raise ValueError("isolated event-manifest signer authority does not match the engine trust configuration")
    trusted_key = getattr(engine, "event_manifest_public_keys", {}).get(key_id)
    if trusted_key is None:
        raise ValueError("isolated event-manifest signing key ID is not in the engine trusted public-key allowlist")
    from layer1.onchain_evidence_security import IsolatedManifestSignerClient
    return IsolatedManifestSignerClient(
        signer_transport, key_id=key_id, authority_id=authority_id,
        trusted_public_key=trusted_key,
    )


def build_worker(chain: str, config: dict, environ: dict[str, str], *, evidence_store=None,
                 event_manifest_signer=None, signer_transport=None, evidence_s3_client=None):
    """Build a worker without schema changes or provider calls; B2 preflight is read-only."""
    from layer1.onchain import OnChainIntelligenceEngine
    from layer1.onchain_bitcoin_worker import BitcoinAddressIngestionWorker
    from layer1.onchain_evm_worker import EvmTransferIngestionWorker
    from layer1.onchain_postgres import (
        PostgresOnChainIngestionStore, PostgresOnChainStore, verify_postgres_migrations,
    )
    from layer1.onchain_providers import AlchemyReadOnlyAdapter, xrpl_read_only_adapter_from_env
    from layer1.onchain_solana_worker import SolanaAddressIngestionWorker
    from layer1.onchain_worker_leases import PostgresOnChainWorkerLeaseStore
    from layer1.onchain_xrpl_worker import XrplIssuedCurrencyIngestionWorker

    capture_raw = str(environ.get("ONCHAIN_EVIDENCE_CAPTURE_ENABLED", "false")).strip().lower()
    if capture_raw not in {"true", "false"}:
        raise ValueError("ONCHAIN_EVIDENCE_CAPTURE_ENABLED must be explicitly true or false")
    if (capture_raw == "true" or evidence_store is not None) and chain not in {"evm", "bitcoin", "solana", "xrpl"}:
        raise ValueError("encrypted evidence capture is not wired to complete per-event manifests for this chain")
    if capture_raw == "true" and evidence_store is None:
        from layer1.onchain_b2_evidence import build_b2_evidence_store_from_env
        evidence_store = build_b2_evidence_store_from_env(
            environ, s3_client=evidence_s3_client,
        )

    dsn = environ.get("POSTGRES_DSN", "")
    validate_runtime_dsn(
        dsn,
        expected_database_name=environ.get("ONCHAIN_EXPECTED_DATABASE_NAME", ""),
        expected_database_host=environ.get("ONCHAIN_EXPECTED_DATABASE_HOST", ""),
    )
    # Read-only migration verification precedes all writable stores and provider use.
    verify_postgres_migrations(dsn)
    from scripts.audit_onchain_postgres_roles import (
        audit_association_role_boundary, open_postgres_readonly,
    )
    role_connection = open_postgres_readonly(dsn)
    try:
        validate_runtime_role_boundary(
            role_connection,
            environ.get("ONCHAIN_MIGRATION_ROLE", ""),
            environ.get("ONCHAIN_APPLICATION_ROLE", ""),
            audit_association_role_boundary,
        )
    finally:
        role_connection.close()
    engine = OnChainIntelligenceEngine.from_env(
        freshness_limits_seconds=config["freshness_limits_seconds"],
        minimum_confirmations_by_network=config["minimum_confirmations_by_network"],
    )
    if evidence_store is not None:
        if chain not in {"evm", "bitcoin", "solana", "xrpl"}:
            raise ValueError("encrypted evidence capture is not yet wired to complete per-event manifests for this chain")
        if event_manifest_signer is None:
            event_manifest_signer = build_event_manifest_signer_from_env(
                engine, environ, signer_transport=signer_transport,
            )
    elif event_manifest_signer is not None:
        raise ValueError("event manifest signing requires encrypted evidence capture to be enabled")
    ingestion = None
    mapping = None
    leases = None
    quota_store = None
    request_rate_store = None
    try:
        ingestion = PostgresOnChainIngestionStore(dsn)
        mapping = PostgresOnChainStore(dsn, engine=engine, ingestion_store=ingestion)
        leases = PostgresOnChainWorkerLeaseStore(dsn)
        if chain != "xrpl":
            from layer1.onchain_provider_quota import PostgresOnChainProviderQuotaStore
            quota_store = PostgresOnChainProviderQuotaStore(dsn)
        else:
            from layer1.onchain_provider_request_rate import PostgresOnChainProviderRequestRateStore
            request_rate_store = PostgresOnChainProviderRequestRateStore(dsn)
        worker_id = f"{chain}:{uuid4().hex}"
        common = {
            "worker_lease_store": leases,
            "worker_id": worker_id,
            "lease_seconds": config["lease_seconds"],
            "max_scopes_per_run": config["max_scopes_per_run"],
            "max_provider_requests_per_run": config["max_provider_requests_per_run"],
            "max_runtime_seconds": config["max_runtime_seconds"],
        }
        selected = config["chain"]
        if chain == "xrpl":
            request_quota = config["xrpl_quota"]
            provider = xrpl_read_only_adapter_from_env(
                environ, request_limiter=request_rate_store,
                request_bucket_id=request_quota["bucket_id"],
                requests_per_second=request_quota["requests_per_second"],
                burst_requests=request_quota["burst_requests"],
                request_config_fingerprint=request_quota["config_fingerprint"],
                evidence_store=evidence_store,
            )
            worker = XrplIssuedCurrencyIngestionWorker(
                provider, mapping, ingestion, **common,
                monitored_accounts=selected["monitored_accounts"],
                start_ledgers=selected["start_ledgers"],
                max_ledgers_per_run=selected["max_ledgers_per_run"],
                page_size=selected["page_size"],
                max_pages_per_run=selected["max_pages_per_run"],
                reorg_lookback_ledgers=selected["reorg_lookback_ledgers"],
                retry_attempts=selected["retry_attempts"],
                event_manifest_signer=event_manifest_signer,
            )
        else:
            quota = config["alchemy_quota"]
            provider = AlchemyReadOnlyAdapter.from_env(
                environ, quota_limiter=quota_store,
                quota_bucket_id=quota["bucket_id"],
                quota_cu_per_second=quota["cu_per_second"],
                quota_method_costs=quota["method_costs"],
                quota_config_fingerprint=quota["config_fingerprint"],
                evidence_store=evidence_store,
            )
            if chain == "evm":
                worker = EvmTransferIngestionWorker(
                    provider, mapping, ingestion, **common,
                    start_blocks=selected["start_blocks"],
                    max_blocks_per_run=selected["max_blocks_per_run"],
                    reorg_lookback_blocks=selected["reorg_lookback_blocks"],
                    retry_attempts=selected["retry_attempts"],
                    event_manifest_signer=event_manifest_signer,
                )
            elif chain == "bitcoin":
                worker = BitcoinAddressIngestionWorker(
                    provider, mapping, ingestion, **common,
                    monitored_addresses=selected["monitored_addresses"],
                    start_blocks=selected["start_blocks"],
                    minimum_confirmations=selected["minimum_confirmations"],
                    max_blocks_per_run=selected["max_blocks_per_run"],
                    page_size=selected["page_size"],
                    reorg_lookback_blocks=selected["reorg_lookback_blocks"],
                    retry_attempts=selected["retry_attempts"],
                    event_manifest_signer=event_manifest_signer,
                )
            else:
                worker = SolanaAddressIngestionWorker(
                    provider, mapping, ingestion, **common,
                    monitored_addresses=selected["monitored_addresses"],
                    start_slots=selected["start_slots"],
                    max_slots_per_run=selected["max_slots_per_run"],
                    page_size=selected["page_size"],
                    reorg_lookback_slots=selected["reorg_lookback_slots"],
                    retry_attempts=selected["retry_attempts"],
                    event_manifest_signer=event_manifest_signer,
                )
        return worker, (leases, mapping, ingestion, quota_store, request_rate_store)
    except Exception:
        if request_rate_store is not None:
            request_rate_store.close()
        if quota_store is not None:
            quota_store.close()
        if leases is not None:
            leases.close()
        if mapping is not None:
            mapping.close()
        if ingestion is not None:
            ingestion.close()
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", choices=tuple(_REQUIRED_CHAIN_FIELDS), required=True)
    args = parser.parse_args(argv)
    config = load_worker_config(os.environ, args.chain)
    worker, stores = build_worker(args.chain, config, os.environ)
    try:
        result = worker.run_once()
        print(json.dumps({"chain": args.chain, "status": "COMPLETED", "summary": result}, sort_keys=True))
        return 0
    finally:
        leases, mapping, ingestion, quota_store, request_rate_store = stores
        if request_rate_store is not None:
            request_rate_store.close()
        if quota_store is not None:
            quota_store.close()
        leases.close()
        mapping.close()
        ingestion.close()


if __name__ == "__main__":
    raise SystemExit(main())
