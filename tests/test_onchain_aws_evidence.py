import base64
import hashlib
import json
import struct
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from layer1.onchain_evidence_security import (
    EncryptedEvidenceReceipt,
    EncryptedProviderEvidenceStore,
    EventDerivationManifest,
    EventFieldDependency,
    IsolatedManifestSignerClient,
    ProviderRequestIdentity,
    ProviderResponseReference,
    verify_signed_event_manifest,
)
from layer1.onchain_aws_evidence import (
    AwsKmsEvidenceKeyProvider,
    AwsKmsManifestSigningTransport,
    S3ImmutableEvidenceObjectStore,
    build_aws_kms_manifest_signer,
    build_aws_evidence_store_from_env,
)


def valid_manifest():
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


class FakeKmsClient:
    def __init__(self):
        self.data_key = b"k" * 32
        self.wrapped_key = b"wrapped-data-key"
        self.signing_key = Ed25519PrivateKey.generate()
        self.generate_calls = []
        self.decrypt_calls = []
        self.sign_calls = []

    def generate_data_key(self, **kwargs):
        self.generate_calls.append(kwargs)
        return {"Plaintext": self.data_key, "CiphertextBlob": self.wrapped_key,
                "KeyId": "arn:aws:kms:us-east-1:123456789012:key/evidence"}

    def decrypt(self, **kwargs):
        self.decrypt_calls.append(kwargs)
        return {"Plaintext": self.data_key,
                "KeyId": "arn:aws:kms:us-east-1:123456789012:key/evidence"}

    def sign(self, **kwargs):
        self.sign_calls.append(kwargs)
        return {"Signature": self.signing_key.sign(kwargs["Message"]),
                "SigningAlgorithm": kwargs["SigningAlgorithm"], "KeyId": "arn:aws:kms:us-east-1:123456789012:key/signing"}

    def get_public_key(self, **kwargs):
        return {"PublicKey": self.signing_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ), "KeySpec": "ECC_NIST_EDWARDS25519", "KeyUsage": "SIGN_VERIFY"}


class FakeS3Client:
    def __init__(self):
        self.objects = {}
        self.put_calls = []
        self.next_put_error = None
        self.versioning_status = "Enabled"
        self.object_lock_enabled = "Enabled"

    def get_bucket_versioning(self, **kwargs):
        return {"Status": self.versioning_status}

    def get_object_lock_configuration(self, **kwargs):
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": self.object_lock_enabled}}

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        if self.next_put_error is not None:
            error, self.next_put_error = self.next_put_error, None
            raise error
        key = (kwargs["Bucket"], kwargs["Key"])
        if key in self.objects:
            class PreconditionFailed(Exception):
                response = {"Error": {"Code": "PreconditionFailed"}, "ResponseMetadata": {"HTTPStatusCode": 412}}
            raise PreconditionFailed()
        self.objects[key] = bytes(kwargs["Body"])
        return {"ETag": '"stored"'}

    def get_object(self, **kwargs):
        from io import BytesIO
        payload = self.objects[(kwargs["Bucket"], kwargs["Key"]) ]
        return {"Body": BytesIO(payload), "ContentLength": len(payload)}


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


class AwsEvidenceAdapterTests(unittest.TestCase):
    def test_aws_evidence_store_factory_requires_explicit_retention_and_preflights_bucket(self):
        kms = FakeKmsClient()
        s3 = FakeS3Client()
        env = {
            "AWS_REGION": "us-east-1",
            "ONCHAIN_EVIDENCE_S3_BUCKET": "module9-evidence-test",
            "ONCHAIN_EVIDENCE_KMS_KEY_ID": "alias/module9-evidence",
            "ONCHAIN_EVIDENCE_KEY_ID": "evidence-v1",
            "ONCHAIN_EVIDENCE_S3_RETENTION_DAYS": "365",
            "ONCHAIN_EVIDENCE_S3_RETENTION_MODE": "GOVERNANCE",
            "ONCHAIN_EVIDENCE_KMS_HISTORICAL_KEYS_JSON": json.dumps({
                "evidence-v0": "arn:aws:kms:us-east-1:123456789012:key/old",
            }),
        }
        store = build_aws_evidence_store_from_env(env, kms_client=kms, s3_client=s3)
        self.assertTrue(store._object_store._bucket_validated)
        self.assertEqual(store._object_store._retention_days, 365)
        self.assertEqual(store._object_store._retention_mode, "GOVERNANCE")
        self.assertEqual(store._key_provider._kms_keys["evidence-v0"],
                         "arn:aws:kms:us-east-1:123456789012:key/old")
        self.assertEqual(s3.put_calls, [])
        with self.assertRaisesRegex(ValueError, "retention days and mode are required"):
            build_aws_evidence_store_from_env(
                {key: value for key, value in env.items() if key != "ONCHAIN_EVIDENCE_S3_RETENTION_MODE"},
                kms_client=kms, s3_client=s3,
            )

    def test_kms_data_key_is_wrapped_with_context_and_unwrapped_with_same_context(self):
        kms = FakeKmsClient()
        provider = AwsKmsEvidenceKeyProvider(
            kms, key_id="evidence-v1", kms_key_id="alias/module9-evidence",
        )
        context = {"module9:purpose": "provider-evidence", "module9:object_id": "a" * 64}
        key_id, plaintext, wrapped = provider.create_key(encryption_context=context)
        self.assertEqual((key_id, plaintext, wrapped), ("evidence-v1", b"k" * 32, b"wrapped-data-key"))
        self.assertEqual(kms.generate_calls[0]["KeySpec"], "AES_256")
        self.assertEqual(kms.generate_calls[0]["EncryptionContext"], context)
        self.assertEqual(provider.get_key(key_id, wrapped_key=wrapped, encryption_context=context), b"k" * 32)
        self.assertEqual(kms.decrypt_calls[0]["CiphertextBlob"], wrapped)
        self.assertEqual(kms.decrypt_calls[0]["EncryptionContext"], context)

    def test_kms_provider_can_decrypt_with_explicit_historical_key_mapping(self):
        kms = FakeKmsClient()
        provider = AwsKmsEvidenceKeyProvider(
            kms, key_id="evidence-v2", kms_key_id="alias/evidence-v2",
            historical_kms_keys={"evidence-v1": "arn:aws:kms:us-east-1:123456789012:key/old"},
        )
        provider.get_key(
            "evidence-v1", wrapped_key=b"old-wrapped-key",
            encryption_context={"module9:purpose": "provider-evidence"},
        )
        self.assertEqual(kms.decrypt_calls[0]["KeyId"], "arn:aws:kms:us-east-1:123456789012:key/old")

    def test_encrypted_evidence_store_persists_wrapped_kms_data_key_and_round_trips(self):
        kms = FakeKmsClient()
        key_provider = AwsKmsEvidenceKeyProvider(
            kms, key_id="evidence-v1", kms_key_id="alias/module9-evidence",
        )
        s3 = FakeS3Client()
        object_store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        object_store.validate_bucket_configuration()
        store = EncryptedProviderEvidenceStore(key_provider, object_store)
        identity = {
            "provider": "alchemy", "network_id": "ethereum-mainnet",
            "method": "eth_getLogs", "scope": "approved-contract",
            "request_sha256": hashlib.sha256(b"request").hexdigest(),
        }
        raw = b"raw provider response must not be persisted"
        receipt = store.store(raw, identity=identity)
        persisted = s3.objects[("module9-evidence-test", f"evidence/v1/{receipt.object_id[:2]}/{receipt.object_id}")]
        self.assertIn(b"wrapped-data-key", persisted)
        self.assertNotIn(raw, persisted)
        self.assertEqual(store.load(receipt, identity=identity), raw)
        self.assertEqual(kms.decrypt_calls[0]["EncryptionContext"], {
            "module9:purpose": "provider-evidence", "module9:object_id": receipt.object_id,
        })

    def test_legacy_static_key_evidence_envelope_remains_readable(self):
        class StaticKeyProvider:
            active_key_id = "evidence-test-v1"

            def get_key(self, key_id):
                return b"e" * 32 if key_id == self.active_key_id else None

        identity = {
            "provider": "alchemy", "network_id": "ethereum-mainnet",
            "method": "eth_getLogs", "scope": "legacy-scope",
            "request_sha256": hashlib.sha256(b"legacy-request").hexdigest(),
        }
        identity_bytes = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        raw = b"legacy encrypted response"
        digest = hashlib.sha256(raw).hexdigest()
        object_id = hashlib.sha256(
            b"module9-evidence-object-v1\x00" + identity_bytes + bytes.fromhex(digest)
        ).hexdigest()
        key_id = b"evidence-test-v1"
        nonce = b"n" * 12
        aad = b"module9-provider-response-v1\x00" + identity_bytes + b"\x00" + key_id
        ciphertext = AESGCM(b"e" * 32).encrypt(nonce, raw, aad)
        envelope = b"M9EV1" + struct.pack("!B", len(key_id)) + key_id + nonce + ciphertext
        backend = MemoryObjectStore()
        backend.objects[object_id] = envelope
        receipt = EncryptedEvidenceReceipt(
            version=1, object_id=object_id, response_sha256=digest,
            response_bytes=len(raw), encryption_key_id="evidence-test-v1",
        )
        store = EncryptedProviderEvidenceStore(StaticKeyProvider(), backend)
        self.assertEqual(store.load(receipt, identity=identity), raw)

    def test_kms_data_key_rejects_wrong_key_length_and_missing_wrapped_key(self):
        kms = FakeKmsClient()
        provider = AwsKmsEvidenceKeyProvider(kms, key_id="evidence-v1", kms_key_id="alias/module9-evidence")
        with self.assertRaises(ValueError):
            provider.get_key("evidence-v1", wrapped_key=None, encryption_context={"module9:purpose": "provider-evidence"})
        kms.data_key = b"short"
        with self.assertRaises(ValueError):
            provider.create_key(encryption_context={"module9:purpose": "provider-evidence"})

    def test_kms_signer_uses_ed25519_raw_message_and_exports_trusted_public_key(self):
        kms = FakeKmsClient()
        signer = AwsKmsManifestSigningTransport(
            kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
        )
        message = b"domain-separated manifest bytes"
        signature = signer.sign(message)
        self.assertEqual(len(signature), 64)
        self.assertEqual(kms.sign_calls[0]["SigningAlgorithm"], "ED25519_SHA_512")
        self.assertEqual(kms.sign_calls[0]["MessageType"], "RAW")
        signer.public_key().verify(signature, message)
        with self.assertRaises(ValueError):
            signer.sign(b"x" * 4097)
        self.assertEqual(len(kms.sign_calls), 1)

    def test_kms_transport_integrates_with_existing_manifest_signer_contract(self):
        kms = FakeKmsClient()
        transport = AwsKmsManifestSigningTransport(
            kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
        )
        trusted_key = transport.public_key()
        client = IsolatedManifestSignerClient(
            transport, key_id="manifest-sign-v1", authority_id="module9-owner-v1",
            trusted_public_key=trusted_key,
        )
        manifest = valid_manifest()
        signed = client.sign(manifest)
        decoded = verify_signed_event_manifest(
            signed, trusted_public_keys={"manifest-sign-v1": trusted_key},
            expected_authority_id="module9-owner-v1",
        )
        self.assertEqual(decoded["event_id"], manifest.event_id)

    def test_kms_signs_digest_of_large_canonical_manifest_within_raw_message_limit(self):
        kms = FakeKmsClient()
        transport = AwsKmsManifestSigningTransport(
            kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
        )
        trusted_key = transport.public_key()
        client = IsolatedManifestSignerClient(
            transport, key_id="manifest-sign-v1", authority_id="module9-owner-v1",
            trusted_public_key=trusted_key,
        )
        large_manifest = replace(valid_manifest(), parser_version="parser-" + "x" * 5000)
        self.assertGreater(len(large_manifest.canonical_bytes), 4096)
        signed = client.sign(large_manifest)
        self.assertLessEqual(len(kms.sign_calls[0]["Message"]), 4096)
        decoded = verify_signed_event_manifest(
            signed, trusted_public_keys={"manifest-sign-v1": trusted_key},
            expected_authority_id="module9-owner-v1",
        )
        self.assertEqual(decoded["parser_version"], large_manifest.parser_version)

    def test_kms_signer_factory_requires_kms_public_key_to_match_configured_trust_key(self):
        kms = FakeKmsClient()
        transport = AwsKmsManifestSigningTransport(
            kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
        )
        trusted = transport.public_key()
        signer = build_aws_kms_manifest_signer(
            kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
            authority_id="module9-owner-v1", trusted_public_key=trusted,
        )
        signed = signer.sign(valid_manifest())
        self.assertEqual(signed.key_id, "manifest-sign-v1")
        self.assertEqual(signed.authority_id, "module9-owner-v1")
        other_key = Ed25519PrivateKey.generate().public_key()
        with self.assertRaisesRegex(ValueError, "does not match the configured trust key"):
            build_aws_kms_manifest_signer(
                kms, key_id="manifest-sign-v1", kms_key_id="alias/module9-manifest-signing",
                authority_id="module9-owner-v1", trusted_public_key=other_key,
            )

    def test_s3_put_uses_conditional_write_and_explicit_object_lock(self):
        s3 = FakeS3Client()
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30,
            retention_mode="GOVERNANCE", kms_key_id="arn:aws:kms:us-east-1:123456789012:key/storage",
        )
        self.assertTrue(store.validate_bucket_configuration())
        payload = b"encrypted evidence envelope"
        with patch("layer1.onchain_aws_evidence.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 4, tzinfo=timezone.utc)
            clock.timezone = timezone
            created = store.put_if_absent("a" * 64, payload)
        self.assertTrue(created)
        call = s3.put_calls[0]
        self.assertEqual(call["IfNoneMatch"], "*")
        self.assertEqual(call["ObjectLockMode"], "GOVERNANCE")
        self.assertEqual(call["ObjectLockRetainUntilDate"], datetime(2027, 1, 3, tzinfo=timezone.utc))
        self.assertEqual(call["ChecksumAlgorithm"], "SHA256")
        self.assertEqual(call["ChecksumSHA256"], base64.b64encode(hashlib.sha256(payload).digest()).decode())
        self.assertEqual(call["SSEKMSKeyId"], "arn:aws:kms:us-east-1:123456789012:key/storage")
        self.assertEqual(store.get("a" * 64), payload)

    def test_s3_read_rejects_oversized_objects_without_unbounded_body_read(self):
        class OversizedBody:
            def __init__(self):
                self.requested = []
            def read(self, amount=-1):
                self.requested.append(amount)
                return b"x" * amount
        body = OversizedBody()
        s3 = FakeS3Client()
        s3.get_object = lambda **kwargs: {"Body": body, "ContentLength": 9 * 1024 * 1024}
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        with self.assertRaisesRegex(ValueError, "immutable evidence read failed"):
            store.get("a" * 64)
        self.assertEqual(body.requested, [])

    def test_s3_read_enforces_body_limit_even_when_content_length_is_falsified(self):
        class OversizedBody:
            def __init__(self):
                self.requested = []
            def read(self, amount=-1):
                self.requested.append(amount)
                return b"x" * amount
        body = OversizedBody()
        s3 = FakeS3Client()
        s3.get_object = lambda **kwargs: {
            "Body": body, "ContentLength": 8 * 1024 * 1024,
        }
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        with self.assertRaisesRegex(ValueError, "immutable evidence read failed"):
            store.get("c" * 64)
        self.assertEqual(body.requested, [8 * 1024 * 1024 + 65535 + 129])

    def test_s3_read_requires_content_length_to_match_bounded_body(self):
        from io import BytesIO
        s3 = FakeS3Client()
        s3.get_object = lambda **kwargs: {"Body": BytesIO(b"evidence"), "ContentLength": 999}
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        with self.assertRaisesRegex(ValueError, "immutable evidence read failed"):
            store.get("b" * 64)

    def test_s3_conditional_conflict_reports_existing_object_not_overwrite(self):
        class PreconditionFailed(Exception):
            response = {"Error": {"Code": "PreconditionFailed"}, "ResponseMetadata": {"HTTPStatusCode": 412}}
        s3 = FakeS3Client()
        s3.next_put_error = PreconditionFailed()
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        store.validate_bucket_configuration()
        self.assertFalse(store.put_if_absent("b" * 64, b"encrypted"))

    def test_s3_existing_object_is_not_overwritten(self):
        s3 = FakeS3Client()
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        store.validate_bucket_configuration()
        self.assertTrue(store.put_if_absent("e" * 64, b"first encrypted object"))
        self.assertFalse(store.put_if_absent("e" * 64, b"replacement attempt"))
        self.assertEqual(store.get("e" * 64), b"first encrypted object")

    def test_s3_retries_conditional_request_conflict_but_does_not_overwrite(self):
        class ConditionalConflict(Exception):
            response = {"Error": {"Code": "ConditionalRequestConflict"}, "ResponseMetadata": {"HTTPStatusCode": 409}}
        s3 = FakeS3Client()
        s3.next_put_error = ConditionalConflict()
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        store.validate_bucket_configuration()
        self.assertTrue(store.put_if_absent("d" * 64, b"encrypted"))
        self.assertEqual(len(s3.put_calls), 2)

    def test_s3_configuration_requires_explicit_safe_retention(self):
        s3 = FakeS3Client()
        with self.assertRaises(ValueError):
            S3ImmutableEvidenceObjectStore(s3, bucket="module9-evidence-test", retention_days=0, retention_mode="GOVERNANCE")
        with self.assertRaises(ValueError):
            S3ImmutableEvidenceObjectStore(s3, bucket="module9-evidence-test", retention_days=30, retention_mode="DELETE")

    def test_s3_requires_versioning_and_object_lock_preflight_before_write(self):
        s3 = FakeS3Client()
        store = S3ImmutableEvidenceObjectStore(
            s3, bucket="module9-evidence-test", retention_days=30, retention_mode="GOVERNANCE",
        )
        with self.assertRaises(ValueError):
            store.put_if_absent("c" * 64, b"encrypted")
        s3.versioning_status = "Suspended"
        with self.assertRaises(ValueError):
            store.validate_bucket_configuration()
        s3.versioning_status = "Enabled"
        s3.object_lock_enabled = "Disabled"
        with self.assertRaises(ValueError):
            store.validate_bucket_configuration()


if __name__ == "__main__":
    unittest.main()
