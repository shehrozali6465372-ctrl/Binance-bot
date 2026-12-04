import hashlib
import unittest
from dataclasses import asdict
from types import SimpleNamespace

from layer1.onchain_evidence_security import (
    build_event_derivation_manifest,
    event_record_locator,
    IsolatedManifestSignerClient,
    SignedEventManifest,
    validate_signed_event_manifest_for_event,
    validate_event_manifest_page,
    verify_signed_event_manifest,
    verify_page_event_manifests,
)
from layer1.onchain_ingestion import NormalizedTransferEvent, OnChainFinalitySnapshot
from layer1.onchain import OnChainAssetMapping
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class EventDerivationManifestBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tx_hash = "0x" + "3" * 64
        self.block_hash = "0x" + "2" * 64
        self.event = NormalizedTransferEvent(
            event_id=f"{self.tx_hash}:0", network_id="ethereum-mainnet",
            provider="alchemy", scope="contract:0x" + "1" * 40,
            asset_id="token:example", mapping_id="mapping-1",
            transaction_hash=self.tx_hash, block_number=100, block_hash=self.block_hash,
            event_index=0, from_address="0x" + "4" * 40,
            to_address="0x" + "5" * 40, amount_raw="12345", decimals=18,
            block_time="2026-12-04T00:00:00+00:00",
            observed_at="2026-12-04T00:00:01+00:00",
            canonical_status="CANONICAL", provenance="alchemy:eth_getLogs",
            finality_snapshot=OnChainFinalitySnapshot(
                version=1, network_id="ethereum-mainnet", status="FINALIZED",
                reference="eth_getBlockByNumber:finalized",
            ),
        )
        self.mapping = OnChainAssetMapping(
            mapping_id="mapping-1", asset_id="token:example", binance_symbol="TEST",
            network_id="ethereum-mainnet", network_family="EVM", chain_id="1",
            representation="TOKEN", contract_address="0x" + "1" * 40,
            token_standard="ERC20", decimals=18, mapping_status="VERIFIED",
            source_type="OFFICIAL_NETWORK", source_url="https://example.invalid/token",
            verified_at="2026-12-04T00:00:00+00:00",
        )
        self.log_receipt = self._receipt(
            "eth_getLogs", "contract:0x" + "1" * 40,
            {"rpc_params": [{"fromBlock": "0x64", "toBlock": "0x64",
                             "address": "0x" + "1" * 40,
                             "topics": ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"]}]}, "a",
        )
        self.header_receipt = self._receipt(
            "eth_getBlockByNumber", "rpc:eth_getBlockByNumber",
            {"rpc_params": ["0x64", False]}, "b",
        )
        self.finality_receipt = self._receipt(
            "eth_getBlockByNumber", "rpc:eth_getBlockByNumber",
            {"rpc_params": ["finalized", False]}, "c",
        )
        self.field_names = {
            "EVENT_PAYLOAD": ("from_address", "to_address", "amount_raw"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "event_index"),
        }
        self.bindings = {
            "EVENT_PAYLOAD": ((self.log_receipt, event_record_locator(self.event)),),
            "CANONICAL_HEADER": ((self.header_receipt, {
                "kind": "evm_block_header", "selector": {
                    "block_number": 100, "block_hash": self.block_hash,
                },
            }),),
            "FINALITY": ((self.finality_receipt, {
                "kind": "evm_finality_checkpoint", "selector": {
                    "network_id": "ethereum-mainnet", "status": "FINALIZED",
                    "reference": "eth_getBlockByNumber:finalized", "finalized_height": 100,
                },
            }),),
            "TRANSACTION_IDENTITY": ((self.header_receipt, {
                "kind": "evm_block_transaction_identity", "selector": {
                    "block_number": 100, "block_hash": self.block_hash,
                    "transaction_hash": self.tx_hash, "event_index": 0,
                },
            }),),
        }

    @staticmethod
    def _receipt(method, scope, parameters, digest_letter, *, encrypted=True, provider="alchemy"):
        return SimpleNamespace(
            provider=provider, network_id="ethereum-mainnet", method=method,
            request_scope=scope, request_sha256=digest_letter * 64,
            response_sha256=(digest_letter.upper() * 64).lower(), response_bytes=128,
            http_status=200, received_at="2026-12-04T00:00:02+00:00",
            endpoint_profile_sha256="f" * 64,
            evidence_object_id=(digest_letter * 64),
            evidence_encryption_key_id="evidence-v1" if encrypted else None,
            request_parameters=parameters,
        )

    def test_builds_complete_manifest_from_explicit_field_to_receipt_bindings(self):
        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        self.assertEqual(manifest.event_id, self.event.event_id)
        self.assertEqual(manifest.network_id, self.event.network_id)
        self.assertEqual(len(manifest.response_references), 4)
        self.assertEqual({item.field_group for item in manifest.field_dependencies}, set(self.field_names) | {"MAPPING_CONTEXT"})
        self.assertEqual(len(manifest.event_projection_sha256), 64)

    def test_rejects_provider_payload_group_that_omits_sender_or_event_index(self):
        fields = dict(self.field_names)
        fields["EVENT_PAYLOAD"] = ("to_address", "amount_raw")
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=fields,
                receipt_bindings_by_group=self.bindings,
            )
        fields = dict(self.field_names)
        fields["TRANSACTION_IDENTITY"] = ("event_id", "transaction_hash")
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=fields,
                receipt_bindings_by_group=self.bindings,
            )

    def test_mapping_record_is_a_distinct_signed_dependency_not_provider_evidence(self):
        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        mapping_dependency = next(
            item for item in manifest.field_dependencies if item.field_group == "MAPPING_CONTEXT"
        )
        self.assertEqual(mapping_dependency.fields, ("mapping_id", "asset_id", "decimals"))
        self.assertEqual(mapping_dependency.response_reference_ids, ())
        self.assertEqual(
            manifest.mapping_record_reference.source_attestation_status,
            "NOT_ESTABLISHED",
        )
        self.assertEqual(
            manifest.mapping_record_reference.mapping_id,
            self.event.mapping_id,
        )

    def test_manifest_round_trip_preserves_mapping_record_digest_and_unverified_status(self):
        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        restored = type(manifest).from_dict(manifest.to_dict())
        self.assertEqual(restored.canonical_bytes, manifest.canonical_bytes)
        self.assertEqual(
            restored.mapping_record_reference.mapping_record_sha256,
            manifest.mapping_record_reference.mapping_record_sha256,
        )
        self.assertEqual(
            restored.mapping_record_reference.source_attestation_status,
            "NOT_ESTABLISHED",
        )

    def test_mapping_record_payload_tampering_and_status_promotion_are_rejected(self):
        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        payload = manifest.to_dict()
        payload["mapping_record_reference"]["mapping_payload"]["decimals"] = 6
        with self.assertRaises(ValueError):
            type(manifest).from_dict(payload)
        payload = manifest.to_dict()
        payload["mapping_record_reference"]["source_attestation_status"] = "VERIFIED"
        with self.assertRaises(ValueError):
            type(manifest).from_dict(payload)

    def test_rejects_mapping_record_identity_or_decimals_mismatch(self):
        from dataclasses import replace
        for altered in (
            replace(self.mapping, mapping_id="another-mapping"),
            replace(self.mapping, asset_id="token:other"),
            replace(self.mapping, network_id="bnb-smart-chain-mainnet"),
            replace(self.mapping, decimals=6),
            replace(self.mapping, contract_address="0x" + "9" * 40),
        ):
            with self.subTest(mapping=altered.mapping_id, asset=altered.asset_id):
                with self.assertRaises(ValueError):
                    build_event_derivation_manifest(
                        self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                        mapping_record=altered, field_names_by_group=self.field_names,
                        receipt_bindings_by_group=self.bindings,
                    )

    def test_bitcoin_manifest_binds_transaction_output_header_and_confirmation_tip(self):
        from layer1.onchain_ingestion import NormalizedTransferEvent, OnChainFinalitySnapshot
        from layer1.onchain import OnChainAssetMapping
        from dataclasses import replace
        txid = "a" * 64
        block_hash = "b" * 64
        address = "1BoatSLRHtKNngkdXEeobR76b53LETtpyT"
        event = NormalizedTransferEvent(
            event_id=f"{txid}:0", network_id="bitcoin-mainnet", provider="alchemy",
            scope=f"address:{address}", asset_id="coingecko:bitcoin",
            mapping_id="btc-native-v1", transaction_hash=txid,
            block_number=100, block_hash=block_hash, event_index=0,
            from_address=None, to_address=address, amount_raw="12345", decimals=8,
            block_time="2026-12-04T00:00:00+00:00", observed_at="2026-12-04T00:00:01+00:00",
            canonical_status="CANONICAL", provenance="alchemy_utxo:transaction:vout",
            from_addresses=(address,), from_addresses_complete=True,
            finality_snapshot=OnChainFinalitySnapshot(
                version=1, network_id="bitcoin-mainnet", status="CONFIRMED",
                reference="confirmations-policy:min=6",
            ),
        )
        mapping = OnChainAssetMapping(
            mapping_id="btc-native-v1", asset_id="coingecko:bitcoin", binance_symbol="BTC",
            network_id="bitcoin-mainnet", network_family="UTXO", chain_id="bitcoin-mainnet",
            representation="NATIVE", contract_address=None, token_standard=None, decimals=8,
            mapping_status="VERIFIED", source_type="OFFICIAL_NETWORK",
            source_url="https://bitcoin.org/", verified_at="2026-12-04T00:00:00+00:00",
        )
        def receipt(method, scope, params, letter):
            return SimpleNamespace(
                provider="alchemy", network_id="bitcoin-mainnet", method=method,
                request_scope=scope, request_sha256=letter * 64,
                response_sha256=letter * 64, response_bytes=128, http_status=200,
                received_at="2026-12-04T00:00:02+00:00",
                endpoint_profile_sha256="f" * 64,
                evidence_object_id=letter * 64, evidence_encryption_key_id="evidence-v1",
                request_parameters=params,
            )
        detail = receipt("GET api/v2/tx", "bitcoin-transaction", {
            "txid": txid, "query": {"spending": "false"},
        }, "a")
        block_hash_receipt = receipt("getblockhash", "rpc:getblockhash", {
            "rpc_params": [100],
        }, "b")
        block_header_receipt = receipt("getblockheader", "rpc:getblockheader", {
            "rpc_params": [block_hash, True],
        }, "c")
        tip_receipt = receipt("getblockcount", "rpc:getblockcount", {
            "rpc_params": [],
        }, "d")
        address_receipt = receipt("GET api/v2/address", "bitcoin-address-page", {
            "address": address, "query": {
                "page": 1, "pageSize": 10, "details": "txs", "from": 99, "to": 103,
            },
        }, "e")
        fields = {
            "EVENT_PAYLOAD": ("from_addresses", "to_address", "amount_raw", "event_index"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "event_index"),
        }
        bindings = {
            "EVENT_PAYLOAD": ((detail, event_record_locator(event)),),
            "CANONICAL_HEADER": (
                (block_hash_receipt, {"kind": "bitcoin_block_hash", "selector": {
                    "height": 100, "block_hash": block_hash,
                }}),
                (block_header_receipt, {"kind": "bitcoin_block_header", "selector": {
                    "height": 100, "block_hash": block_hash,
                }}),
            ),
            "FINALITY": ((tip_receipt, {"kind": "bitcoin_confirmation_tip", "selector": {
                "network_id": "bitcoin-mainnet", "status": "CONFIRMED",
                "tip_height": 105, "minimum_confirmations": 6,
            }}),),
            "TRANSACTION_IDENTITY": ((address_receipt, {"kind": "bitcoin_address_history_transaction", "selector": {
                "address": address, "txid": txid, "block_height": 100,
                "block_hash": block_hash, "confirmations": 6,
            }}),),
        }
        manifest = build_event_derivation_manifest(
            event, parser_id="bitcoin-utxo-output", parser_version="1.0.0",
            mapping_record=mapping, field_names_by_group=fields,
            receipt_bindings_by_group=bindings,
        )
        self.assertEqual(manifest.mapping_record_reference.mapping_id, mapping.mapping_id)
        self.assertEqual(len(manifest.response_references), 5)
        weak_finality = dict(bindings)
        weak_finality["FINALITY"] = ((tip_receipt, {"kind": "bitcoin_confirmation_tip", "selector": {
            "network_id": "bitcoin-mainnet", "status": "CONFIRMED",
            "tip_height": 104, "minimum_confirmations": 6,
        }}),)
        with self.assertRaisesRegex(ValueError, "confirmation tip does not satisfy"):
            build_event_derivation_manifest(
                event, parser_id="bitcoin-utxo-output", parser_version="1.0.0",
                mapping_record=mapping, field_names_by_group=fields,
                receipt_bindings_by_group=weak_finality,
            )

    def test_solana_manifest_binds_instruction_trace_block_signature_order_and_finality(self):
        from dataclasses import replace
        from layer1.onchain import OnChainAssetMapping
        from layer1.onchain_ingestion import (
            NormalizedTransferEvent, OnChainFinalitySnapshot,
            normalize_solana_token_transfer_instructions,
        )
        from layer1.onchain_providers import SolanaAddressTransaction, SOLANA_MAINNET_GENESIS_HASH
        from tests.test_solana_normalization import MINT, WALLET, BLOCKHASH, SIGNATURE, rpc_tx
        block_time = 1796342400
        raw = rpc_tx(slot=300, signature=SIGNATURE).raw
        raw["blockTime"] = block_time
        history = SolanaAddressTransaction(SIGNATURE, 300, block_time, raw, 17)
        event = normalize_solana_token_transfer_instructions(
            history, asset_id="coingecko:usd-coin", mapping_id="sol-usdc-v1",
            mint=MINT, token_standard="SPL_TOKEN", decimals=6,
            monitored_address=WALLET, canonical_block_hash=BLOCKHASH,
            canonical_block_time="2026-12-04T00:00:00+00:00",
            observed_at="2026-12-04T00:00:01+00:00",
        )[0]
        event = replace(event, finality_snapshot=OnChainFinalitySnapshot(
            version=1, network_id="solana-mainnet", status="FINALIZED",
            reference="commitment=finalized",
        ))
        mapping = OnChainAssetMapping(
            mapping_id="sol-usdc-v1", asset_id="coingecko:usd-coin", binance_symbol="USDC",
            network_id="solana-mainnet", network_family="SOLANA", chain_id="mainnet-beta",
            representation="TOKEN", contract_address=MINT, token_standard="SPL_TOKEN",
            decimals=6, mapping_status="VERIFIED", source_type="OFFICIAL_PROJECT",
            source_url="https://solana.com/", verified_at="2026-12-04T00:00:00+00:00",
        )
        def receipt(method, params, letter):
            return SimpleNamespace(
                provider="alchemy", network_id="solana-mainnet", method=method,
                request_scope=f"rpc:{method}", request_sha256=letter * 64,
                response_sha256=letter * 64, response_bytes=128, http_status=200,
                received_at="2026-12-04T00:00:02+00:00", endpoint_profile_sha256="f" * 64,
                evidence_object_id=letter * 64, evidence_encryption_key_id="evidence-v1",
                request_parameters={"rpc_params": params},
            )
        genesis = receipt("getGenesisHash", [], "1")
        finalized_slot = receipt("getSlot", [{"commitment": "finalized"}], "2")
        produced_slots = receipt("getBlocks", [300, 304, {"commitment": "finalized"}], "3")
        block_config = {
            "commitment": "finalized", "transactionDetails": "signatures",
            "rewards": False, "maxSupportedTransactionVersion": 1,
        }
        block = receipt("getBlock", [300, block_config], "4")
        page_config = {
            "transactionDetails": "full", "sortOrder": "desc", "limit": 100,
            "commitment": "finalized", "encoding": "json",
            "maxSupportedTransactionVersion": 1,
            "filters": {"status": "succeeded", "tokenAccounts": "balanceChanged",
                        "slot": {"gte": 300, "lte": 304}},
        }
        address_page = receipt("getTransactionsForAddress", [WALLET, page_config], "5")
        fields = {
            "EVENT_PAYLOAD": ("from_address", "to_address", "amount_raw", "provenance"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "block_number"),
        }
        bindings = {
            "EVENT_PAYLOAD": ((address_page, event_record_locator(event)),),
            "CANONICAL_HEADER": (
                (produced_slots, {"kind": "solana_produced_slots_range", "selector": {
                    "start_slot": 300, "end_slot": 304, "produced_slot": 300,
                }}),
                (block, {"kind": "solana_block_header", "selector": {
                    "slot": 300, "block_hash": BLOCKHASH,
                    "signature": SIGNATURE, "transaction_index": 17,
                }}),
            ),
            "FINALITY": (
                (genesis, {"kind": "solana_network_genesis", "selector": {
                    "network_id": "solana-mainnet", "genesis_hash": SOLANA_MAINNET_GENESIS_HASH,
                }}),
                (finalized_slot, {"kind": "solana_finalized_slot", "selector": {
                    "network_id": "solana-mainnet", "commitment": "finalized", "finalized_slot": 310,
                }}),
            ),
            "TRANSACTION_IDENTITY": ((address_page, {
                "kind": "solana_address_history_transaction", "selector": {
                    "address": WALLET, "signature": SIGNATURE,
                    "slot": 300, "transaction_index": 17,
                },
            }),),
        }
        manifest = build_event_derivation_manifest(
            event, parser_id="solana-spl-instruction", parser_version="1.0.0",
            mapping_record=mapping, field_names_by_group=fields,
            receipt_bindings_by_group=bindings,
        )
        self.assertEqual(manifest.mapping_record_reference.mapping_id, mapping.mapping_id)
        self.assertEqual(len(manifest.response_references), 6)

    def test_xrpl_manifest_binds_validated_account_tx_ledger_header_and_server_head(self):
        from dataclasses import replace
        from datetime import datetime
        from layer1.onchain import OnChainAssetMapping
        from layer1.onchain_ingestion import OnChainFinalitySnapshot, normalize_xrpl_payment
        from tests.test_onchain_xrpl_worker import (
            record as make_xrpl_record, ACCOUNT, ISSUER, MAPPING_ID, BLOCK_HASH,
        )
        raw_record = make_xrpl_record(ledger=501, ledger_hash=BLOCK_HASH)
        block_time = raw_record.close_time_iso.replace("Z", "+00:00")
        event = normalize_xrpl_payment(
            raw_record, monitored_account=ACCOUNT, asset_id="coingecko:usd-coin",
            mapping_id=MAPPING_ID, issuer_address=ISSUER, issued_currency="USD",
            decimals=6, canonical_ledger_hash=BLOCK_HASH.lower(),
            block_time=block_time, observed_at="2026-12-04T00:00:01+00:00",
            scope=f"account:{ACCOUNT}:mapping:{MAPPING_ID}", provider="chainstack",
        )
        event = replace(event, finality_snapshot=OnChainFinalitySnapshot(
            version=1, network_id="xrpl-mainnet", status="FINALIZED", reference="validated=true",
        ))
        mapping = OnChainAssetMapping(
            mapping_id=MAPPING_ID, asset_id="coingecko:usd-coin", binance_symbol="USDC",
            network_id="xrpl-mainnet", network_family="XRPL", chain_id="xrpl-mainnet",
            representation="TOKEN", contract_address=None, token_standard="XRPL_ISSUED_CURRENCY",
            decimals=6, mapping_status="VERIFIED", source_type="OFFICIAL_PROJECT",
            source_url="https://xrpl.org/", verified_at="2026-12-04T00:00:00+00:00",
            issuer_address=ISSUER, issued_currency="USD",
        )
        def receipt(method, params, letter):
            return SimpleNamespace(
                provider="chainstack", network_id="xrpl-mainnet", method=method,
                request_scope={"account_tx": "account-transactions", "ledger": "canonical-ledger-header",
                               "server_info": "validated-ledger-health"}[method],
                request_sha256=letter * 64, response_sha256=letter * 64,
                response_bytes=128, http_status=200,
                received_at="2026-12-04T00:00:02+00:00", endpoint_profile_sha256="f" * 64,
                evidence_object_id=letter * 64, evidence_encryption_key_id="evidence-v1",
                request_parameters=params,
            )
        account_tx = receipt("account_tx", {
            "account": ACCOUNT, "ledger_index_min": 500, "ledger_index_max": 502,
            "limit": 10, "forward": False, "binary": False, "api_version": 2,
        }, "1")
        ledger = receipt("ledger", {
            "ledger_index": 501, "transactions": False, "expand": False,
        }, "2")
        server_info = receipt("server_info", {}, "3")
        fields = {
            "EVENT_PAYLOAD": ("from_address", "to_address", "amount_raw", "provenance"),
            "CANONICAL_HEADER": ("block_number", "block_hash", "block_time"),
            "FINALITY": ("finality_snapshot",),
            "TRANSACTION_IDENTITY": ("event_id", "transaction_hash", "event_index"),
        }
        bindings = {
            "EVENT_PAYLOAD": ((account_tx, event_record_locator(event)),),
            "CANONICAL_HEADER": ((ledger, {"kind": "xrpl_validated_ledger_header", "selector": {
                "ledger_index": 501, "ledger_hash": BLOCK_HASH.lower(),
                "parent_hash": "c" * 64,
                "close_time": int(datetime.fromisoformat(block_time).timestamp()) - 946684800,
                "validated": True,
            }}),),
            "FINALITY": ((server_info, {"kind": "xrpl_validated_server_head", "selector": {
                "network_id": "xrpl-mainnet", "status": "AVAILABLE",
                "finality": "FINALIZED", "validated_head_height": 502,
            }}),),
            "TRANSACTION_IDENTITY": ((account_tx, {"kind": "xrpl_account_history_transaction", "selector": {
                "account": ACCOUNT, "transaction_hash": event.transaction_hash,
                "ledger_index": event.block_number, "transaction_index": event.event_index,
                "validated": True,
            }}),),
        }
        manifest = build_event_derivation_manifest(
            event, parser_id="xrpl-validated-payment", parser_version="1.0.0",
            mapping_record=mapping, field_names_by_group=fields,
            receipt_bindings_by_group=bindings,
        )
        self.assertEqual(manifest.mapping_record_reference.mapping_id, MAPPING_ID)
        self.assertEqual(len(manifest.response_references), 4)
        weak_finality = dict(bindings)
        weak_finality["FINALITY"] = ((server_info, {"kind": "xrpl_validated_server_head", "selector": {
            "network_id": "xrpl-mainnet", "status": "AVAILABLE",
            "finality": "FINALIZED", "validated_head_height": 500,
        }}),)
        with self.assertRaisesRegex(ValueError, "validated server head does not cover"):
            build_event_derivation_manifest(
                event, parser_id="xrpl-validated-payment", parser_version="1.0.0",
                mapping_record=mapping, field_names_by_group=fields,
                receipt_bindings_by_group=weak_finality,
            )

    def test_rejects_missing_field_group_even_when_other_receipts_exist(self):
        bindings = dict(self.bindings)
        bindings.pop("FINALITY")
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=self.field_names,
                receipt_bindings_by_group=bindings,
            )

    def test_rejects_payload_locator_that_does_not_select_this_event(self):
        bindings = dict(self.bindings)
        bindings["EVENT_PAYLOAD"] = ((self.log_receipt, {
            "kind": "evm_transfer_log", "selector": {
                "transaction_hash": "0x" + "9" * 64, "log_index": 0,
            },
        }),)
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=self.field_names,
                receipt_bindings_by_group=bindings,
            )

    def test_rejects_finality_locator_that_disagrees_with_event_snapshot(self):
        bindings = dict(self.bindings)
        bindings["FINALITY"] = ((self.finality_receipt, {
            "kind": "evm_finality_checkpoint", "selector": {
                "network_id": "ethereum-mainnet", "status": "UNVERIFIED",
                "reference": "wrong-finality-source", "finalized_height": 100,
            },
        }),)
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=self.field_names,
                receipt_bindings_by_group=bindings,
            )

    def test_rejects_receipt_without_encrypted_evidence(self):
        bindings = dict(self.bindings)
        bindings["EVENT_PAYLOAD"] = ((self._receipt(
            "eth_getLogs", "contract:example", {"rpc_params": []}, "d", encrypted=False,
        ), event_record_locator(self.event)),)
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=self.field_names,
                receipt_bindings_by_group=bindings,
            )

    def test_signed_manifest_round_trips_and_revalidates_exact_page_receipts(self):
        class SignerTransport:
            def __init__(self, private_key):
                self.private_key = private_key

            def sign(self, payload):
                return self.private_key.sign(payload)

        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key()
        signer = IsolatedManifestSignerClient(
            SignerTransport(private_key), key_id="manifest-v1",
            authority_id="module9-owner-v1", trusted_public_key=public_key,
        )
        signed = signer.sign(manifest)
        restored = SignedEventManifest.from_dict(signed.to_dict())
        validate_signed_event_manifest_for_event(
            restored, self.event,
            (self.log_receipt, self.header_receipt, self.finality_receipt),
        )
        decoded = verify_signed_event_manifest(
            restored, trusted_public_keys={"manifest-v1": public_key},
            expected_authority_id="module9-owner-v1",
        )
        self.assertEqual(decoded["event_id"], self.event.event_id)

    def test_page_signature_verification_rejects_tampered_ed25519_signature(self):
        class SignerTransport:
            def __init__(self, private_key): self.private_key = private_key
            def sign(self, payload): return self.private_key.sign(payload)

        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        private_key = Ed25519PrivateKey.generate()
        signer = IsolatedManifestSignerClient(
            SignerTransport(private_key), key_id="manifest-v1",
            authority_id="module9-owner-v1", trusted_public_key=private_key.public_key(),
        )
        signed = signer.sign(manifest)
        material = {"page_material": {
            "events": [asdict(self.event)],
            "event_derivation_manifests": [signed.to_dict()],
        }}
        verified = verify_page_event_manifests(
            material, {"manifest-v1": private_key.public_key()}, "module9-owner-v1",
        )
        self.assertEqual(verified[0].event_id, self.event.event_id)
        tampered = signed.to_dict()
        tampered["signature_hex"] = "0" * 128
        material["page_material"]["event_derivation_manifests"] = [tampered]
        with self.assertRaises(ValueError):
            verify_page_event_manifests(
                material, {"manifest-v1": private_key.public_key()}, "module9-owner-v1",
            )

    def test_signed_manifest_rejects_receipt_substitution_after_signing(self):
        class SignerTransport:
            def __init__(self, private_key): self.private_key = private_key
            def sign(self, payload): return self.private_key.sign(payload)

        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        private_key = Ed25519PrivateKey.generate()
        signer = IsolatedManifestSignerClient(
            SignerTransport(private_key), key_id="manifest-v1",
            authority_id="module9-owner-v1", trusted_public_key=private_key.public_key(),
        )
        signed = signer.sign(manifest)
        substituted = self._receipt(
            "eth_getLogs", "contract:0x" + "1" * 40,
            {"rpc_params": [{"fromBlock": "0x64", "toBlock": "0x64",
                             "address": "0x" + "1" * 40,
                             "topics": ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"]}]}, "9",
        )
        with self.assertRaises(ValueError):
            validate_signed_event_manifest_for_event(
                signed, self.event, (substituted, self.header_receipt, self.finality_receipt),
            )

    def test_page_manifest_collection_requires_complete_one_to_one_event_coverage(self):
        class SignerTransport:
            def __init__(self, private_key): self.private_key = private_key
            def sign(self, payload): return self.private_key.sign(payload)

        manifest = build_event_derivation_manifest(
            self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
            mapping_record=self.mapping, field_names_by_group=self.field_names,
            receipt_bindings_by_group=self.bindings,
        )
        private_key = Ed25519PrivateKey.generate()
        signer = IsolatedManifestSignerClient(
            SignerTransport(private_key), key_id="manifest-v1",
            authority_id="module9-owner-v1", trusted_public_key=private_key.public_key(),
        )
        signed = signer.sign(manifest)
        persisted = validate_event_manifest_page(
            (self.event,), (self.log_receipt, self.header_receipt, self.finality_receipt), (signed,),
        )
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["key_id"], "manifest-v1")
        with self.assertRaises(ValueError):
            validate_event_manifest_page(
                (self.event,), (self.log_receipt, self.header_receipt, self.finality_receipt), (),
            )
        with self.assertRaises(ValueError):
            validate_event_manifest_page((), (self.log_receipt,), (signed,))

    def test_rejects_receipt_from_another_provider_or_network(self):
        bindings = dict(self.bindings)
        foreign = self._receipt(
            "eth_getLogs", "contract:example", {"rpc_params": []}, "e", provider="chainstack",
        )
        bindings["EVENT_PAYLOAD"] = ((foreign, event_record_locator(self.event)),)
        with self.assertRaises(ValueError):
            build_event_derivation_manifest(
                self.event, parser_id="evm-transfer-log", parser_version="1.0.0",
                mapping_record=self.mapping, field_names_by_group=self.field_names,
                receipt_bindings_by_group=bindings,
            )


if __name__ == "__main__":
    unittest.main()
