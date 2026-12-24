import base64
import unittest
from unittest.mock import patch

from scripts.provision_b2_readonly_key import (
    build_create_key_request, validate_created_key, encrypt_key_payload,
)


class B2KeyProvisioningTests(unittest.TestCase):
    def test_create_request_is_exactly_bucket_and_prefix_scoped(self):
        self.assertEqual(build_create_key_request('acct', 'bucket-id'), {
            'accountId': 'acct',
            'capabilities': ['listFiles', 'readFiles', 'shareFiles'],
            'keyName': 'binance-backup-readonly-verifier-v2',
            'bucketIds': ['bucket-id'],
            'namePrefix': 'postgres/daily/',
        })

    def test_rejects_master_without_required_creation_and_inventory_capabilities(self):
        for caps in (['listBuckets', 'listKeys'], ['writeKeys', 'listKeys'], ['listBuckets', 'writeKeys']):
            with self.subTest(caps=caps), self.assertRaisesRegex(ValueError, 'required master capabilities'):
                from scripts.provision_b2_readonly_key import validate_master_capabilities
                validate_master_capabilities(caps)

    def test_rejects_missing_or_duplicate_bucket_id(self):
        from scripts.provision_b2_readonly_key import resolve_bucket_id
        for buckets in ([], [{'bucketName': 'binance-w2e-db-backups-2026', 'bucketId': 'a'}, {'bucketName': 'binance-w2e-db-backups-2026', 'bucketId': 'b'}], [{'bucketName': 'binance-w2e-db-backups-2026'}]):
            with self.subTest(buckets=buckets), self.assertRaisesRegex(ValueError, 'exactly one bucket with an ID'):
                resolve_bucket_id({'buckets': buckets}, 'binance-w2e-db-backups-2026')

    def test_existing_key_name_prevents_duplicate_creation(self):
        from scripts.provision_b2_readonly_key import ensure_key_name_available
        with self.assertRaisesRegex(ValueError, 'already exists'):
            ensure_key_name_available({'keys': [{'keyName': 'binance-backup-readonly-verifier-v2'}]}, 'binance-backup-readonly-verifier-v2')
        with self.assertRaisesRegex(ValueError, 'inventory is incomplete'):
            ensure_key_name_available({'keys': [], 'nextApplicationKeyId': 'next'}, 'binance-backup-readonly-verifier-v2')

    def test_rejects_returned_key_with_wrong_scope_or_capabilities(self):
        good = {'applicationKeyId': 'id', 'applicationKey': 'secret', 'capabilities': ['listFiles', 'readFiles', 'shareFiles'], 'bucketIds': ['bucket-id'], 'namePrefix': 'postgres/daily/'}
        validate_created_key(good, 'bucket-id')
        for change in ({'capabilities': ['listFiles', 'readFiles', 'writeFiles']}, {'bucketIds': ['other']}, {'namePrefix': 'postgres/' }):
            bad = {**good, **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_created_key(bad, 'bucket-id')

    def test_encrypted_payload_does_not_contain_plaintext(self):
        from cryptography.hazmat.primitives.asymmetric import rsa, padding
        from cryptography.hazmat.primitives import hashes, serialization
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_der = private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        payload = {'applicationKeyId': 'sensitive-id', 'applicationKey': 'sensitive-secret'}
        encrypted = encrypt_key_payload(payload, base64.b64encode(public_der).decode())
        self.assertNotIn('sensitive-secret', encrypted)
        clear = private.decrypt(base64.b64decode(encrypted), padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        self.assertIn(b'sensitive-secret', clear)


if __name__ == '__main__':
    unittest.main()

class B2ProvisioningWorkflowSafetyTests(unittest.TestCase):
    def test_workflow_is_manual_owner_only_main_only_and_ciphertext_artifact_only(self):
        from pathlib import Path
        workflow = Path('.github/workflows/provision-b2-readonly-verifier-key.yml').read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn('TRIGGERING_ACTOR', workflow)
        self.assertIn('secrets.B2_APPLICATION_KEY_ID', workflow)
        self.assertIn('secrets.B2_APPLICATION_KEY', workflow)
        self.assertIn('retention-days: 1', workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertNotIn('B2_READONLY_VERIFIER_KEY:', workflow)
        self.assertNotIn('writeFiles', workflow)
