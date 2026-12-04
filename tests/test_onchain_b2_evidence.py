import hashlib
import threading
import unittest
from io import BytesIO
from unittest.mock import patch

from layer1.onchain_b2_evidence import AgeEvidenceKeyProvider, B2ImmutableEvidenceObjectStore


class FakeB2:
    def __init__(self):
        self.objects = {}
        self.calls = []
        self.versioning = "Enabled"
        self.lock = "Enabled"
        self.write_lock = threading.Lock()
    def get_bucket_versioning(self, **kwargs): return {"Status": self.versioning}
    def get_object_lock_configuration(self, **kwargs): return {"ObjectLockConfiguration": {"ObjectLockEnabled": self.lock}}
    def put_object(self, **kwargs):
        self.calls.append(kwargs)
        key = (kwargs["Bucket"], kwargs["Key"])
        with self.write_lock:
            if key in self.objects:
                class Conflict(Exception):
                    response = {"Error": {"Code": "PreconditionFailed"}, "ResponseMetadata": {"HTTPStatusCode": 412}}
                raise Conflict()
            self.objects[key] = kwargs["Body"]
    def get_object(self, **kwargs):
        payload = self.objects[(kwargs["Bucket"], kwargs["Key"])]
        return {"Body": BytesIO(payload), "ContentLength": len(payload)}
    def get_object_retention(self, **kwargs):
        key = (kwargs["Bucket"], kwargs["Key"])
        if key not in self.objects:
            raise KeyError(key)
        return {"Retention": {"Mode": "GOVERNANCE", "RetainUntilDate": __import__("datetime").datetime.now(__import__("datetime").timezone.utc) + __import__("datetime").timedelta(days=30)}}


class B2EvidenceTests(unittest.TestCase):
    def store(self, client=None):
        result = B2ImmutableEvidenceObjectStore(
            client or FakeB2(), bucket="module9-evidence-test", retention_days=30,
            retention_mode="GOVERNANCE", endpoint_url="https://s3.us-east-005.backblazeb2.com",
        )
        result.validate_bucket_configuration()
        return result

    def test_b2_preflight_requires_versioning_and_object_lock(self):
        client = FakeB2(); client.versioning = "Suspended"
        store = B2ImmutableEvidenceObjectStore(client, bucket="b", retention_days=30,
            retention_mode="GOVERNANCE", endpoint_url="https://s3.us-east-005.backblazeb2.com")
        with self.assertRaisesRegex(ValueError, "versioning and Object Lock"):
            store.validate_bucket_configuration()
        client.versioning = "Enabled"; client.lock = "Disabled"
        with self.assertRaisesRegex(ValueError, "versioning and Object Lock"):
            store.validate_bucket_configuration()

    def test_b2_put_is_conditional_checksum_verified_and_object_locked(self):
        client = FakeB2(); store = self.store(client)
        payload = b"AES-GCM encrypted envelope"
        self.assertTrue(store.put_if_absent("a" * 64, payload))
        call = client.calls[0]
        self.assertEqual(call["IfNoneMatch"], "*")
        self.assertEqual(call["ChecksumAlgorithm"], "SHA256")
        self.assertEqual(call["ChecksumSHA256"], __import__("base64").b64encode(hashlib.sha256(payload).digest()).decode())
        self.assertEqual(call["ObjectLockMode"], "GOVERNANCE")
        self.assertEqual(store.get("a" * 64), payload)

    def test_b2_existing_object_is_not_overwritten_on_precondition_failure(self):
        client = FakeB2(); store = self.store(client)
        self.assertTrue(store.put_if_absent("b" * 64, b"first"))
        self.assertFalse(store.put_if_absent("b" * 64, b"second"))
        self.assertEqual(store.get("b" * 64), b"first")

    def test_concurrent_conditional_writers_preserve_exactly_one_immutable_value(self):
        client = FakeB2(); store = self.store(client)
        barrier = threading.Barrier(3); outcomes = []
        def writer(payload):
            barrier.wait()
            outcomes.append(store.put_if_absent("e" * 64, payload))
        threads = [threading.Thread(target=writer, args=(b"first",)),
                   threading.Thread(target=writer, args=(b"second",))]
        for thread in threads: thread.start()
        barrier.wait()
        for thread in threads: thread.join(timeout=2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertIn(store.get("e" * 64), (b"first", b"second"))
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(all(call["IfNoneMatch"] == "*" for call in client.calls))

    def test_unsupported_conditional_put_fails_closed_without_head_then_put_fallback(self):
        class Unsupported(FakeB2):
            def put_object(self, **kwargs):
                self.calls.append(kwargs)
                raise RuntimeError("IfNoneMatch unsupported")
        client = Unsupported(); store = self.store(client)
        with self.assertRaisesRegex(ValueError, "conditional-write support must be confirmed"):
            store.put_if_absent("f" * 64, b"encrypted")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["IfNoneMatch"], "*")
        self.assertFalse(hasattr(client, "head_object"))

    def test_b2_retention_readback_requires_expected_mode_and_future_date(self):
        store = self.store()
        client = store._s3
        store.put_if_absent("d" * 64, b"retained")
        retention = store.get_retention("d" * 64)
        self.assertEqual(retention["mode"], "GOVERNANCE")
        self.assertGreater(retention["retain_until"], __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
        client.get_object_retention = lambda **kwargs: {"Retention": {"Mode": "COMPLIANCE", "RetainUntilDate": __import__("datetime").datetime.now(__import__("datetime").timezone.utc) + __import__("datetime").timedelta(days=30)}}
        with self.assertRaisesRegex(ValueError, "retention readback"):
            store.get_retention("d" * 64)

    def test_b2_retention_readback_rejects_shorter_than_configured_retention(self):
        from datetime import datetime, timedelta, timezone
        client = FakeB2()
        client.get_object_retention = lambda **kwargs: {"Retention": {"Mode": "GOVERNANCE", "RetainUntilDate": datetime.now(timezone.utc) + timedelta(days=2)}}
        store = self.store(client)
        with self.assertRaisesRegex(ValueError, "retention readback"):
            store.get_retention("d" * 64)

    def test_b2_retention_readback_fails_closed_when_capability_is_missing(self):
        client = FakeB2(); client.get_object_retention = None
        store = self.store(client)
        with self.assertRaisesRegex(ValueError, "retention readback"):
            store.get_retention("d" * 64)

    def test_b2_read_is_bounded_and_requires_exact_content_length(self):
        client = FakeB2(); store = self.store(client)
        client.get_object = lambda **kwargs: {"Body": BytesIO(b"payload"), "ContentLength": 99}
        with self.assertRaisesRegex(ValueError, "read failed"):
            store.get("c" * 64)

    def test_b2_retention_obeys_provider_3000_day_limit(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 3000"):
            B2ImmutableEvidenceObjectStore(FakeB2(), bucket="b", retention_days=3001,
                retention_mode="GOVERNANCE", endpoint_url="https://s3.us-east-005.backblazeb2.com")

    def test_b2_requires_official_https_endpoint(self):
        with self.assertRaisesRegex(ValueError, "official regional HTTPS"):
            B2ImmutableEvidenceObjectStore(FakeB2(), bucket="b", retention_days=30,
                retention_mode="GOVERNANCE", endpoint_url="http://localhost:9000")

    def test_age_key_provider_wraps_and_unwraps_data_key(self):
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            identity = os.path.join(tmp, "identity.txt")
            subprocess.run(["age-keygen", "-o", identity], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            os.chmod(identity, 0o600)
            public = subprocess.run(["age-keygen", "-y", identity], check=True, capture_output=True, text=True).stdout.strip()
            provider = AgeEvidenceKeyProvider(key_id="age-v1", recipient=public, identity_file=identity)
            context = {"module9:purpose": "provider-evidence", "module9:object_id": "d" * 64}
            key_id, plaintext, wrapped = provider.create_key(encryption_context=context)
            self.assertEqual(key_id, "age-v1")
            self.assertEqual(len(plaintext), 32)
            self.assertEqual(provider.get_key(key_id, wrapped_key=wrapped, encryption_context=context), plaintext)
            with self.assertRaisesRegex(ValueError, "unwrap"):
                provider.get_key(key_id, wrapped_key=b"bad", encryption_context=context)


    def test_rotated_provider_can_restore_evidence_wrapped_by_retired_key(self):
        import os, subprocess, tempfile
        from layer1.onchain_evidence_security import EncryptedProviderEvidenceStore
        with tempfile.TemporaryDirectory() as tmp:
            old_identity = os.path.join(tmp, "old.txt")
            new_identity = os.path.join(tmp, "new.txt")
            for path in (old_identity, new_identity):
                subprocess.run(["age-keygen", "-o", path], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                os.chmod(path, 0o600)
            old_recipient = subprocess.run(["age-keygen", "-y", old_identity], check=True, capture_output=True, text=True).stdout.strip()
            new_recipient = subprocess.run(["age-keygen", "-y", new_identity], check=True, capture_output=True, text=True).stdout.strip()
            context = {"provider": "test", "network_id": "testnet", "method": "get", "scope": "test", "request_sha256": "a" * 64}
            old_provider = AgeEvidenceKeyProvider(key_id="age-v1", recipient=old_recipient, identity_file=old_identity)
            object_store = self.store()
            old_evidence = EncryptedProviderEvidenceStore(old_provider, object_store)
            receipt = old_evidence.store(b"historical encrypted provider response", identity=context)

            rotated_provider = AgeEvidenceKeyProvider(
                key_id="age-v2", recipient=new_recipient, identity_file=new_identity,
                restore_identity_files={"age-v1": old_identity},
            )
            restored = EncryptedProviderEvidenceStore(rotated_provider, object_store)
            self.assertEqual(restored.load(receipt, identity=context), b"historical encrypted provider response")
            self.assertEqual(rotated_provider.active_key_id, "age-v2")
            new_receipt = restored.store(b"new response after rotation", identity=context)
            self.assertEqual(new_receipt.encryption_key_id, "age-v2")
            self.assertEqual(restored.load(new_receipt, identity=context), b"new response after rotation")

    def test_rotation_rejects_unknown_or_insecure_restore_identity(self):
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            active = os.path.join(tmp, "active.txt")
            retired = os.path.join(tmp, "retired.txt")
            for path in (active, retired):
                subprocess.run(["age-keygen", "-o", path], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            os.chmod(active, 0o600); os.chmod(retired, 0o644)
            recipient = subprocess.run(["age-keygen", "-y", active], check=True, capture_output=True, text=True).stdout.strip()
            with self.assertRaisesRegex(ValueError, "restore identity"):
                AgeEvidenceKeyProvider(key_id="age-v2", recipient=recipient, identity_file=active,
                                       restore_identity_files={"bad key id": retired})


    def test_restore_identity_json_rejects_duplicate_key_ids(self):
        from layer1.onchain_b2_evidence import build_b2_evidence_store_from_env
        env = {
            "B2_EVIDENCE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com",
            "B2_EVIDENCE_BUCKET": "evidence-test",
            "B2_EVIDENCE_KEY_ID": "age-v2",
            "B2_EVIDENCE_AGE_RECIPIENT": "age1" + "a" * 40,
            "B2_EVIDENCE_AGE_IDENTITY_FILE": "/not-opened-before-json-validation",
            "B2_EVIDENCE_AGE_RESTORE_IDENTITIES_JSON": '{"age-v1":"/old-a","age-v1":"/old-b"}',
            "B2_EVIDENCE_RETENTION_DAYS": "30",
            "B2_EVIDENCE_RETENTION_MODE": "GOVERNANCE",
            "B2_EVIDENCE_APPLICATION_KEY_ID": "key-id",
            "B2_EVIDENCE_APPLICATION_KEY": "secret",
        }
        with self.assertRaisesRegex(ValueError, "duplicate"):
            build_b2_evidence_store_from_env(env, s3_client=object())


    def test_live_acceptance_harness_requires_exactly_one_writer_and_verifies_winner(self):
        from scripts.accept_b2_conditional_writes import run_conditional_write_acceptance
        import threading
        class Store:
            def __init__(self):
                self.value = None
                self.lock = threading.Lock()
            def put_if_absent(self, object_id, payload):
                with self.lock:
                    if self.value is not None:
                        return False
                    self.value = payload
                    return True
            def get(self, object_id):
                return self.value
            def get_retention(self, object_id):
                from datetime import datetime, timedelta, timezone
                return {"mode": "GOVERNANCE", "retain_until": datetime.now(timezone.utc) + timedelta(days=1)}
        result = run_conditional_write_acceptance(Store(), object_id="a" * 64)
        self.assertEqual(result["successful_writers"], 1)
        self.assertEqual(result["rejected_writers"], 1)
        self.assertIn(result["stored_payload"], (b"acceptance-writer-a", b"acceptance-writer-b"))


    def test_live_acceptance_builder_rejects_production_bucket_before_network(self):
        from scripts.accept_b2_conditional_writes import _build_store_from_env
        env = {
            "B2_EVIDENCE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com",
            "B2_EVIDENCE_BUCKET": "prod-evidence",
            "B2_EVIDENCE_ACCEPTANCE_BUCKET": "prod-evidence",
            "B2_EVIDENCE_APPLICATION_KEY_ID": "key",
            "B2_EVIDENCE_APPLICATION_KEY": "secret",
            "B2_EVIDENCE_RETENTION_DAYS": "1",
            "B2_EVIDENCE_RETENTION_MODE": "GOVERNANCE",
        }
        with self.assertRaisesRegex(ValueError, "dedicated"):
            _build_store_from_env(env)

    def test_live_acceptance_builder_rejects_bucket_without_acceptance_suffix(self):
        from scripts.accept_b2_conditional_writes import _build_store_from_env
        env = {
            "B2_EVIDENCE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com",
            "B2_EVIDENCE_BUCKET": "prod-evidence",
            "B2_EVIDENCE_ACCEPTANCE_BUCKET": "temporary-test",
            "B2_EVIDENCE_APPLICATION_KEY_ID": "key",
            "B2_EVIDENCE_APPLICATION_KEY": "secret",
            "B2_EVIDENCE_RETENTION_DAYS": "1",
            "B2_EVIDENCE_RETENTION_MODE": "GOVERNANCE",
        }
        with self.assertRaisesRegex(ValueError, "dedicated"):
            _build_store_from_env(env)


    def test_installed_botocore_put_object_model_supports_if_none_match(self):
        try:
            from botocore.session import Session
        except ImportError:
            self.skipTest("optional B2 SDK is not installed in this workflow")
        model = Session().get_service_model("s3")
        members = model.operation_model("PutObject").input_shape.members
        self.assertIn("IfNoneMatch", members)
        self.assertIn("GetObjectRetention", model.operation_names)


if __name__ == "__main__": unittest.main()
