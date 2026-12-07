import base64
import json
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from layer1.onchain_event_manifest_config import load_onchain_event_manifest_trust_config_from_env
from layer1.onchain import OnChainIntelligenceEngine


class EventManifestTrustConfigTests(unittest.TestCase):
    def setUp(self):
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key()
        self.der = public_key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.env = {
            "ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON": json.dumps({
                "manifest-v1": base64.b64encode(self.der).decode("ascii"),
            }),
            "ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS": "manifest-v1",
            "ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID": "module9-owner-v1",
        }

    def test_loads_only_explicitly_trusted_ed25519_public_keys(self):
        config = load_onchain_event_manifest_trust_config_from_env(self.env)
        self.assertEqual(config.trusted_key_ids, frozenset({"manifest-v1"}))
        self.assertEqual(config.authority_id, "module9-owner-v1")
        self.assertEqual(set(config.public_keys), {"manifest-v1"})

    def test_empty_configuration_keeps_event_manifest_trust_disabled(self):
        config = load_onchain_event_manifest_trust_config_from_env({})
        self.assertEqual(dict(config.public_keys), {})
        self.assertEqual(config.trusted_key_ids, frozenset())
        self.assertEqual(config.authority_id, "")

    def test_partial_configuration_fails_closed(self):
        with self.assertRaises(ValueError):
            load_onchain_event_manifest_trust_config_from_env({
                "ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON": self.env["ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON"],
            })

    def test_invalid_der_or_non_ed25519_public_key_is_rejected(self):
        env = dict(self.env)
        env["ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON"] = json.dumps({
            "manifest-v1": base64.b64encode(b"not-a-public-key").decode("ascii"),
        })
        with self.assertRaises(ValueError):
            load_onchain_event_manifest_trust_config_from_env(env)

    def test_duplicate_json_key_ids_are_rejected(self):
        encoded = base64.b64encode(self.der).decode("ascii")
        env = dict(self.env)
        env["ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON"] = (
            '{"manifest-v1":"' + encoded + '","manifest-v1":"' + encoded + '"}'
        )
        with self.assertRaises(ValueError):
            load_onchain_event_manifest_trust_config_from_env(env)

    def test_engine_from_env_loads_event_manifest_trust_allowlist(self):
        env = dict(self.env)
        with patch.dict("os.environ", env, clear=True):
            engine = OnChainIntelligenceEngine.from_env(
                freshness_limits_seconds={"ethereum-mainnet": 3600},
            )
        self.assertEqual(set(engine.event_manifest_public_keys), {"manifest-v1"})
        self.assertEqual(engine.event_manifest_authority_id, "module9-owner-v1")

    def test_trusted_ids_must_be_unique_and_present_in_public_keyring(self):
        env = dict(self.env)
        env["ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS"] = "manifest-v1,missing-v2"
        with self.assertRaises(ValueError):
            load_onchain_event_manifest_trust_config_from_env(env)
        env["ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS"] = "manifest-v1,manifest-v1"
        with self.assertRaises(ValueError):
            load_onchain_event_manifest_trust_config_from_env(env)


if __name__ == "__main__":
    unittest.main()
