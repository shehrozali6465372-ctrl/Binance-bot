import hashlib
import unittest
from dataclasses import replace

from layer1.onchain_evidence_security import (
    EncryptedProviderEvidenceStore,
    MAX_EVENT_MANIFEST_BYTES,
    EventDerivationManifest,
    EventFieldDependency,
    IsolatedManifestSignerClient,
    ProviderRequestIdentity,
    ProviderResponseReference,
    verify_signed_event_manifest,
)


class MemoryKeyProvider:
    active_key_id = "evidence-test-v1"

    def __init__(self, keys=None):
        self.keys = {self.active_key_id: b"e" * 32} if keys is None else keys

    def get_key(self, key_id):
        return self.keys.get(key_id)


class MemoryObjectStore:
    def __init__(self):
        self.objects = {}

    def put_if_absent(self, object_id, payload):
        if object_id in self.objects:
            return False
        self.objects[object_id] = bytes(payload)
        return True

    def get(self, object_id):
        return self.objects[object_id]


class FakeSignerTransport:
    def __init__(self, private_key):
        self.private_key = private_key
        self.last_payload = None

    def sign(self, payload):
        self.last_payload = bytes(payload)
        return self.private_key.sign(payload)


class OnChainEvidenceSecurityTests(unittest.TestCase):
    def setUp(self):
        self.identity = {
            "provider": "alchemy", "network_id": "ethereum-mainnet",
            "method": "eth_getLogs", "scope": "contract:0x" + "1" * 40,
            "request_sha256": hashlib.sha256(b"request").hexdigest(),
        }

    @staticmethod
    def _valid_manifest():
        request = ProviderRequestIdentity(
            provider="alchemy", network_id="ethereum-mainnet", method="eth_getLogs",
            scope="contract:0x" + "1" * 40, endpoint_profile_sha256="a" * 64,
            transport_request_sha256="f" * 64,
            parameters={"rpc_params": [{"fromBlock": "0x10", "toBlock": "0x20"}]},
        )
        reference = ProviderResponseReference(
            request=request, response_sha256="b" * 64, response_bytes=12,
            http_status=200, received_at="2026-12-04T00:00:00+00:00",
            evidence_object_id="d" * 64, evidence_encryption_key_id="evidence-test-v1",
            record_locator={"kind": "evm_log", "selector": {
                "transaction_hash": "0x" + "2" * 64, "log_index": 0,
            }},
        )
        return EventDerivationManifest(
            event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
            parser_id="evm-transfer-log", parser_version="1.0.0",
            canonicalization_version=1, event_projection_sha256="c" * 64,
            response_references=(reference,), field_dependencies=(EventFieldDependency(
                field_group="EVENT_PAYLOAD", fields=("amount_raw", "from_address", "to_address"),
                response_reference_ids=(reference.reference_id,),
            ),),
        )

    def test_evidence_is_encrypted_at_rest_and_round_trips(self):
        raw = b'{"result":[{"transactionHash":"0xabc"}]}'
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        receipt = store.store(raw, identity=self.identity)
        self.assertNotIn(raw, backend.objects[receipt.object_id])
        self.assertEqual(store.load(receipt, identity=self.identity), raw)
        self.assertEqual(receipt.response_sha256, hashlib.sha256(raw).hexdigest())

    def test_evidence_cannot_be_decrypted_under_different_request_identity(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        receipt = store.store(b"provider response", identity=self.identity)
        altered = dict(self.identity, scope="contract:0x" + "2" * 40)
        with self.assertRaises(ValueError):
            store.load(receipt, identity=altered)

    def test_evidence_identity_binds_approved_endpoint_profile(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        identity = dict(self.identity, endpoint_profile_sha256="a" * 64)
        receipt = store.store(b"endpoint-bound response", identity=identity)
        altered = dict(identity, endpoint_profile_sha256="b" * 64)
        with self.assertRaises(ValueError):
            store.load(receipt, identity=altered)
        self.assertNotEqual(
            receipt.object_id,
            store.store(b"endpoint-bound response", identity=altered).object_id,
        )

    def test_evidence_identity_binds_semantic_request_parameters(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        identity = dict(self.identity, parameters={"rpc_params": ["latest", False]})
        receipt = store.store(b"parameter-bound response", identity=identity)
        altered = dict(identity, parameters={"rpc_params": ["finalized", False]})
        with self.assertRaises(ValueError):
            store.load(receipt, identity=altered)

    def test_evidence_identity_rejects_secret_bearing_semantic_parameters(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        identity = dict(self.identity, parameters={"api_key": "must-not-be-retained"})
        with self.assertRaisesRegex(ValueError, "secret-bearing"):
            store.store(b"response", identity=identity)
        self.assertEqual(backend.objects, {})

    def test_evidence_rejects_oversized_response_before_storage(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend, max_response_bytes=8)
        with self.assertRaises(ValueError):
            store.store(b"012345678", identity=self.identity)
        self.assertEqual(backend.objects, {})

    def test_evidence_rejects_tampered_ciphertext(self):
        backend = MemoryObjectStore()
        store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        receipt = store.store(b"response", identity=self.identity)
        object_bytes = bytearray(backend.objects[receipt.object_id])
        object_bytes[-1] ^= 1
        backend.objects[receipt.object_id] = bytes(object_bytes)
        with self.assertRaises(ValueError):
            store.load(receipt, identity=self.identity)

    def test_evidence_decrypts_historical_object_with_retained_key_id(self):
        backend = MemoryObjectStore()
        old_provider = MemoryKeyProvider({"evidence-test-v1": b"o" * 32})
        old_store = EncryptedProviderEvidenceStore(old_provider, backend)
        receipt = old_store.store(b"historical response", identity=self.identity)
        rotated_provider = MemoryKeyProvider({
            "evidence-test-v2": b"n" * 32, "evidence-test-v1": b"o" * 32,
        })
        rotated_provider.active_key_id = "evidence-test-v2"
        rotated_store = EncryptedProviderEvidenceStore(rotated_provider, backend)
        self.assertEqual(
            rotated_store.load(receipt, identity=self.identity), b"historical response",
        )

    def test_duplicate_evidence_write_reuses_existing_object_key_after_rotation(self):
        backend = MemoryObjectStore()
        old_provider = MemoryKeyProvider({"evidence-test-v1": b"o" * 32})
        first = EncryptedProviderEvidenceStore(old_provider, backend)
        first_receipt = first.store(b"same response", identity=self.identity)
        rotated_provider = MemoryKeyProvider({
            "evidence-test-v2": b"n" * 32, "evidence-test-v1": b"o" * 32,
        })
        rotated_provider.active_key_id = "evidence-test-v2"
        rotated = EncryptedProviderEvidenceStore(rotated_provider, backend)
        second_receipt = rotated.store(b"same response", identity=self.identity)
        self.assertEqual(second_receipt.object_id, first_receipt.object_id)
        self.assertEqual(second_receipt.encryption_key_id, "evidence-test-v1")
        self.assertEqual(rotated.load(second_receipt, identity=self.identity), b"same response")

    def test_evidence_requires_kms_key_and_never_generates_a_fallback(self):
        backend = MemoryObjectStore()
        provider = MemoryKeyProvider({})
        with self.assertRaises(ValueError):
            EncryptedProviderEvidenceStore(provider, backend).store(b"response", identity=self.identity)
        self.assertEqual(backend.objects, {})

    def _response_reference(self, *, provider="alchemy", network_id="ethereum-mainnet"):
        request = ProviderRequestIdentity(
            provider=provider, network_id=network_id, method="eth_getLogs",
            scope="contract:0x" + "1" * 40, endpoint_profile_sha256="a" * 64,
            transport_request_sha256="f" * 64,
            parameters={"fromBlock": "0x100", "toBlock": "0x110"},
        )
        return ProviderResponseReference(
            request=request, response_sha256="b" * 64, response_bytes=128,
            http_status=200, received_at="2026-12-04T00:00:00+00:00",
            evidence_object_id="d" * 64, evidence_encryption_key_id="evidence-test-v1",
            record_locator={"kind": "json_pointer", "selector": {"path": "/result/0"}},
        )

    def test_encrypted_response_object_is_referenced_by_signed_manifest_contract(self):
        request = ProviderRequestIdentity(
            provider="alchemy", network_id="ethereum-mainnet", method="eth_getLogs",
            scope="contract:0x" + "1" * 40, endpoint_profile_sha256="a" * 64,
            transport_request_sha256="f" * 64,
            parameters={"fromBlock": "0x100", "toBlock": "0x110"},
        )
        raw = b'{"jsonrpc":"2.0","result":[{"transactionHash":"0xabc"}]}'
        backend = MemoryObjectStore()
        evidence_store = EncryptedProviderEvidenceStore(MemoryKeyProvider(), backend)
        encrypted_receipt = evidence_store.store(raw, identity={
            "provider": request.provider, "network_id": request.network_id,
            "method": request.method, "scope": request.scope,
            "request_sha256": request.transport_request_sha256,
        })
        response = ProviderResponseReference(
            request=request, response_sha256=encrypted_receipt.response_sha256,
            response_bytes=encrypted_receipt.response_bytes, http_status=200,
            received_at="2026-12-04T00:00:00+00:00",
            evidence_object_id=encrypted_receipt.object_id,
            evidence_encryption_key_id=encrypted_receipt.encryption_key_id,
            record_locator={"kind": "json_pointer", "selector": {"path": "/result/0"}},
        )
        manifest = EventDerivationManifest(
            event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
            parser_id="evm-transfer-log", parser_version="2.1.0",
            canonicalization_version=1, event_projection_sha256="c" * 64,
            response_references=(response,),
            field_dependencies=(EventFieldDependency(
                field_group="EVENT_PAYLOAD", fields=("transaction_hash",),
                response_reference_ids=(response.reference_id,),
            ),),
        )
        self.assertEqual(
            manifest.to_dict()["response_references"][0]["evidence_object_id"],
            encrypted_receipt.object_id,
        )
        self.assertEqual(evidence_store.load(encrypted_receipt, identity={
            "provider": request.provider, "network_id": request.network_id,
            "method": request.method, "scope": request.scope,
            "request_sha256": request.transport_request_sha256,
        }), raw)

    def test_manifest_binds_each_response_reference_to_field_dependencies(self):
        reference = self._response_reference()
        manifest = EventDerivationManifest(
            event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
            parser_id="evm-transfer-log", parser_version="2.1.0",
            canonicalization_version=1, event_projection_sha256="c" * 64,
            response_references=(reference,),
            field_dependencies=(EventFieldDependency(
                field_group="EVENT_PAYLOAD", fields=("transaction_hash", "amount_raw"),
                response_reference_ids=(reference.reference_id,),
            ),),
        )
        self.assertEqual(manifest.to_dict()["manifest_version"], 1)
        self.assertEqual(len(manifest.manifest_sha256), 64)
        self.assertEqual(manifest.canonical_bytes, manifest.canonical_bytes)

    def test_manifest_has_a_hard_canonical_size_limit(self):
        manifest = self._valid_manifest()
        with self.assertRaisesRegex(ValueError, "exceeds the supported canonical byte limit"):
            replace(manifest, parser_version="x" * MAX_EVENT_MANIFEST_BYTES)

    def test_manifest_rejects_unreferenced_or_missing_response_dependency(self):
        reference = self._response_reference()
        with self.assertRaises(ValueError):
            EventDerivationManifest(
                event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
                parser_id="evm-transfer-log", parser_version="2.1.0",
                canonicalization_version=1, event_projection_sha256="c" * 64,
                response_references=(reference,), field_dependencies=(),
            )
        with self.assertRaises(ValueError):
            EventDerivationManifest(
                event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
                parser_id="evm-transfer-log", parser_version="2.1.0",
                canonicalization_version=1, event_projection_sha256="c" * 64,
                response_references=(reference,),
                field_dependencies=(EventFieldDependency(
                    field_group="EVENT_PAYLOAD", fields=("amount_raw",),
                    response_reference_ids=("d" * 64,),
                ),),
            )

    def test_manifest_rejects_secret_request_fields_and_provider_mismatch(self):
        with self.assertRaises(ValueError):
            ProviderRequestIdentity(
                provider="alchemy", network_id="ethereum-mainnet", method="eth_getLogs",
                scope="scope", endpoint_profile_sha256="a" * 64,
                transport_request_sha256="f" * 64,
                parameters={"apiKey": "must-not-persist"},
            )
        reference = self._response_reference(provider="chainstack", network_id="xrpl-mainnet")
        with self.assertRaises(ValueError):
            EventDerivationManifest(
                event_id="event-1", provider="alchemy", network_id="ethereum-mainnet",
                parser_id="evm-transfer-log", parser_version="2.1.0",
                canonicalization_version=1, event_projection_sha256="c" * 64,
                response_references=(reference,),
                field_dependencies=(EventFieldDependency(
                    field_group="EVENT_PAYLOAD", fields=("amount_raw",),
                    response_reference_ids=(reference.reference_id,),
                ),),
            )

    def test_manifest_request_and_locator_objects_are_snapshotted(self):
        parameters = {"fromBlock": "0x100"}
        locator = {"kind": "json_pointer", "selector": {"path": "/result/0"}}
        request = ProviderRequestIdentity(
            provider="alchemy", network_id="ethereum-mainnet", method="eth_getLogs",
            scope="scope", endpoint_profile_sha256="a" * 64,
            transport_request_sha256="f" * 64, parameters=parameters,
        )
        reference = ProviderResponseReference(
            request=request, response_sha256="b" * 64, response_bytes=12,
            http_status=200, received_at="2026-12-04T00:00:00+00:00",
            evidence_object_id="d" * 64, evidence_encryption_key_id="evidence-test-v1",
            record_locator=locator,
        )
        original_request_digest = request.request_sha256
        parameters["fromBlock"] = "0x999"
        locator["selector"]["path"] = "/result/99"
        self.assertEqual(request.request_sha256, original_request_digest)
        self.assertEqual(reference.to_dict()["record_locator"]["selector"]["path"], "/result/0")

    def test_signer_client_uses_remote_transport_and_verifies_signature(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key()
        transport = FakeSignerTransport(private_key)
        client = IsolatedManifestSignerClient(
            transport, key_id="module9-signer-v1", authority_id="module9-ingestion-signer",
            trusted_public_key=public_key,
        )
        manifest = self._valid_manifest()
        signed = client.sign(manifest.to_dict())
        self.assertEqual(signed.key_id, "module9-signer-v1")
        self.assertEqual(signed.authority_id, "module9-ingestion-signer")
        self.assertEqual(
            transport.last_payload,
            b"MODULE9-EVENT-DERIVATION-MANIFEST-SHA256\x00V1\x00"
            b'{"authority_id":"module9-ingestion-signer","key_id":"module9-signer-v1","payload_digest_algorithm":"SHA-256"}'
            b"\x00" + hashlib.sha256(signed.payload).digest(),
        )
        self.assertNotIn("private_key", vars(client))
        verified = verify_signed_event_manifest(
            signed, trusted_public_keys={signed.key_id: public_key},
            expected_authority_id="module9-ingestion-signer",
        )
        self.assertEqual(verified["event_id"], "event-1")
        self.assertEqual(verified["event_projection_sha256"], manifest.event_projection_sha256)
        with self.assertRaises(ValueError):
            verify_signed_event_manifest(
                signed, trusted_public_keys={signed.key_id: public_key},
                expected_authority_id="different-authority",
            )

    def test_event_manifest_from_dict_round_trips_full_typed_provenance(self):
        manifest = self._valid_manifest()
        parsed = EventDerivationManifest.from_dict(manifest.to_dict())
        self.assertEqual(parsed, manifest)
        self.assertEqual(parsed.manifest_sha256, manifest.manifest_sha256)

    def test_signer_refuses_incomplete_manifest_before_remote_signing(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        transport = FakeSignerTransport(Ed25519PrivateKey.generate())
        client = IsolatedManifestSignerClient(
            transport, key_id="module9-signer-v1", authority_id="module9-ingestion-signer",
            trusted_public_key=transport.private_key.public_key(),
        )
        with self.assertRaises(ValueError):
            client.sign({"manifest_version": 1, "event_id": "event-1"})
        self.assertIsNone(transport.last_payload)

    def test_signer_client_rejects_invalid_remote_signature(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        class BadTransport:
            def sign(self, payload):
                return b"x" * 64

        client = IsolatedManifestSignerClient(
            BadTransport(), key_id="module9-signer-v1", authority_id="module9-ingestion-signer",
            trusted_public_key=Ed25519PrivateKey.generate().public_key(),
        )
        with self.assertRaises(ValueError):
            client.sign({"manifest_version": 1, "event_id": "event-1"})

    def test_signer_client_rejects_noncanonical_or_invalid_manifest(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        client = IsolatedManifestSignerClient(
            FakeSignerTransport(Ed25519PrivateKey.generate()), key_id="module9-signer-v1",
            authority_id="module9-ingestion-signer",
            trusted_public_key=Ed25519PrivateKey.generate().public_key(),
        )
        with self.assertRaises(ValueError):
            client.sign({"manifest_version": True, "event_id": "event-1"})


if __name__ == "__main__":
    unittest.main()

class EventRecordLocatorTests(unittest.TestCase):
    def test_evm_locator_uses_transaction_hash_and_block_global_log_index(self):
        from types import SimpleNamespace
        from layer1.onchain_evidence_security import event_record_locator
        event = SimpleNamespace(
            network_id="ethereum-mainnet", provider="alchemy",
            transaction_hash="0x" + "a" * 64, event_index=7,
            event_id="0x" + "a" * 64 + ":7", block_number=123,
        )
        self.assertEqual(event_record_locator(event), {
            "kind": "evm_transfer_log",
            "selector": {"transaction_hash": "0x" + "a" * 64, "log_index": 7},
        })

    def test_bitcoin_locator_uses_txid_and_vout_not_transaction_only(self):
        from types import SimpleNamespace
        from layer1.onchain_evidence_security import event_record_locator
        event = SimpleNamespace(
            network_id="bitcoin-mainnet", provider="alchemy",
            transaction_hash="a" * 64, event_index=2,
            event_id="a" * 64 + ":2", block_number=99,
        )
        self.assertEqual(event_record_locator(event), {
            "kind": "bitcoin_transaction_output",
            "selector": {"txid": "a" * 64, "vout": 2},
        })

    def test_solana_locator_preserves_exact_outer_or_inner_instruction_trace(self):
        from types import SimpleNamespace
        from layer1.onchain_evidence_security import event_record_locator
        signature = "1" * 64
        event = SimpleNamespace(
            network_id="solana-mainnet", provider="alchemy",
            transaction_hash=signature, event_index=None,
            event_id=signature + ":inner:4:2", block_number=777,
        )
        self.assertEqual(event_record_locator(event), {
            "kind": "solana_transaction_instruction",
            "selector": {"signature": signature, "instruction_path": "inner:4:2"},
        })

    def test_xrpl_locator_uses_transaction_hash_and_ledger_index(self):
        from types import SimpleNamespace
        from layer1.onchain_evidence_security import event_record_locator
        tx_hash = "b" * 64
        event = SimpleNamespace(
            network_id="xrpl-mainnet", provider="chainstack",
            transaction_hash=tx_hash, event_index=5,
            event_id=tx_hash, block_number=456,
        )
        self.assertEqual(event_record_locator(event), {
            "kind": "xrpl_account_transaction",
            "selector": {"transaction_hash": tx_hash, "ledger_index": 456,
                         "transaction_index": 5},
        })

    def test_locator_rejects_unmapped_or_ambiguous_event_identity(self):
        from types import SimpleNamespace
        from layer1.onchain_evidence_security import event_record_locator
        event = SimpleNamespace(
            network_id="solana-mainnet", provider="alchemy",
            transaction_hash="1" * 64, event_index=None,
            event_id="1" * 64 + ":unknown", block_number=777,
        )
        with self.assertRaises(ValueError):
            event_record_locator(event)

class ProviderReceiptReferenceFactoryTests(unittest.TestCase):
    def test_durable_provider_receipt_converts_to_typed_manifest_reference(self):
        from layer1.onchain_providers import ProviderResponseReceipt
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="ethereum-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=512, http_status=200,
            received_at="2026-12-04T01:00:00+00:00",
            endpoint_profile_sha256="c" * 64,
            evidence_object_id="d" * 64,
            evidence_encryption_key_id="kms-key-v2",
            request_scope="rpc:eth_getLogs",
            request_parameters={"rpc_params": [{"fromBlock": "0x10", "toBlock": "0x20"}]},
        )
        reference = ProviderResponseReference.from_receipt(receipt, record_locator={
            "kind": "evm_transfer_log", "selector": {
                "transaction_hash": "0x" + "e" * 64, "log_index": 3,
            },
        })
        self.assertEqual(reference.request.provider, "alchemy")
        self.assertEqual(reference.request.scope, "rpc:eth_getLogs")
        self.assertEqual(reference.request.transport_request_sha256, "a" * 64)
        self.assertEqual(reference.request.parameters, {
            "rpc_params": [{"fromBlock": "0x10", "toBlock": "0x20"}],
        })
        self.assertEqual(reference.evidence_object_id, "d" * 64)
        self.assertEqual(reference.record_locator["selector"]["log_index"], 3)

    def test_reference_factory_rejects_legacy_receipt_without_scope_or_encrypted_evidence(self):
        from layer1.onchain_providers import ProviderResponseReceipt
        receipt = ProviderResponseReceipt(
            sequence=1, provider="alchemy", network_id="ethereum-mainnet",
            method="eth_getLogs", request_sha256="a" * 64,
            response_sha256="b" * 64, response_bytes=512, http_status=200,
            received_at="2026-12-04T01:00:00+00:00",
            endpoint_profile_sha256="c" * 64,
        )
        with self.assertRaises(ValueError):
            ProviderResponseReference.from_receipt(receipt, record_locator={
                "kind": "evm_transfer_log", "selector": {"transaction_hash": "0x" + "e" * 64, "log_index": 3},
            })
