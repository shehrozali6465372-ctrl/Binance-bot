#!/usr/bin/env python3
"""One-shot, fail-closed Module 9 worker entrypoint.

This command does not migrate schemas, enable publishers, or select monitored
accounts implicitly. A deployment must explicitly enable the worker and supply
its chain seeds, workload limits, freshness policy, lease duration and secure
PostgreSQL DSN. Run one chain per dedicated worker process.
"""
from __future__ import annotations

import argparse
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
_REQUIRED_CHAIN_FIELDS = {
    "evm": ("start_blocks", "max_blocks_per_run", "reorg_lookback_blocks", "retry_attempts"),
    "bitcoin": ("monitored_addresses", "start_blocks", "minimum_confirmations",
                "max_blocks_per_run", "page_size", "reorg_lookback_blocks", "retry_attempts"),
    "solana": ("monitored_addresses", "start_slots", "max_slots_per_run", "page_size",
               "reorg_lookback_slots", "retry_attempts"),
    "xrpl": ("monitored_accounts", "start_ledgers", "max_ledgers_per_run", "page_size",
             "max_pages_per_run", "reorg_lookback_ledgers", "retry_attempts"),
}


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
        config = json.loads(raw)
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
    required_networks = {
        "evm": {"ethereum-mainnet", "bnb-smart-chain-mainnet"},
        "bitcoin": {"bitcoin-mainnet"},
        "solana": {"solana-mainnet"},
        "xrpl": {"xrpl-mainnet"},
    }[chain]
    if not (required_networks & set(freshness)):
        raise ValueError("freshness_limits_seconds does not cover the selected worker chain")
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
        "chain": dict(selected),
    }


def validate_runtime_dsn(dsn: str) -> None:
    """Require verified TLS for the production worker's writable DB connections."""
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("POSTGRES_DSN is required")
    from psycopg.conninfo import conninfo_to_dict
    options = conninfo_to_dict(dsn.strip())
    if options.get("sslmode") != "verify-full":
        raise ValueError("Module 9 worker PostgreSQL connections require sslmode=verify-full")
    ca_bundle = options.get("sslrootcert")
    if not ca_bundle or not Path(ca_bundle).is_file():
        raise ValueError("Module 9 worker PostgreSQL connections require an existing sslrootcert CA bundle")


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


def build_worker(chain: str, config: dict, environ: dict[str, str]):
    """Build a production worker without applying migrations or calling providers."""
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

    dsn = environ.get("POSTGRES_DSN", "")
    validate_runtime_dsn(dsn)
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
    ingestion = None
    mapping = None
    leases = None
    try:
        ingestion = PostgresOnChainIngestionStore(dsn)
        mapping = PostgresOnChainStore(dsn, engine=engine, ingestion_store=ingestion)
        leases = PostgresOnChainWorkerLeaseStore(dsn)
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
            provider = xrpl_read_only_adapter_from_env(environ)
            worker = XrplIssuedCurrencyIngestionWorker(
                provider, mapping, ingestion, **common,
                monitored_accounts=selected["monitored_accounts"],
                start_ledgers=selected["start_ledgers"],
                max_ledgers_per_run=selected["max_ledgers_per_run"],
                page_size=selected["page_size"],
                max_pages_per_run=selected["max_pages_per_run"],
                reorg_lookback_ledgers=selected["reorg_lookback_ledgers"],
                retry_attempts=selected["retry_attempts"],
            )
        else:
            provider = AlchemyReadOnlyAdapter.from_env(environ)
            if chain == "evm":
                worker = EvmTransferIngestionWorker(
                    provider, mapping, ingestion, **common,
                    start_blocks=selected["start_blocks"],
                    max_blocks_per_run=selected["max_blocks_per_run"],
                    reorg_lookback_blocks=selected["reorg_lookback_blocks"],
                    retry_attempts=selected["retry_attempts"],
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
                )
        return worker, (leases, mapping, ingestion)
    except Exception:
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
        leases, mapping, ingestion = stores
        leases.close()
        mapping.close()
        ingestion.close()


if __name__ == "__main__":
    raise SystemExit(main())
