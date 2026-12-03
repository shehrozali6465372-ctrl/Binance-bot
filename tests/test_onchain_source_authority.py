import unittest
from types import SimpleNamespace
from unittest.mock import patch

from layer1.onchain import OnChainAssetMapping, OnChainIntelligenceEngine


TEST_KEY = b"test-only-onchain-receipt-key-32-bytes-minimum"


def btc_mapping(source_type):
    return OnChainAssetMapping(
        mapping_id="audit-btc-native-v1",
        asset_id="coingecko:bitcoin",
        binance_symbol="BTC",
        network_id="bitcoin-mainnet",
        network_family="UTXO",
        chain_id="bitcoin-mainnet",
        representation="NATIVE",
        contract_address=None,
        token_standard=None,
        decimals=8,
        mapping_status="VERIFIED",
        source_type=source_type,
        source_url="https://attacker.invalid/arbitrary-path",
        verified_at="2026-12-03T00:00:00+00:00",
    )


class OnChainProductionSourceAuthorityTests(unittest.TestCase):
    @patch("layer1.onchain.load_onchain_receipt_config_from_env")
    def test_production_engine_fails_closed_for_unapproved_network_and_registry_sources(self, load_config):
        load_config.return_value = SimpleNamespace(
            active_signing_key=TEST_KEY,
            active_key_id="test-key-v1",
            keyring={"test-key-v1": TEST_KEY},
            trusted_key_ids=frozenset({"test-key-v1"}),
        )
        engine = OnChainIntelligenceEngine.from_env(
            freshness_limits_seconds={"bitcoin-mainnet": 86400},
            minimum_confirmations_by_network={"bitcoin-mainnet": 6},
        )
        for source_type in ("OFFICIAL_NETWORK", "OFFICIAL_REGISTRY"):
            with self.subTest(source_type=source_type):
                result = engine._validate_mapping(btc_mapping(source_type))
                self.assertIsNotNone(result)
                self.assertEqual(result.status, "UNAVAILABLE")
                self.assertEqual(result.reason_code, "MAPPING_SOURCE_AUTHORITY_UNAVAILABLE")

    @patch("layer1.onchain.load_onchain_receipt_config_from_env")
    def test_production_engine_keeps_project_source_fail_closed(self, load_config):
        load_config.return_value = SimpleNamespace(
            active_signing_key=TEST_KEY,
            active_key_id="test-key-v1",
            keyring={"test-key-v1": TEST_KEY},
            trusted_key_ids=frozenset({"test-key-v1"}),
        )
        engine = OnChainIntelligenceEngine.from_env(
            freshness_limits_seconds={"bitcoin-mainnet": 86400},
            minimum_confirmations_by_network={"bitcoin-mainnet": 6},
        )
        result = engine._validate_mapping(btc_mapping("OFFICIAL_PROJECT"))
        self.assertEqual(result.reason_code, "PROJECT_DOMAIN_ASSOCIATION_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
