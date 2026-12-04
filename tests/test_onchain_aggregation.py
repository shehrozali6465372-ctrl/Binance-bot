import hashlib
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from layer1.foundation import (
    AssetIdentity, CandidateDiscoveryFilteringEngine, EligibilityDecision, MarketObservation,
)
from layer1.onchain import OnChainAssetMapping, OnChainIntelligenceEngine, OnChainObservation, OnChainStore
from layer1.onchain_ingestion import NormalizedTransferEvent, OnChainIngestionStore
from layer1.onchain_aggregation import OnChainTransferAggregator
from tests.onchain_test_support import seed_accepted_observation_page

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ASSET = "coingecko:bitcoin"
TX1 = "a" * 64
BLOCK = "b" * 64


def eligibility(stamp=None, **overrides):
    stamp = stamp or (NOW - timedelta(minutes=2)).isoformat()
    values = dict(
        status="ELIGIBLE", asset_id=ASSET, symbol="BTC", eligible_pairs=("BTCUSDT",),
        verified_at=stamp, source="https://api.binance.com/api/v3/exchangeInfo?permissions=SPOT",
        identity_proof_status="VERIFIED", identity_proof_source="coingecko_coin_tickers",
        identity_proof_verified_at=stamp, identity_proof_source_timestamp=stamp,
        identity_proof_data_hash="a" * 64,
    )
    values.update(overrides)
    return EligibilityDecision(**values)


class SyntheticAggregationMappingEngine(OnChainIntelligenceEngine):
    """Test-only bypass for mapping provenance in aggregation behavior tests.

    These tests exercise event aggregation, not project-domain ownership. The
    production engine remains fail-closed for OFFICIAL_PROJECT mappings.
    """
    @staticmethod
    def _validate_mapping(mapping):
        if getattr(mapping, "source_type", None) == "OFFICIAL_PROJECT":
            return None
        return OnChainIntelligenceEngine._validate_mapping(mapping)


def mapping(network, mapping_id, decimals, representation="NATIVE"):
    common = dict(
        mapping_id=mapping_id, asset_id=ASSET, binance_symbol="BTC", network_id=network,
        mapping_status="VERIFIED", source_type="OFFICIAL_PROJECT",
        source_url="https://bitcoin.org/", verified_at=(NOW - timedelta(minutes=10)).isoformat(),
        decimals=decimals,
    )
    if network == "solana-mainnet":
        return OnChainAssetMapping(**common, network_family="SOLANA", chain_id="mainnet-beta",
                                   representation="TOKEN", contract_address="4" * 44,
                                   token_standard="SPL_TOKEN")
    if network == "bitcoin-mainnet":
        return OnChainAssetMapping(**common, network_family="UTXO", chain_id="bitcoin-mainnet",
                                   representation="NATIVE", contract_address=None, token_standard=None)
    if network == "ethereum-mainnet":
        return OnChainAssetMapping(**common, network_family="EVM", chain_id="1",
                                   representation="WRAPPED", contract_address="0x" + "1" * 40,
                                   token_standard="ERC20")
    raise AssertionError(network)


def observation(asset_mapping, suffix="1"):
    stamp = (NOW - timedelta(minutes=10)).isoformat()
    network = asset_mapping.network_id
    if network == "solana-mainnet":
        provider, finality, reference, tx_hash = "alchemy", "FINALIZED", "commitment=finalized", "2" * 88
        block_hash = "3" * 44
    elif network == "bitcoin-mainnet":
        provider, finality, reference, tx_hash = "alchemy", "CONFIRMED", "confirmations=6", "c" * 64
        block_hash = "d" * 64
    elif network == "xrpl-mainnet":
        provider, finality, reference, tx_hash = "chainstack", "FINALIZED", "validated_ledger=true", "f" * 64
        block_hash = "e" * 64
    else:
        provider, finality, reference, tx_hash = "alchemy", "FINALIZED", "eth_getBlockByNumber:finalized", "0x" + "c" * 64
        block_hash = "0x" + "d" * 64
    return OnChainObservation(
        observation_id=f"{asset_mapping.mapping_id}-observation-{suffix}",
        mapping_id=asset_mapping.mapping_id, asset_id=asset_mapping.asset_id,
        network_id=network, chain_id=asset_mapping.chain_id, provider=provider,
        endpoint_id=f"{provider}:{network}", observation_type="TRANSFER", block_height=100,
        block_hash=block_hash, transaction_hash=tx_hash, block_time=stamp,
        observed_at=stamp, finality=finality, finality_reference=reference,
        scope="anchor:" + asset_mapping.mapping_id,
    )


def event(mapping_obj, *, event_id, amount_raw, tx_hash=None, scope="account:one", status="CANONICAL", event_index=0):
    network = mapping_obj.network_id
    stamp = (NOW - timedelta(minutes=5)).isoformat()
    if network == "solana-mainnet":
        provider, block_hash, transaction_hash = "alchemy", "3" * 44, tx_hash or "2" * 88
    elif network == "bitcoin-mainnet":
        provider, block_hash = "alchemy", "d" * 64
        if isinstance(event_id, str) and __import__("re").fullmatch(r"[0-9a-fA-F]{64}:\d+", event_id):
            transaction_hash = tx_hash or event_id.rsplit(":", 1)[0]
        else:
            transaction_hash = tx_hash or hashlib.sha256(event_id.encode()).hexdigest()
            event_id = f"{transaction_hash}:0"
    elif network == "xrpl-mainnet":
        provider, block_hash, transaction_hash = "chainstack", "e" * 64, tx_hash or "c" * 64
    else:
        provider, block_hash, transaction_hash = "alchemy", "0x" + "d" * 64, tx_hash or "0x" + "c" * 64
    return NormalizedTransferEvent(
        event_id=event_id, network_id=network, provider=provider, scope=scope,
        asset_id=mapping_obj.asset_id, mapping_id=mapping_obj.mapping_id,
        transaction_hash=transaction_hash, block_number=100, block_hash=block_hash,
        event_index=event_index, from_address="sender-1", to_address="receiver-1",
        amount_raw=amount_raw, decimals=mapping_obj.decimals, block_time=stamp,
        observed_at=stamp, canonical_status=status, provenance="deterministic-test",
    )


class OnChainTransferAggregatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "onchain.sqlite3")
        self.mapping_store = OnChainStore(path, SyntheticAggregationMappingEngine(
            {"bitcoin-mainnet": 86400, "ethereum-mainnet": 86400, "solana-mainnet": 86400, "xrpl-mainnet": 86400},
            minimum_confirmations_by_network={"bitcoin-mainnet": 6},
            receipt_signing_key=b"test-only-onchain-receipt-key-32-bytes-minimum",
            receipt_key_id="test-key-v1"))
        self.ingestion_store = OnChainIngestionStore(path)
        self.btc = mapping("bitcoin-mainnet", "btc-native-v1", 8)
        self.wbtc = mapping("ethereum-mainnet", "wbtc-ethereum-v1", 18, "WRAPPED")
        self.sol = mapping("solana-mainnet", "sol-btc-v1", 8, "TOKEN")
        self.decision = eligibility()
        seed_accepted_observation_page(
            self.ingestion_store, self.mapping_store, self.decision,
            self.btc, observation(self.btc),
        )
        seed_accepted_observation_page(
            self.ingestion_store, self.mapping_store, self.decision,
            self.wbtc, observation(self.wbtc),
        )
        seed_accepted_observation_page(
            self.ingestion_store, self.mapping_store, self.decision,
            self.sol, observation(self.sol),
        )
        self.aggregator = OnChainTransferAggregator(
            self.mapping_store,
            minimum_amount_by_mapping={"btc-native-v1": "0.75", "wbtc-ethereum-v1": "0.75", "sol-btc-v1": "0.75"},
            eligibility_max_age_seconds=300, identity_proof_max_age_seconds=900,
        )

    def bind_and_sign_events(self, events):
        from layer1.onchain_providers import (
            ProviderResponseReceipt, _ACTIVE_PAGE_RECEIPTS,
            _approved_endpoint_profile_sha256,
            _capture_provider_run_receipts, drain_provider_run_receipts,
        )
        events = tuple(events)
        if not events:
            raise ValueError("test page must contain events")
        first = events[0]
        identity = (first.network_id, first.provider, first.scope)
        if any((row.network_id, row.provider, row.scope) != identity for row in events):
            raise ValueError("test helper creates one page per provider scope")
        receipt_method = {
            "bitcoin-mainnet": "getblockheader",
            "ethereum-mainnet": "eth_getLogs",
            "bnb-smart-chain-mainnet": "eth_getLogs",
            "solana-mainnet": "getTransactionsForAddress",
            "xrpl-mainnet": "account_tx",
        }[first.network_id]
        receipt = ProviderResponseReceipt(
            sequence=1, provider=first.provider, network_id=first.network_id,
            method=receipt_method, request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=128, http_status=200,
            received_at=NOW.isoformat(),
            endpoint_profile_sha256=_approved_endpoint_profile_sha256(first.provider, first.network_id),
        )
        @_capture_provider_run_receipts
        def captured():
            _ACTIVE_PAGE_RECEIPTS.get().append(receipt)
            return drain_provider_run_receipts()
        blocks = {}
        for row in events:
            blocks[(row.network_id, row.provider, row.scope, row.block_number)] = {
                "network_id": row.network_id, "provider": row.provider, "scope": row.scope,
                "block_number": row.block_number, "block_hash": row.block_hash,
                "block_time": row.block_time,
            }
        self.ingestion_store.commit_page(
            "signed-test-page", {"next": None}, events, expected_cursor=None,
            scope_identity=identity, canonical_blocks=tuple(blocks.values()),
            provider_receipts=captured(),
        )
        self.mapping_store.engine.sign_pending_ingestion_pages(self.ingestion_store)

    def bind_events(self, events, *, persist_events=True, persist_blocks=True):
        blocks = {}
        for row in events:
            blocks[(row.network_id, row.provider, row.scope, row.block_number)] = {
                "network_id": row.network_id, "provider": row.provider, "scope": row.scope,
                "block_number": row.block_number, "block_hash": row.block_hash,
                "block_time": row.block_time,
            }
        self.ingestion_store.commit_page(
            "test-block-journal", {"test": True}, tuple(events) if persist_events else (),
            canonical_blocks=tuple(blocks.values()) if persist_blocks else (), expected_cursor=self.ingestion_store.get_checkpoint("test-block-journal"))
        self.aggregator.bind_ingestion_store(self.ingestion_store)

    def tearDown(self):
        self.ingestion_store.close()
        self.mapping_store.close()
        self.tmp.cleanup()

    def test_aggregation_uses_bounded_mapping_lookup_not_list_materializer(self):
        original_list = self.mapping_store.list_verified_mappings
        self.mapping_store.list_verified_mappings = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("unbounded mapping materializer must not be used")
        )
        try:
            aggregator = OnChainTransferAggregator(
                self.mapping_store,
                minimum_amount_by_mapping={
                    "btc-native-v1": "0.75", "wbtc-ethereum-v1": "0.75", "sol-btc-v1": "0.75",
                },
                eligibility_max_age_seconds=300, identity_proof_max_age_seconds=900,
            )
            rows = [event(self.btc, event_id="btc-out:0", amount_raw="100000000")]
            self.bind_events(rows)
            aggregator.bind_ingestion_store(self.ingestion_store)
            result = aggregator.aggregate(rows, {ASSET: self.decision}, now=NOW)
            self.assertEqual(len(result.network_summaries), 1)
            self.assertEqual(result.network_summaries[0].mapping_id, "btc-native-v1")
        finally:
            self.mapping_store.list_verified_mappings = original_list

    def test_groups_asset_across_networks_but_keeps_units_and_thresholds_network_specific(self):
        events = [
            event(self.btc, event_id="btc-out:0", amount_raw="100000000"),
            event(self.wbtc, event_id="0x" + "c" * 64 + ":1", amount_raw="500000000000000000", event_index=1),
        ]
        self.bind_events(events)
        result = self.aggregator.aggregate(events, {ASSET: self.decision}, now=NOW)
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(result.assets[0].network_count, 2)
        by_network = {row.network_id: row for row in result.network_summaries}
        self.assertEqual(by_network["bitcoin-mainnet"].total_amount, "1")
        self.assertTrue(by_network["bitcoin-mainnet"].threshold_met)
        self.assertEqual(by_network["ethereum-mainnet"].total_amount, "0.5")
        self.assertFalse(by_network["ethereum-mainnet"].threshold_met)
        self.assertIsNone(result.cross_network_total_amount)
        self.assertEqual(len(result.qualifying_network_summaries), 1)
        self.assertEqual(len(result.qualifying_assets), 1)
        self.assertEqual(result.assets[0].observation_count, 2)
        self.assertRegex(result.network_summaries[0].summary_id, r"^[0-9a-f]{64}$")

    def test_deduplicates_same_xrpl_payment_across_account_scopes_but_not_distinct_evm_logs(self):
        xrpl = OnChainAssetMapping(
            "xrpl-btc-v1", ASSET, "BTC", "xrpl-mainnet", "XRPL", "xrpl-mainnet",
            "TOKEN", None, "XRPL_ISSUED_CURRENCY", 8, "VERIFIED", "OFFICIAL_PROJECT",
            "https://xrpl.org", (NOW - timedelta(minutes=10)).isoformat(),
            issuer_address="rhub8VRN55s94qWKDv6jmDy1pUykJzF3wq", issued_currency="BTC")
        xrpl_obs = observation(xrpl)
        seed_accepted_observation_page(
            self.ingestion_store, self.mapping_store, self.decision, xrpl, xrpl_obs,
        )
        aggregator = OnChainTransferAggregator(
            self.mapping_store,
            minimum_amount_by_mapping={"btc-native-v1": "0.1", "wbtc-ethereum-v1": "0.1", "sol-btc-v1": "0.1", "xrpl-btc-v1": "0.1"},
            eligibility_max_age_seconds=300, identity_proof_max_age_seconds=900)
        pay = event(xrpl, event_id="f" * 64, tx_hash="f" * 64, amount_raw="25000000")
        pay2 = NormalizedTransferEvent(**{**pay.__dict__, "scope": "account:two", "observed_at": NOW.isoformat()})
        evm1 = event(self.wbtc, event_id="0x" + "c" * 64 + ":1", amount_raw="100000000000000000", event_index=1)
        evm2 = event(self.wbtc, event_id="0x" + "c" * 64 + ":2", amount_raw="200000000000000000", event_index=2)
        self.bind_events([pay, pay2, evm1, evm2])
        aggregator.bind_ingestion_store(self.ingestion_store)
        result = aggregator.aggregate([pay, pay2, evm1, evm2], {ASSET: self.decision}, now=NOW)
        rows = {row.mapping_id: row for row in result.network_summaries}
        self.assertEqual(rows["xrpl-btc-v1"].transfer_count, 1)
        self.assertEqual(rows["xrpl-btc-v1"].total_amount, "0.25")
        self.assertEqual(rows["wbtc-ethereum-v1"].transfer_count, 2)
        self.assertEqual(rows["wbtc-ethereum-v1"].total_amount, "0.3")
        self.assertEqual(result.deduplicated_events, 1)

    def test_binance_spot_eligibility_is_mandatory_and_fresh(self):
        event_row = event(self.btc, event_id="btc-out:0", amount_raw="100000000")
        for decision in (
            EligibilityDecision("INELIGIBLE", ASSET, "BTC"),
            eligibility(identity_proof_status="UNVERIFIED"),
            eligibility(source="https://example.com/exchangeInfo"),
            eligibility(verified_at=(NOW - timedelta(hours=2)).isoformat()),
            eligibility(identity_proof_source_timestamp=(NOW - timedelta(hours=2)).isoformat()),
        ):
            with self.subTest(decision=decision):
                self.bind_events([event_row])
                result = self.aggregator.aggregate([event_row], {ASSET: decision}, now=NOW)
                self.assertEqual(result.network_summaries, ())
                self.assertGreaterEqual(result.rejected_events, 1)

    def test_missing_eligibility_decision_does_not_emit_a_signal(self):
        rows = [event(self.btc, event_id="btc-out:0", amount_raw="100000000")]
        self.bind_events(rows)
        result = self.aggregator.aggregate(rows, {}, now=NOW)
        self.assertEqual(result.network_summaries, ())
        self.assertEqual(result.rejected_events, 1)

    def test_noncanonical_events_are_excluded(self):
        rows = [event(self.btc, event_id="btc-out:0", amount_raw="100000000", status="REORGED")]
        self.bind_events(rows)
        result = self.aggregator.aggregate(rows, {ASSET: self.decision}, now=NOW)
        self.assertEqual(result.network_summaries, ())
        self.assertEqual(result.rejected_events, 1)

    def test_wrong_mapping_decimals_or_malformed_raw_amount_fail_closed(self):
        rows = [
            event(self.btc, event_id="bad-decimals", amount_raw="100000000").__class__(
                **{**event(self.btc, event_id="bad-decimals", amount_raw="100000000").__dict__, "decimals": 18}),
            event(self.btc, event_id="bad-raw", amount_raw="1.2"),
            NormalizedTransferEvent(**{**event(self.btc, event_id="wrong-asset", amount_raw="100").__dict__, "asset_id": "coingecko:other"}),
        ]
        for row in rows:
            with self.subTest(row=row.event_id):
                self.bind_events([row], persist_events=(row.amount_raw != "1.2"))
                with self.assertRaises(ValueError):
                    self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)

    def test_thresholds_must_be_explicit_and_positive(self):
        with self.assertRaises(ValueError):
            OnChainTransferAggregator(self.mapping_store, minimum_amount_by_mapping={"btc-native-v1": "0.1"})
        with self.assertRaises(ValueError):
            OnChainTransferAggregator(self.mapping_store, minimum_amount_by_mapping={
                "btc-native-v1": "0", "wbtc-ethereum-v1": "0.1", "sol-btc-v1": "0.1"})
        with self.assertRaises(ValueError):
            OnChainTransferAggregator(self.mapping_store, minimum_amount_by_mapping={
                "btc-native-v1": "0.1", "wbtc-ethereum-v1": "0.1", "sol-btc-v1": "0.1", "unknown": "0.1"})

    def test_rejects_thresholds_that_could_expand_beyond_bounded_amount_output(self):
        for unsafe in ("1e256", "1e-37"):
            with self.subTest(threshold=unsafe):
                with self.assertRaisesRegex(ValueError, "bounded decimal amount"):
                    OnChainTransferAggregator(self.mapping_store, minimum_amount_by_mapping={
                        "btc-native-v1": unsafe, "wbtc-ethereum-v1": "0.1", "sol-btc-v1": "0.1"})
        with self.assertRaisesRegex(ValueError, "decimal amount"):
            OnChainTransferAggregator(self.mapping_store, minimum_amount_by_mapping={
                "btc-native-v1": "9" * 257, "wbtc-ethereum-v1": "0.1", "sol-btc-v1": "0.1"})

    def test_solana_instruction_identity_preserves_multiple_transfers_in_one_transaction(self):
        signature = "2" * 88
        first = event(self.sol, event_id=f"{signature}:outer:0", tx_hash=signature,
                      amount_raw="100000000", event_index=None)
        second = event(self.sol, event_id=f"{signature}:inner:1:0", tx_hash=signature,
                       amount_raw="200000000", event_index=None, scope="address:second")
        self.bind_events([first, second])
        result = self.aggregator.aggregate([first, second], {ASSET: self.decision}, now=NOW)
        sol = next(row for row in result.network_summaries if row.mapping_id == "sol-btc-v1")
        self.assertEqual(sol.transfer_count, 2)
        self.assertEqual(sol.total_amount, "3")
        self.assertEqual(result.deduplicated_events, 0)

    def test_malformed_network_event_identity_is_rejected(self):
        row = event(self.btc, event_id="well-formed", amount_raw="100000000")
        row = NormalizedTransferEvent(**{**row.__dict__, "event_id": "not-a-txid:vout"})
        self.bind_events([row])
        with self.assertRaisesRegex(ValueError, "identity does not match"):
            self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)

    def test_transaction_event_index_must_match_stable_event_identity(self):
        row = event(self.btc, event_id="a" * 64 + ":0", amount_raw="100000000", event_index=1)
        self.bind_events([row])
        with self.assertRaisesRegex(ValueError, "event index does not match"):
            self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)

    def test_incomplete_bitcoin_input_attribution_is_not_counted_as_one_sender(self):
        row = event(self.btc, event_id="a" * 64 + ":0", amount_raw="100000000")
        row = NormalizedTransferEvent(**{**row.__dict__, "from_address": None,
                                         "from_addresses": ("source-a", "source-b"),
                                         "from_addresses_complete": False})
        self.bind_events([row])
        result = self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)
        self.assertEqual(result.network_summaries[0].unique_source_address_count, 0)

    def test_duplicate_event_with_conflicting_economic_payload_is_rejected(self):
        first = event(self.btc, event_id="same-id", amount_raw="100000000")
        conflicting = NormalizedTransferEvent(**{**first.__dict__, "scope": "account:two", "amount_raw": "200000000"})
        self.bind_events([first, conflicting])
        with self.assertRaisesRegex(ValueError, "conflicting duplicate"):
            self.aggregator.aggregate([first, conflicting], {ASSET: self.decision}, now=NOW)

    def test_unpersisted_in_memory_event_cannot_be_injected_into_aggregation(self):
        row = event(self.btc, event_id="not-stored", amount_raw="100000000")
        self.aggregator.bind_ingestion_store(self.ingestion_store)
        result = self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)
        self.assertIn(("EVENT_NOT_PERSISTED", 1), result.rejection_counts)

    def test_missing_or_mismatched_canonical_block_journal_excludes_event(self):
        row = event(self.btc, event_id="journal-check", amount_raw="100000000")
        self.bind_events([row], persist_blocks=False)
        missing = self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)
        self.assertIn(("CANONICAL_BLOCK_EVIDENCE_MISSING", 1), missing.rejection_counts)
        self.ingestion_store.commit_page("wrong-block", {"next": None}, (), canonical_blocks=(
            {"network_id": row.network_id, "provider": row.provider, "scope": row.scope,
             "block_number": row.block_number, "block_hash": "e" * 64,
             "block_time": row.block_time},
        ), expected_cursor=self.ingestion_store.get_checkpoint("wrong-block"))
        mismatch = self.aggregator.aggregate([row], {ASSET: self.decision}, now=NOW)
        self.assertIn(("CANONICAL_BLOCK_HASH_MISMATCH", 1), mismatch.rejection_counts)

    def test_stale_or_future_events_are_excluded(self):
        stale = event(self.btc, event_id="stale", amount_raw="100000000")
        stale = NormalizedTransferEvent(**{**stale.__dict__, "block_time": (NOW - timedelta(days=2)).isoformat()})
        future = event(self.btc, event_id="future", amount_raw="100000000")
        future = NormalizedTransferEvent(**{**future.__dict__, "block_time": (NOW + timedelta(hours=1)).isoformat()})
        self.bind_events([stale, future])
        result = self.aggregator.aggregate([stale, future], {ASSET: self.decision}, now=NOW)
        self.assertEqual(result.network_summaries, ())
        self.assertEqual(result.rejected_events, 2)

    def test_real_aggregator_result_flows_into_candidate_as_non_scoring_corroboration(self):
        row = event(self.btc, event_id="end-to-end-btc", amount_raw="100000000")
        self.bind_and_sign_events([row])
        current = datetime.now(timezone.utc)
        current_eligibility = eligibility(current.isoformat())
        result = self.aggregator.aggregate_store(
            self.ingestion_store, {ASSET: current_eligibility}, now=current)
        identity = AssetIdentity(ASSET, "Bitcoin", "BTC", "USDT")
        market = MarketObservation(ASSET, "binance_spot", "/ticker", current.isoformat(), price=65000)
        builder = CandidateDiscoveryFilteringEngine()
        base = builder.build(identity, current_eligibility, [market], [], [])
        corroborated = builder.build(
            identity, current_eligibility, [market], [], [], onchain_aggregation=result)
        self.assertEqual(base.candidate_id, corroborated.candidate_id)
        self.assertEqual(corroborated.state, "READY_FOR_RESEARCH")
        self.assertEqual(len(corroborated.onchain_transfer_summary_ids), 1)

    def test_aggregate_store_rejects_events_from_unsigned_ingestion_pages(self):
        row = event(self.btc, event_id="unsigned-page-event", amount_raw="100000000")
        self.bind_events([row])

        with self.assertRaisesRegex(ValueError, "page acceptance"):
            self.aggregator.aggregate_store(
                self.ingestion_store, {ASSET: self.decision}, now=NOW)

    def test_aggregate_store_rejects_tampered_page_acceptance_signature(self):
        row = event(self.btc, event_id="tampered-acceptance-event", amount_raw="100000000")
        self.bind_and_sign_events([row])
        self.ingestion_store.conn.execute(
            "UPDATE layer1_onchain_ingestion_page_acceptances SET signature=?",
            ("0" * 64,),
        )
        self.ingestion_store.conn.commit()

        with self.assertRaisesRegex(ValueError, "page acceptance"):
            self.aggregator.aggregate_store(
                self.ingestion_store, {ASSET: self.decision}, now=NOW)

    def test_aggregate_store_enforces_one_shared_scratch_budget(self):
        row = event(self.btc, event_id="budgeted-btc-out:0", amount_raw="100000000")
        self.bind_and_sign_events([row])
        aggregator = OnChainTransferAggregator(
            self.mapping_store,
            minimum_amount_by_mapping={"btc-native-v1": "0.75", "wbtc-ethereum-v1": "0.75", "sol-btc-v1": "0.75"},
            eligibility_max_age_seconds=300, identity_proof_max_age_seconds=900,
            max_scratch_bytes=64 * 1024,
        )
        result = aggregator.aggregate_store(
            self.ingestion_store, {ASSET: self.decision}, now=NOW,
        )
        self.assertEqual(result.network_summaries[0].transfer_count, 1)

    def test_aggregate_store_reads_only_canonical_events(self):
        good = event(self.btc, event_id="btc-out:0", amount_raw="100000000")
        bad = event(self.btc, event_id="btc-out:1", amount_raw="100000000", status="REORGED")
        self.bind_and_sign_events([good])
        self.ingestion_store.commit_page("reorged-test-page", {"next": None}, [bad], canonical_blocks=(
            {"network_id": bad.network_id, "provider": bad.provider, "scope": bad.scope,
             "block_number": bad.block_number, "block_hash": bad.block_hash, "block_time": bad.block_time},
        ), expected_cursor=self.ingestion_store.get_checkpoint("reorged-test-page"))
        result = self.aggregator.aggregate_store(self.ingestion_store, {ASSET: self.decision}, now=NOW)
        self.assertEqual(result.network_summaries[0].transfer_count, 1)


if __name__ == "__main__":
    unittest.main()


class IngestionPageKeysetIterationTests(unittest.TestCase):
    def test_page_identity_iteration_reads_large_history_in_bounded_batches(self):
        from layer1.onchain_aggregation import iter_ingestion_pages

        rows = [(f"cursor-{index}", f"page-{index:04d}") for index in range(237)]

        class Store:
            def __init__(self): self.calls = []
            def list_ingestion_pages(self, *, limit, after_page_id):
                self.calls.append((limit, after_page_id))
                start = 0 if after_page_id is None else int(after_page_id.removeprefix("page-")) + 1
                return tuple(rows[start:start + limit])

        store = Store()
        result = tuple(iter_ingestion_pages(store, page_size=100))

        self.assertEqual(result, tuple(rows))
        self.assertEqual(store.calls, [
            (100, None), (100, "page-0099"), (100, "page-0199"),
        ])

    def test_page_identity_iteration_rejects_non_advancing_keyset(self):
        from layer1.onchain_aggregation import iter_ingestion_pages

        class Store:
            def list_ingestion_pages(self, *, limit, after_page_id):
                return (("cursor", "same-page"),)

        iterator = iter_ingestion_pages(Store(), page_size=1)
        self.assertEqual(next(iterator), ("cursor", "same-page"))
        with self.assertRaisesRegex(RuntimeError, "did not advance"):
            next(iterator)


class CanonicalEventKeysetIterationTests(unittest.TestCase):
    def test_canonical_event_iteration_reads_large_history_in_bounded_batches(self):
        from layer1.onchain_aggregation import iter_all_events

        events = [type("Event", (), {"network_id": "network", "block_number": i,
                  "transaction_hash": f"tx-{i:04d}", "event_id": f"event-{i:04d}",
                  "provider": "provider", "scope": "scope"})() for i in range(237)]
        cursors = [
            (event.network_id, event.block_number, event.transaction_hash,
             event.event_id, event.provider, event.scope) for event in events
        ]

        class Store:
            def __init__(self): self.calls = []
            def event_page_cursor(self, event):
                index = events.index(event)
                return cursors[index]
            def list_all_events_page(self, *, canonical_only, limit, after):
                self.calls.append((canonical_only, limit, after))
                start = 0 if after is None else cursors.index(after) + 1
                return events[start:start + limit]

        store = Store()
        result = tuple(iter_all_events(store, page_size=100))
        self.assertEqual(result, tuple(events))
        self.assertEqual(len(store.calls), 3)
        self.assertEqual([call[1] for call in store.calls], [100, 100, 100])

    def test_canonical_event_iteration_defaults_to_single_row_for_payload_memory_bound(self):
        from layer1.onchain_aggregation import iter_all_events

        events = [type("Event", (), {"network_id": "network", "block_number": i,
                  "transaction_hash": f"tx-{i}", "event_id": f"event-{i}",
                  "provider": "provider", "scope": "scope"})() for i in range(3)]
        cursors = [
            (event.network_id, event.block_number, event.transaction_hash,
             event.event_id, event.provider, event.scope) for event in events
        ]

        class Store:
            def __init__(self): self.calls = []
            def event_page_cursor(self, event): return cursors[events.index(event)]
            def list_all_events_page(self, *, canonical_only, limit, after):
                self.calls.append(limit)
                start = 0 if after is None else cursors.index(after) + 1
                return events[start:start + limit]

        store = Store()
        self.assertEqual(tuple(iter_all_events(store)), tuple(events))
        self.assertEqual(store.calls, [1, 1, 1, 1])

    def test_canonical_event_iteration_rejects_non_advancing_keyset(self):
        from layer1.onchain_aggregation import iter_all_events
        event = type("Event", (), {"network_id": "network", "block_number": 0,
                  "transaction_hash": "tx", "event_id": "event",
                  "provider": "provider", "scope": "scope"})()
        cursor = ("network", 0, "tx", "event", "provider", "scope")

        class Store:
            def event_page_cursor(self, _event): return cursor
            def list_all_events_page(self, **kwargs): return [event]

        iterator = iter_all_events(Store(), page_size=1)
        self.assertIs(next(iterator), event)
        with self.assertRaisesRegex(RuntimeError, "did not advance"):
            next(iterator)


class AggregationScratchBudgetTests(unittest.TestCase):
    def test_shared_budget_applies_sqlite_page_limit_across_databases(self):
        from layer1.onchain_aggregation import (
            AggregationScratchBudget, AggregationScratchBudgetExceeded,
            AcceptedEventKeyIndex, AggregationEventSpool,
        )
        with AggregationScratchBudget(64 * 1024) as budget:
            with AcceptedEventKeyIndex(scratch_budget=budget) as index:
                with AggregationEventSpool(scratch_budget=budget) as spool:
                    self.assertEqual(len(budget.database_paths), 2)
                    self.assertLessEqual(budget.used_bytes(), budget.max_bytes)
                    self.assertTrue(index.add_many([]) is None)
                    self.assertLessEqual(budget.used_bytes(), budget.max_bytes)
                    self.assertEqual(spool.connection.execute("PRAGMA max_page_count").fetchone()[0] *
                                     spool.connection.execute("PRAGMA page_size").fetchone()[0] <=
                                     budget.max_bytes, True)

    def test_scratch_budget_stops_sqlite_growth_before_combined_files_exceed_cap(self):
        from layer1.onchain_aggregation import (
            AggregationScratchBudget, AggregationScratchBudgetExceeded, AcceptedEventKeyIndex,
        )
        with AggregationScratchBudget(32 * 1024) as budget:
            with AcceptedEventKeyIndex(scratch_budget=budget) as index:
                with self.assertRaises(AggregationScratchBudgetExceeded):
                    for number in range(1000):
                        token = f"event-{number}-" + ("x" * 1800)
                        index.add_many([(token, "network", "provider", "scope")])
                self.assertLessEqual(budget.used_bytes(), budget.max_bytes)

    def test_combined_scratch_budget_limits_index_growth_after_spool_is_allocated(self):
        from layer1.onchain_aggregation import (
            AggregationScratchBudget, AggregationScratchBudgetExceeded,
            AcceptedEventKeyIndex, AggregationEventSpool,
        )
        with AggregationScratchBudget(64 * 1024) as budget:
            with AcceptedEventKeyIndex(scratch_budget=budget) as index:
                with AggregationEventSpool(scratch_budget=budget):
                    initial_bytes = budget.used_bytes()
                    exhausted = False
                    for number in range(1000):
                        token = f"combined-{number}-" + ("z" * 1800)
                        try:
                            index.add_many([(token, "network", "provider", "scope")])
                        except AggregationScratchBudgetExceeded:
                            exhausted = True
                            break
                    self.assertTrue(exhausted)
                    self.assertGreater(budget.used_bytes(), initial_bytes)
                    self.assertLessEqual(budget.used_bytes(), budget.max_bytes)

    def test_scratch_budget_rejects_non_positive_or_boolean_limits(self):
        from layer1.onchain_aggregation import AggregationScratchBudget, MAX_AGGREGATION_SCRATCH_BYTES
        for value in (0, -1, True, 1.5, "1024", MAX_AGGREGATION_SCRATCH_BYTES + 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AggregationScratchBudget(value)

    def test_scratch_budget_exhaustion_is_fail_closed(self):
        from layer1.onchain_aggregation import (
            AggregationScratchBudget, AggregationScratchBudgetExceeded,
            AcceptedEventKeyIndex,
        )
        with AggregationScratchBudget(4096) as budget:
            with self.assertRaises(AggregationScratchBudgetExceeded):
                AcceptedEventKeyIndex(scratch_budget=budget)

class AcceptedEventKeyDiskIndexTests(unittest.TestCase):
    def test_scratch_directories_are_removed_when_sqlite_initialization_fails(self):
        import os
        import tempfile
        from unittest.mock import patch
        import layer1.onchain_aggregation as aggregation

        real_temporary_directory = tempfile.TemporaryDirectory
        created_paths = []

        def capture_directory(*args, **kwargs):
            directory = real_temporary_directory(*args, **kwargs)
            created_paths.append(directory.name)
            return directory

        for scratch_type in (aggregation.AcceptedEventKeyIndex, aggregation.AggregationEventSpool):
            with self.subTest(scratch_type=scratch_type.__name__):
                with patch.object(aggregation.tempfile, "TemporaryDirectory", side_effect=capture_directory), \
                     patch.object(aggregation.sqlite3, "connect", side_effect=aggregation.sqlite3.OperationalError("disk unavailable")):
                    with self.assertRaisesRegex(aggregation.sqlite3.OperationalError, "disk unavailable"):
                        scratch_type()
                self.assertTrue(created_paths)
                self.assertFalse(os.path.exists(created_paths[-1]))

    def test_partial_sqlite_connections_are_closed_when_schema_setup_fails(self):
        import os
        import tempfile
        from unittest.mock import MagicMock, patch
        import layer1.onchain_aggregation as aggregation

        real_temporary_directory = tempfile.TemporaryDirectory
        created_paths = []

        def capture_directory(*args, **kwargs):
            directory = real_temporary_directory(*args, **kwargs)
            created_paths.append(directory.name)
            return directory

        for scratch_type in (aggregation.AcceptedEventKeyIndex, aggregation.AggregationEventSpool):
            with self.subTest(scratch_type=scratch_type.__name__):
                connection = MagicMock()
                if scratch_type is aggregation.AcceptedEventKeyIndex:
                    connection.execute.side_effect = [None, None, aggregation.sqlite3.OperationalError("schema failed")]
                else:
                    connection.executescript.side_effect = aggregation.sqlite3.OperationalError("schema failed")
                with patch.object(aggregation.tempfile, "TemporaryDirectory", side_effect=capture_directory), \
                     patch.object(aggregation.sqlite3, "connect", return_value=connection):
                    with self.assertRaisesRegex(aggregation.sqlite3.OperationalError, "schema failed"):
                        scratch_type()
                connection.close.assert_called_once_with()
                self.assertFalse(os.path.exists(created_paths[-1]))

    def test_accepted_event_key_index_is_disk_backed_and_deduplicates_keys(self):
        from layer1.onchain_aggregation import AcceptedEventKeyIndex

        import os
        database_path = None
        with AcceptedEventKeyIndex() as index:
            database_path = index.database_path
            self.assertNotEqual(database_path, ":memory:")
            index.add_many([
                ("event-1", "network-1", "alchemy", "scope-1"),
                ("event-1", "network-1", "alchemy", "scope-1"),
                ("event-2", "network-1", "alchemy", "scope-2"),
            ])
            self.assertTrue(index.contains(("event-1", "network-1", "alchemy", "scope-1")))
            self.assertTrue(index.contains(("event-2", "network-1", "alchemy", "scope-2")))
            self.assertFalse(index.contains(("event-2", "network-1", "alchemy", "scope-1")))
        self.assertFalse(os.path.exists(database_path))
    def test_aggregation_spool_is_disk_backed_deduplicates_and_preserves_summary_hash(self):
        import json
        from decimal import Decimal
        from layer1.onchain_aggregation import AggregationEventSpool, OnChainTransferAggregator

        asset_mapping = mapping("bitcoin-mainnet", "btc-native-v1", 8)
        original = event(asset_mapping, event_id=TX1 + ":0", amount_raw="250000000")
        duplicate = event(asset_mapping, event_id=TX1 + ":0", amount_raw="250000000", scope="account:two")
        spool_path = None
        with AggregationEventSpool() as spool:
            spool_path = spool.database_path
            self.assertNotEqual(spool.database_path, ":memory:")
            self.assertTrue(spool.add(original))
            self.assertFalse(spool.add(duplicate))
            summary = spool.group_summary(
                (ASSET, "bitcoin-mainnet", asset_mapping.mapping_id), asset_mapping, Decimal("1"),
            )

        block_time = __import__("layer1.onchain", fromlist=["_parse_timestamp"])._parse_timestamp(original.block_time).isoformat()
        old_fingerprint = json.dumps({
            "asset_id": ASSET, "network_id": "bitcoin-mainnet", "mapping_id": asset_mapping.mapping_id,
            "decimals": 8,
            "events": [{
                "event_id": original.event_id, "transaction_hash": original.transaction_hash,
                "block_number": original.block_number, "block_hash": original.block_hash,
                "event_index": original.event_index, "from_address": original.from_address,
                "from_addresses": list(original.from_addresses),
                "from_addresses_complete": original.from_addresses_complete,
                "to_address": original.to_address, "amount_raw": original.amount_raw,
                "decimals": original.decimals, "block_time": original.block_time,
            }],
            "block_hashes": [original.block_hash], "transfer_count": 1,
            "total_amount": "2.5", "minimum_amount": "1",
            "first_block_time": block_time, "last_block_time": block_time,
        }, sort_keys=True, separators=(",", ":"))
        self.assertFalse(os.path.exists(spool_path))
        self.assertEqual(summary.summary_id, hashlib.sha256(old_fingerprint.encode()).hexdigest())
        self.assertEqual(summary.transfer_count, 1)
        self.assertEqual(summary.unique_source_address_count, 1)
        self.assertEqual(summary.unique_destination_address_count, 1)
