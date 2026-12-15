import json
import unittest
from unittest.mock import patch

from scripts.preflight_onchain_runtime import audit_onchain_runtime_config


TEST_KEY = b"test-only-onchain-runtime-preflight-key-32-bytes"
VALID_ENV = {
    "POSTGRES_DSN": "postgresql://worker:REDACTED@db.example.neon.tech/binance_publisher_production?sslmode=verify-full",
    "ONCHAIN_EXPECTED_DATABASE_NAME": "binance_publisher_production",
    "ONCHAIN_EXPECTED_DATABASE_HOST": "db.example.neon.tech",
    "ONCHAIN_MIGRATION_ROLE": "binance_publisher_migrator",
    "ONCHAIN_APPLICATION_ROLE": "binance_publisher_app",
    "ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES": "1048576",
    "ALCHEMY_API_KEY": "test_alchemy_key",
    "XRPL_PROVIDER": "chainstack",
    "CHAINSTACK_XRPL_ENDPOINT": "https://xrpl-mainnet.core.chainstack.com/test-token",
    "ONCHAIN_RECEIPT_HMAC_KEYRING_JSON": json.dumps({"test-v1": TEST_KEY.hex()}),
    "ONCHAIN_RECEIPT_ACTIVE_KEY_ID": "test-v1",
    "ONCHAIN_RECEIPT_TRUSTED_KEY_IDS": "test-v1",
}


class OnChainRuntimePreflightTests(unittest.TestCase):
    def test_empty_environment_reports_exact_missing_settings_without_values(self):
        report = audit_onchain_runtime_config({})
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(
            set(report["missing_settings"]),
            set(VALID_ENV),
        )
        self.assertEqual(report["validation_errors"], {})
        self.assertEqual(report["side_effects"], {
            "provider_calls": 0, "database_connections": 0, "writes": 0,
        })
        self.assertNotIn("test_alchemy_key", repr(report))
        self.assertNotIn("test-token", repr(report))
        self.assertNotIn(TEST_KEY.hex(), repr(report))

    def test_valid_settings_are_configured_but_never_reported_as_activated(self):
        with patch("urllib.request.urlopen") as urlopen:
            report = audit_onchain_runtime_config(VALID_ENV)
        self.assertEqual(report["status"], "CONFIGURED_BUT_NOT_ACTIVATED")
        self.assertEqual(report["missing_settings"], [])
        self.assertTrue(all(value in {"PASS", "PRESENT", "NOT_REQUIRED"} for value in report["checks"].values()))
        self.assertEqual(report["checks"]["XRPL_PROVIDER"], "PASS")
        self.assertEqual(report["runtime_activation"], "NOT_VERIFIED")
        self.assertEqual(report["side_effects"]["provider_calls"], 0)
        self.assertEqual(report["side_effects"]["database_connections"], 0)
        urlopen.assert_not_called()
        self.assertNotIn("test_alchemy_key", repr(report))
        self.assertNotIn("test-token", repr(report))
        self.assertNotIn(TEST_KEY.hex(), repr(report))

    def test_partial_event_manifest_trust_configuration_is_reported_invalid(self):
        env = {
            **VALID_ENV,
            "ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON": "{}",
        }
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_EVENT_MANIFEST_TRUST_CONFIG"], "INVALID")
        self.assertIn("ONCHAIN_EVENT_MANIFEST_TRUST_CONFIG", report["blocking_settings"])
        self.assertNotIn("{}", repr(report))

    def test_enabled_evidence_capture_requires_b2_and_isolated_signer_configuration(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV,
            "ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "true",
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_EVIDENCE_CAPTURE_ENABLED"], "PASS")
        self.assertEqual(report["checks"]["B2_EVIDENCE_CAPTURE_CONFIG"], "NOT_CONFIGURED")
        self.assertEqual(report["checks"]["ONCHAIN_EVENT_MANIFEST_SIGNER_CONFIG"], "NOT_CONFIGURED")
        self.assertIn("B2_EVIDENCE_APPLICATION_KEY", report["missing_settings"])
        self.assertIn("ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON", report["missing_settings"])
        self.assertNotIn("test_alchemy_key", repr(report))

    def test_valid_evidence_capture_configuration_is_never_reported_as_activated(self):
        import base64
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        public_der = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        env = {
            **VALID_ENV,
            "ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "true",
            "ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON": json.dumps({
                "manifest-v1": base64.b64encode(public_der).decode("ascii"),
            }),
            "ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS": "manifest-v1",
            "ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID": "authority-v1",
            "ONCHAIN_EVENT_MANIFEST_KEY_ID": "manifest-v1",
            "ONCHAIN_EVENT_MANIFEST_SIGNER_SOCKET": "/run/onchain-signer.sock",
            "B2_EVIDENCE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com",
            "B2_EVIDENCE_BUCKET": "test-evidence-bucket",
            "B2_EVIDENCE_KEY_ID": "b2-key-v1",
            "B2_EVIDENCE_AGE_RECIPIENT": "age1" + "a" * 30,
            "B2_EVIDENCE_AGE_IDENTITY_FILE": "/run/secrets/age-identity",
            "B2_EVIDENCE_RETENTION_DAYS": "30",
            "B2_EVIDENCE_RETENTION_MODE": "COMPLIANCE",
            "B2_EVIDENCE_APPLICATION_KEY_ID": "test-b2-id",
            "B2_EVIDENCE_APPLICATION_KEY": "test-b2-secret",
        }
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "CONFIGURED_BUT_NOT_ACTIVATED")
        self.assertEqual(report["checks"]["B2_EVIDENCE_CAPTURE_CONFIG"], "PASS")
        self.assertEqual(report["checks"]["ONCHAIN_EVENT_MANIFEST_SIGNER_CONFIG"], "PASS")
        self.assertEqual(report["runtime_activation"], "NOT_VERIFIED")
        self.assertEqual(report["side_effects"], {
            "provider_calls": 0, "database_connections": 0, "writes": 0,
        })
        self.assertNotIn("test-b2-secret", repr(report))
        self.assertNotIn("age1", repr(report))

    def test_enabled_evidence_capture_rejects_duplicate_restore_identity_ids(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV,
            "ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "true",
            "B2_EVIDENCE_S3_ENDPOINT": "https://s3.us-west-004.backblazeb2.com",
            "B2_EVIDENCE_BUCKET": "test-evidence-bucket",
            "B2_EVIDENCE_KEY_ID": "active-key-v1",
            "B2_EVIDENCE_AGE_RECIPIENT": "age1" + "a" * 30,
            "B2_EVIDENCE_AGE_IDENTITY_FILE": "/run/secrets/age-identity",
            "B2_EVIDENCE_AGE_RESTORE_IDENTITIES_JSON": '{"old-key":"/old/a","old-key":"/old/b"}',
            "B2_EVIDENCE_RETENTION_DAYS": "30",
            "B2_EVIDENCE_RETENTION_MODE": "COMPLIANCE",
            "B2_EVIDENCE_APPLICATION_KEY_ID": "test-b2-id",
            "B2_EVIDENCE_APPLICATION_KEY": "test-b2-secret",
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["B2_EVIDENCE_CAPTURE_CONFIG"], "INVALID")
        self.assertNotIn("/old/a", repr(report))
        self.assertNotIn("test-b2-secret", repr(report))

    def test_invalid_evidence_capture_toggle_blocks_preflight(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV,
            "ONCHAIN_EVIDENCE_CAPTURE_ENABLED": "sometimes",
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_EVIDENCE_CAPTURE_ENABLED"], "INVALID")

    def test_missing_or_invalid_database_target_identity_blocks_runtime_preflight(self):
        missing = dict(VALID_ENV); missing.pop("ONCHAIN_EXPECTED_DATABASE_HOST")
        report = audit_onchain_runtime_config(missing)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("ONCHAIN_EXPECTED_DATABASE_HOST", report["missing_settings"])
        invalid = {**VALID_ENV, "ONCHAIN_EXPECTED_DATABASE_NAME": "bad database name"}
        report = audit_onchain_runtime_config(invalid)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_EXPECTED_DATABASE_NAME"], "INVALID")
        self.assertNotIn("REDACTED", repr(report))

    def test_invalid_response_cap_is_reported_without_echoing_other_secrets(self):
        env = {**VALID_ENV, "ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES": "9000000"}
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES"], "INVALID")
        self.assertIn("ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES", report["blocking_settings"])
        self.assertNotIn("test_alchemy_key", repr(report))

    def test_invalid_chainstack_endpoint_is_not_echoed(self):
        secret_endpoint = "https://user:password@attacker.example/private-token"
        report = audit_onchain_runtime_config({
            **VALID_ENV, "CHAINSTACK_XRPL_ENDPOINT": secret_endpoint,
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["CHAINSTACK_XRPL_ENDPOINT"], "INVALID")
        self.assertNotIn("password", repr(report))
        self.assertNotIn("private-token", repr(report))

    def test_enabled_aggregation_requires_explicit_mapping_threshold_configuration(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV, "ONCHAIN_AGGREGATION_ENABLED": "true",
            "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "1048576",
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_AGGREGATION_ENABLED"], "PASS")
        self.assertEqual(
            report["checks"]["ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON"],
            "NOT_CONFIGURED",
        )
        self.assertEqual(report["side_effects"]["database_connections"], 0)

    def test_enabled_aggregation_validates_threshold_shape_without_echoing_values(self):
        env = {
            **VALID_ENV,
            "ONCHAIN_AGGREGATION_ENABLED": "true",
            "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": '{"btc-native-v1":"0.25"}',
            "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "1048576",
        }
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "CONFIGURED_BUT_NOT_ACTIVATED")
        self.assertEqual(report["checks"]["ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON"], "PASS")
        self.assertNotIn("btc-native-v1", repr(report))
        self.assertNotIn("0.25", repr(report))
        self.assertEqual(report["runtime_activation"], "NOT_VERIFIED")

    def test_enabled_aggregation_rejects_non_positive_thresholds_and_duplicate_mapping_ids(self):
        for raw in ('{"btc-native-v1":"0"}', '{"btc-native-v1":"-1"}',
                    '{"btc-native-v1":"1","btc-native-v1":"2"}'):
            with self.subTest(raw=raw):
                report = audit_onchain_runtime_config({
                    **VALID_ENV, "ONCHAIN_AGGREGATION_ENABLED": "true",
                    "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": raw,
                    "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "1048576",
                })
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["checks"]["ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON"], "INVALID")

    def test_enabled_aggregation_requires_explicit_scratch_byte_limit(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV,
            "ONCHAIN_AGGREGATION_ENABLED": "true",
            "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": '{"btc-native-v1":"1"}',
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES"], "NOT_CONFIGURED")
        self.assertIn("ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES", report["missing_settings"])

    def test_enabled_aggregation_rejects_invalid_scratch_byte_limit_without_echoing_value(self):
        report = audit_onchain_runtime_config({
            **VALID_ENV,
            "ONCHAIN_AGGREGATION_ENABLED": "true",
            "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON": '{"btc-native-v1":"1"}',
            "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES": "-2048",
        })
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES"], "INVALID")
        self.assertIn("ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES", report["blocking_settings"])
        self.assertNotIn("-2048", repr(report))

    def test_disabled_aggregation_does_not_require_thresholds(self):
        report = audit_onchain_runtime_config({**VALID_ENV, "ONCHAIN_AGGREGATION_ENABLED": "false"})
        self.assertEqual(report["status"], "CONFIGURED_BUT_NOT_ACTIVATED")
        self.assertEqual(report["runtime_activation"], "NOT_VERIFIED")

    def test_verification_only_keyring_is_not_accepted_as_runtime_signer_configuration(self):
        env = {
            **VALID_ENV,
            "ONCHAIN_RECEIPT_ACTIVE_KEY_ID": "",
            "ONCHAIN_RECEIPT_TRUSTED_KEY_IDS": "test-v1",
        }
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["ONCHAIN_RECEIPT_HMAC_KEYRING_JSON"], "PASS")
        self.assertEqual(report["checks"]["ONCHAIN_RECEIPT_ACTIVE_KEY_ID"], "NOT_CONFIGURED")
        self.assertIn("ONCHAIN_RECEIPT_ACTIVE_KEY_ID", report["blocking_settings"])


if __name__ == "__main__":
    unittest.main()

class PublicXrplRuntimePreflightTests(unittest.TestCase):
    def test_explicit_public_provider_is_validated_without_requiring_chainstack_endpoint(self):
        from layer1.onchain_providers import _max_provider_response_bytes_from_env
        env = {
            **VALID_ENV,
            "XRPL_PROVIDER": "xrplcluster",
            "XRPL_PUBLIC_ENDPOINT": "https://xrplcluster.com/",
        }
        env.pop("CHAINSTACK_XRPL_ENDPOINT")
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "CONFIGURED_BUT_NOT_ACTIVATED")
        self.assertEqual(report["checks"]["XRPL_PROVIDER"], "PASS")
        self.assertEqual(report["checks"]["XRPL_PUBLIC_ENDPOINT"], "PASS")
        self.assertEqual(report["checks"]["CHAINSTACK_XRPL_ENDPOINT"], "NOT_REQUIRED")
        self.assertEqual(report["side_effects"]["provider_calls"], 0)

    def test_public_provider_rejects_unapproved_endpoint_and_never_echoes_it(self):
        secret_endpoint = "https://user:secret@attacker.example/private"
        env = {**VALID_ENV, "XRPL_PROVIDER": "xrplcluster", "XRPL_PUBLIC_ENDPOINT": secret_endpoint}
        report = audit_onchain_runtime_config(env)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["XRPL_PUBLIC_ENDPOINT"], "INVALID")
        self.assertNotIn("user:secret@attacker.example/private", repr(report))
        self.assertNotIn("attacker.example", repr(report))

    def test_unknown_provider_fails_closed(self):
        report = audit_onchain_runtime_config({**VALID_ENV, "XRPL_PROVIDER": "automatic"})
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["XRPL_PROVIDER"], "INVALID")
