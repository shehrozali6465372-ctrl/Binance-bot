import json
import os
import tempfile
import unittest
from unittest.mock import patch

from scripts.run_onchain_worker import (
    load_worker_config, main, validate_runtime_dsn, validate_runtime_role_boundary,
    build_event_manifest_signer_from_env, build_worker,
)


def valid_config(chain="evm"):
    fields = {
        "evm": {"start_blocks": {"mapping-1": 100}, "max_blocks_per_run": 10,
                "reorg_lookback_blocks": 2, "retry_attempts": 2},
        "bitcoin": {"monitored_addresses": {"mapping-1": ["bc1qseed"]},
                    "start_blocks": {"mapping-1": 100}, "minimum_confirmations": 6,
                    "max_blocks_per_run": 10, "page_size": 10,
                    "reorg_lookback_blocks": 2, "retry_attempts": 2},
        "solana": {"monitored_addresses": {"mapping-1": ["seed"]},
                   "start_slots": {"mapping-1": 100}, "max_slots_per_run": 10,
                   "page_size": 10, "reorg_lookback_slots": 2, "retry_attempts": 2},
        "xrpl": {"monitored_accounts": {"mapping-1": ["rSeed"]},
                 "start_ledgers": {"mapping-1": 100}, "max_ledgers_per_run": 10,
                 "page_size": 10, "max_pages_per_run": 2,
                 "reorg_lookback_ledgers": 2, "retry_attempts": 2},
    }
    alchemy_methods = {
        "evm": ("eth_chainId", "eth_getBlockByNumber", "alchemy_getAssetTransfers", "eth_getLogs", "eth_getFinalizedHeader"),
        "bitcoin": ("getblockcount", "getblockhash", "getblockheader", "GET api/v2/tx", "GET api/v2/address"),
        "solana": ("getGenesisHash", "getSlot", "getBlock", "getBlocks", "getTransactionsForAddress"),
    }
    return {
        "alchemy_quota": ({
            "bucket_id": "test-alchemy-account", "cu_per_second": 100,
            "method_costs": {method: 1 for method in set(sum((list(v) for v in alchemy_methods.values()), []))},
        } if chain != "xrpl" else None),
        "xrpl_quota": ({
            "bucket_id": "test-xrpl-egress", "requests_per_second": 2,
            "burst_requests": 3,
        } if chain == "xrpl" else None),
        "lease_seconds": 30,
        "max_scopes_per_run": 4,
        "max_provider_requests_per_run": 40,
        "max_runtime_seconds": 60,
        "freshness_limits_seconds": {
            "evm": {"ethereum-mainnet": 3600, "bnb-smart-chain-mainnet": 3600},
            "bitcoin": {"bitcoin-mainnet": 3600},
            "solana": {"solana-mainnet": 3600},
            "xrpl": {"xrpl-mainnet": 3600},
        }[chain],
        "minimum_confirmations_by_network": {"bitcoin-mainnet": 6},
        "chains": {chain: fields[chain]},
    }


class OnChainWorkerRuntimeConfigTests(unittest.TestCase):
    def env(self, config):
        return {
            "ONCHAIN_WORKER_ENABLED": "true",
            "ONCHAIN_WORKER_CONFIG_JSON": json.dumps(config),
        }

    def test_requires_explicit_kill_switch_before_any_runtime_setup(self):
        env = self.env(valid_config())
        env["ONCHAIN_WORKER_ENABLED"] = "false"
        with self.assertRaisesRegex(ValueError, "explicitly set to true"):
            load_worker_config(env, "evm")

    def test_requires_explicit_config_and_rejects_malformed_or_oversized_json(self):
        with self.assertRaisesRegex(ValueError, "CONFIG_JSON is required"):
            load_worker_config({"ONCHAIN_WORKER_ENABLED": "true"}, "evm")
        env = {"ONCHAIN_WORKER_ENABLED": "true", "ONCHAIN_WORKER_CONFIG_JSON": "{"}
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            load_worker_config(env, "evm")
        env["ONCHAIN_WORKER_CONFIG_JSON"] = " " * (64 * 1024 + 1)
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            load_worker_config(env, "evm")

    def test_rejects_duplicate_json_keys_at_every_worker_config_depth(self):
        raw = json.dumps(valid_config())
        duplicate_top = raw[:-1] + ', "max_runtime_seconds": 120}'
        with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
            load_worker_config({
                "ONCHAIN_WORKER_ENABLED": "true",
                "ONCHAIN_WORKER_CONFIG_JSON": duplicate_top,
            }, "evm")
        duplicate_nested = raw.replace(
            '"max_blocks_per_run": 10',
            '"max_blocks_per_run": 10, "max_blocks_per_run": 20',
            1,
        )
        with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
            load_worker_config({
                "ONCHAIN_WORKER_ENABLED": "true",
                "ONCHAIN_WORKER_CONFIG_JSON": duplicate_nested,
            }, "evm")

    def test_requires_lease_ttl_longer_than_provider_request_timeout(self):
        config = valid_config(); config["lease_seconds"] = 10
        with self.assertRaisesRegex(ValueError, "above the provider's 10-second"):
            load_worker_config(self.env(config), "evm")

    def test_requires_explicit_xrpl_request_rate_and_burst(self):
        config = valid_config("xrpl"); del config["xrpl_quota"]
        with self.assertRaisesRegex(ValueError, "xrpl_quota"):
            load_worker_config(self.env(config), "xrpl")
        config = valid_config("xrpl"); config["xrpl_quota"]["requests_per_second"] = 0
        with self.assertRaisesRegex(ValueError, "requests_per_second"):
            load_worker_config(self.env(config), "xrpl")
        config = valid_config("xrpl"); config["xrpl_quota"]["burst_requests"] = 0
        with self.assertRaisesRegex(ValueError, "burst_requests"):
            load_worker_config(self.env(config), "xrpl")

    def test_requires_shared_alchemy_quota_and_every_selected_method_cost(self):
        config = valid_config("evm"); del config["alchemy_quota"]
        with self.assertRaisesRegex(ValueError, "alchemy_quota"):
            load_worker_config(self.env(config), "evm")
        config = valid_config("bitcoin"); del config["alchemy_quota"]["method_costs"]["GET api/v2/address"]
        with self.assertRaisesRegex(ValueError, "GET api/v2/address"):
            load_worker_config(self.env(config), "bitcoin")
        config = valid_config("solana"); config["alchemy_quota"]["cu_per_second"] = 0
        with self.assertRaisesRegex(ValueError, "cu_per_second"):
            load_worker_config(self.env(config), "solana")

    def test_rejects_unsupported_network_freshness_policy_before_runtime_setup(self):
        config = valid_config("evm")
        config["freshness_limits_seconds"]["ethereum-sepolia"] = 3600
        with self.assertRaisesRegex(ValueError, "unsupported network IDs"):
            load_worker_config(self.env(config), "evm")

    def test_evm_worker_requires_freshness_limits_for_both_supported_networks(self):
        config = valid_config("evm")
        del config["freshness_limits_seconds"]["bnb-smart-chain-mainnet"]
        with self.assertRaisesRegex(ValueError, "must cover every selected worker network"):
            load_worker_config(self.env(config), "evm")

    def test_requires_explicit_provider_scope_and_runtime_budgets(self):
        config = valid_config(); config["max_scopes_per_run"] = 0
        with self.assertRaisesRegex(ValueError, "max_scopes_per_run"):
            load_worker_config(self.env(config), "evm")
        config = valid_config(); config["max_provider_requests_per_run"] = 0
        with self.assertRaisesRegex(ValueError, "max_provider_requests_per_run"):
            load_worker_config(self.env(config), "evm")
        config = valid_config(); config["max_runtime_seconds"] = 10
        with self.assertRaisesRegex(ValueError, "max_runtime_seconds"):
            load_worker_config(self.env(config), "evm")
        config = valid_config("bitcoin"); config["max_scopes_per_run"] = 1
        config["chains"]["bitcoin"]["monitored_addresses"]["mapping-1"].append("bc1qsecond")
        with self.assertRaisesRegex(ValueError, "exceed max_scopes_per_run"):
            load_worker_config(self.env(config), "bitcoin")

    def test_rejects_invalid_chain_limits_before_database_runtime_setup(self):
        cases = (
            ("evm", "max_blocks_per_run", 0, "max_blocks_per_run"),
            ("bitcoin", "page_size", 1001, "page_size"),
            ("solana", "page_size", 101, "page_size"),
            ("xrpl", "max_pages_per_run", 21, "max_pages_per_run"),
        )
        for chain, field, value, message in cases:
            with self.subTest(chain=chain, field=field):
                config = valid_config(chain)
                config["chains"][chain][field] = value
                with self.assertRaisesRegex(ValueError, message):
                    load_worker_config(self.env(config), chain)

    def test_requires_explicit_freshness_and_chain_workload_limits(self):
        config = valid_config(); config["freshness_limits_seconds"] = {}
        with self.assertRaisesRegex(ValueError, "freshness_limits_seconds"):
            load_worker_config(self.env(config), "evm")
        config = valid_config(); del config["chains"]["evm"]["max_blocks_per_run"]
        with self.assertRaisesRegex(ValueError, "max_blocks_per_run"):
            load_worker_config(self.env(config), "evm")

    def test_accepts_complete_chain_specific_configuration_without_side_effects(self):
        for chain in ("evm", "bitcoin", "solana", "xrpl"):
            with self.subTest(chain=chain):
                config = load_worker_config(self.env(valid_config(chain)), chain)
                self.assertEqual(config["chain"], valid_config(chain)["chains"][chain])
                self.assertEqual(config["lease_seconds"], 30)

    def test_rejects_unknown_chain(self):
        with self.assertRaisesRegex(ValueError, "chain must be one of"):
            load_worker_config(self.env(valid_config()), "polygon")

    def test_main_closes_both_provider_quota_stores_after_worker_run(self):
        config = valid_config("xrpl")
        class Worker:
            def run_once(self): return {"status": "ok"}
        class Store:
            def __init__(self): self.closed = False
            def close(self): self.closed = True
        stores = [Store() for _ in range(5)]
        env = self.env(config)
        with patch("scripts.run_onchain_worker.os.environ", env), \
             patch("scripts.run_onchain_worker.load_worker_config", return_value=config), \
             patch("scripts.run_onchain_worker.build_worker", return_value=(Worker(), tuple(stores))):
            self.assertEqual(main(["--chain", "xrpl"]), 0)
        self.assertTrue(all(store.closed for store in stores))

    def test_isolated_event_manifest_signer_uses_only_engine_pinned_trusted_public_key(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from layer1.onchain import OnChainIntelligenceEngine
        private_key = Ed25519PrivateKey.generate()
        class Transport:
            def sign(self, payload): return private_key.sign(payload)
        engine = OnChainIntelligenceEngine(
            {"ethereum-mainnet": 3600},
            event_manifest_public_keys={"manifest-v1": private_key.public_key()},
            event_manifest_authority_id="module9-owner-v1",
        )
        environ = {
            "ONCHAIN_EVENT_MANIFEST_KEY_ID": "manifest-v1",
            "ONCHAIN_EVENT_MANIFEST_SIGNER_SOCKET": "/run/module9-signer/sign.sock",
            "ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID": "module9-owner-v1",
        }
        signer = build_event_manifest_signer_from_env(engine, environ, signer_transport=Transport())
        self.assertEqual(signer.key_id, "manifest-v1")
        with self.assertRaisesRegex(ValueError, "Render signer transport must be constructed from authenticated mTLS configuration"):
            build_event_manifest_signer_from_env(
                engine, {**environ, "RENDER": "true", "RENDER_SERVICE_ID": "srv-worker"},
                signer_transport=Transport(),
            )
        with self.assertRaisesRegex(ValueError, "Render requires signer host, port, trusted CA, client certificate and client key"):
            build_event_manifest_signer_from_env(
                engine, {**environ, "RENDER": "true", "RENDER_SERVICE_ID": "srv-worker"},
            )
        self.assertEqual(signer.authority_id, "module9-owner-v1")
        with self.assertRaisesRegex(ValueError, "does not match the engine trust configuration"):
            build_event_manifest_signer_from_env(
                engine, {**environ, "ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID": "other-owner"},
                signer_transport=Transport(),
            )
        with self.assertRaisesRegex(ValueError, "not in the engine trusted public-key allowlist"):
            build_event_manifest_signer_from_env(
                engine, {**environ, "ONCHAIN_EVENT_MANIFEST_KEY_ID": "untrusted-key"},
                signer_transport=Transport(),
            )

    def test_worker_requires_explicit_evidence_capture_toggle_and_rejects_unsupported_chain(self):
        with self.assertRaisesRegex(ValueError, "must be explicitly true or false"):
            build_worker("evm", {}, {"ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "yes"})
        with self.assertRaisesRegex(ValueError, "not wired to complete per-event manifests"):
            build_worker("unsupported", {}, {"ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "true"})

    def test_runtime_requires_dsn_identity_and_role_audit_to_pass(self):
        class Connection:
            def __init__(self, role): self.role = role
            def execute(self, query):
                self.assertion = query
                return type("Result", (), {"fetchone": lambda _self: {"role": self.role}})()
        calls = []
        def audit(connection, *, migration_role, application_role):
            calls.append((migration_role, application_role))
            return {"status": "PASS"}
        conn = Connection("onchain_app")
        report = validate_runtime_role_boundary(conn, "schema_migrator", "onchain_app", audit)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(calls, [("schema_migrator", "onchain_app")])
        with self.assertRaisesRegex(ValueError, "must authenticate as"):
            validate_runtime_role_boundary(Connection("schema_migrator"), "schema_migrator", "onchain_app", audit)
        with self.assertRaisesRegex(RuntimeError, "privilege audit failed"):
            validate_runtime_role_boundary(Connection("onchain_app"), "schema_migrator", "onchain_app",
                                            lambda *a, **k: {"status": "FAIL"})

    def test_postgres_dsn_is_pinned_to_explicit_database_name_and_host(self):
        with tempfile.NamedTemporaryFile() as ca:
            options = {"sslmode": "verify-full", "sslrootcert": ca.name,
                       "host": "prod-db.example.neon.tech", "dbname": "binance_publisher_production"}
            with patch("psycopg.conninfo.conninfo_to_dict", return_value=options):
                validate_runtime_dsn(
                    "postgresql://worker@prod-db.example.neon.tech/binance_publisher_production",
                    expected_database_name="binance_publisher_production",
                    expected_database_host="prod-db.example.neon.tech",
                )
                with self.assertRaisesRegex(ValueError, "ONCHAIN_EXPECTED_DATABASE_NAME"):
                    validate_runtime_dsn(
                        "postgresql://worker@prod-db.example.neon.tech/binance_publisher_production",
                        expected_database_name="binance_bot_production",
                        expected_database_host="prod-db.example.neon.tech",
                    )
                with self.assertRaisesRegex(ValueError, "ONCHAIN_EXPECTED_DATABASE_HOST"):
                    validate_runtime_dsn(
                        "postgresql://worker@prod-db.example.neon.tech/binance_publisher_production",
                        expected_database_name="binance_publisher_production",
                        expected_database_host="other-db.example.neon.tech",
                    )
        with self.assertRaisesRegex(ValueError, "ONCHAIN_EXPECTED_DATABASE_NAME"):
            validate_runtime_dsn("postgresql://worker@prod-db.example.neon.tech/db",
                                 expected_database_host="prod-db.example.neon.tech")

    def test_postgres_dsn_requires_verified_tls_and_existing_ca(self):
        with self.assertRaisesRegex(ValueError, "POSTGRES_DSN is required"):
            validate_runtime_dsn("", expected_database_name="db", expected_database_host="db.invalid")
        with patch("psycopg.conninfo.conninfo_to_dict", return_value={"sslmode": "require"}):
            with self.assertRaisesRegex(ValueError, "sslmode=verify-full"):
                validate_runtime_dsn("postgresql://db.invalid/db", expected_database_name="db", expected_database_host="db.invalid")
        with tempfile.NamedTemporaryFile() as ca:
            with patch("psycopg.conninfo.conninfo_to_dict", return_value={
                "sslmode": "verify-full", "sslrootcert": ca.name,
                "host": "db.invalid", "dbname": "db",
            }):
                validate_runtime_dsn("postgresql://db.invalid/db", expected_database_name="db", expected_database_host="db.invalid")
            with patch("psycopg.conninfo.conninfo_to_dict", return_value={
                "sslmode": "verify-full", "sslrootcert": ca.name + ".missing",
                "host": "db.invalid", "dbname": "db",
            }):
                with self.assertRaisesRegex(ValueError, "existing sslrootcert"):
                    validate_runtime_dsn("postgresql://db.invalid/db", expected_database_name="db", expected_database_host="db.invalid")


if __name__ == "__main__":
    unittest.main()
