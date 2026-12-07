import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from layer1.foundation import EligibilityDecision
from layer1.onchain_aggregation import (
    AssetTransferRollup, NetworkTransferSummary, TransferAggregationResult,
)
from layer1.onchain_aggregation_runtime import (
    build_eligibility_aware_aggregation_builder,
    build_postgres_onchain_aggregation_runtime,
    load_minimum_amount_by_mapping,
)


class OnChainAggregationRuntimeConfigTests(unittest.TestCase):
    def test_loads_explicit_decimal_string_thresholds(self):
        thresholds = load_minimum_amount_by_mapping({
            "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON":
                '{"btc-native-v1":"0.25","eth-token-v1":"100"}'
        })
        self.assertEqual(thresholds, {"btc-native-v1": "0.25", "eth-token-v1": "100"})

    def test_rejects_missing_empty_or_non_object_threshold_configuration(self):
        with self.assertRaisesRegex(ValueError, "explicitly configured"):
            load_minimum_amount_by_mapping({})
        for raw in ("{}", "[]"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "non-empty JSON object"):
                load_minimum_amount_by_mapping({"ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": raw})

    def test_rejects_duplicate_mapping_ids(self):
        with self.assertRaisesRegex(ValueError, "unique mapping IDs"):
            load_minimum_amount_by_mapping({
                "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON":
                    '{"btc-native-v1":"1","btc-native-v1":"2"}'
            })

    def test_rejects_non_string_or_blank_threshold_entries(self):
        for raw in ('{"btc-native-v1":1}', '{" ":"1"}', '{"btc-native-v1":" "}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_minimum_amount_by_mapping({"ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": raw})


    def test_runtime_is_disabled_by_default_without_opening_any_database(self):
        self.assertIsNone(build_postgres_onchain_aggregation_runtime({}, persistence_backend="sqlite"))

    def test_enabled_runtime_refuses_sqlite_backend_before_reading_credentials(self):
        with self.assertRaisesRegex(ValueError, "requires PERSISTENCE_BACKEND=postgresql"):
            build_postgres_onchain_aggregation_runtime(
                {"ONCHAIN_AGGREGATION_ENABLED": "true"}, persistence_backend="sqlite",
            )

    def test_runtime_rejects_ambiguous_enablement_value(self):
        with self.assertRaisesRegex(ValueError, "explicitly true or false"):
            build_postgres_onchain_aggregation_runtime(
                {"ONCHAIN_AGGREGATION_ENABLED": "sometimes"}, persistence_backend="postgresql",
            )

    def test_loads_explicit_positive_scratch_byte_limit(self):
        from layer1.onchain_aggregation_runtime import load_max_scratch_bytes
        self.assertEqual(load_max_scratch_bytes({"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "1048576"}), 1048576)
        from layer1.onchain_aggregation import MAX_AGGREGATION_SCRATCH_BYTES
        self.assertEqual(
            load_max_scratch_bytes({"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": str(MAX_AGGREGATION_SCRATCH_BYTES)}),
            MAX_AGGREGATION_SCRATCH_BYTES,
        )

    def test_rejects_missing_or_invalid_scratch_byte_limit(self):
        from layer1.onchain_aggregation import MAX_AGGREGATION_SCRATCH_BYTES
        from layer1.onchain_aggregation_runtime import load_max_scratch_bytes
        for config in ({}, {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "0"},
                       {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "-1"},
                       {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "1.5"},
                       {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": " 10"},
                       {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "0010"},
                       {"ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": str(MAX_AGGREGATION_SCRATCH_BYTES + 1)}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                load_max_scratch_bytes(config)

    def test_enabled_runtime_requires_scratch_byte_limit_before_database_setup(self):
        with self.assertRaisesRegex(ValueError, "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES"):
            build_postgres_onchain_aggregation_runtime(
                {"ONCHAIN_AGGREGATION_ENABLED": "true",
                 "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": '{"map-1":"1"}'},
                persistence_backend="postgresql",
            )

    def test_rejects_oversized_threshold_configuration(self):
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            load_minimum_amount_by_mapping({
                "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": "x" * (64 * 1024 + 1)
            })


class EligibilityAwareAggregationBuilderTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).isoformat()
        self.eligibility = EligibilityDecision(
            "ELIGIBLE", "coingecko:bitcoin", "BTC", ("BTCUSDT",),
            verified_at=self.now,
            source="https://api.binance.com/api/v3/exchangeInfo?permissions=SPOT",
            identity_proof_status="VERIFIED", identity_proof_source="coingecko_coin_tickers",
            identity_proof_verified_at=self.now, identity_proof_source_timestamp=self.now,
            identity_proof_data_hash="f" * 64,
        )
        self.summary = NetworkTransferSummary(
            summary_id="a" * 64, asset_id="coingecko:bitcoin", binance_symbol="BTC",
            network_id="bitcoin-mainnet", mapping_id="btc-native-v1", representation="NATIVE",
            decimals=8, transfer_count=3, total_amount="1.5", minimum_amount="1",
            threshold_met=True, unique_source_address_count=2, unique_destination_address_count=3,
            first_block_time=self.now, last_block_time=self.now,
        )
        self.rollup = AssetTransferRollup(
            asset_id="coingecko:bitcoin", binance_symbol="BTC", network_count=1,
            observation_count=3, network_summaries=(self.summary,),
        )
        self.result = TransferAggregationResult(
            generated_at=self.now, assets=(self.rollup,), network_summaries=(self.summary,),
            deduplicated_events=0, rejected_events=0, rejection_counts=(),
        )

    def test_builder_aggregates_once_and_returns_asset_scoped_results(self):
        aggregator = Mock()
        aggregator.aggregate_store.return_value = self.result
        ingestion_store = object()
        builder = build_eligibility_aware_aggregation_builder(aggregator, ingestion_store)

        result = builder({"coingecko:bitcoin": self.eligibility})

        aggregator.aggregate_store.assert_called_once_with(
            ingestion_store, {"coingecko:bitcoin": self.eligibility}
        )
        self.assertEqual(set(result), {"coingecko:bitcoin"})
        self.assertEqual(result["coingecko:bitcoin"].assets, (self.rollup,))
        self.assertEqual(result["coingecko:bitcoin"].network_summaries, (self.summary,))

    def test_builder_rejects_non_mapping_eligibility(self):
        builder = build_eligibility_aware_aggregation_builder(Mock(), object())
        with self.assertRaisesRegex(ValueError, "eligibility snapshot"):
            builder([])

    def test_builder_rejects_unexpected_aggregator_result_type(self):
        aggregator = Mock()
        aggregator.aggregate_store.return_value = {}
        builder = build_eligibility_aware_aggregation_builder(aggregator, object())
        with self.assertRaisesRegex(ValueError, "TransferAggregationResult"):
            builder({"coingecko:bitcoin": self.eligibility})


if __name__ == "__main__":
    unittest.main()
