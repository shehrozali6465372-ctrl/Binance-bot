import unittest
from unittest.mock import patch

from scripts.audit_b2_bucket_config import audit_bucket, summarize_bucket


class B2BucketAuditTests(unittest.TestCase):
    def test_reports_lock_lifecycle_and_private_bucket_without_mutating(self):
        payload = {
            "buckets": [{
                "bucketName": "binance-w2e-db-backups-2026",
                "bucketType": "allPrivate",
                "lifecycleRules": [{
                    "fileNamePrefix": "postgres/daily/",
                    "daysFromUploadingToHiding": 14,
                    "daysFromHidingToDeleting": 1,
                }],
                "fileLockConfiguration": {
                    "isClientAuthorizedToRead": True,
                    "value": {
                        "isFileLockEnabled": True,
                        "defaultRetention": {"mode": "governance", "period": {"duration": 14, "unit": "days"}},
                    },
                },
            }]
        }
        with patch("scripts.audit_b2_bucket_config._authorize", return_value={"accountId": "acct", "apiUrl": "https://api.example", "authorizationToken": "token", "capabilities": ["listBuckets", "readBucketRetentions"]}), patch("scripts.audit_b2_bucket_config._list_bucket", return_value=payload) as list_bucket:
            result = audit_bucket("key-id", "key-secret", "binance-w2e-db-backups-2026")
        self.assertEqual(result["bucket_type"], "allPrivate")
        self.assertTrue(result["object_lock"]["enabled"])
        self.assertEqual(result["object_lock"]["default_retention_mode"], "governance")
        self.assertEqual(result["lifecycle_rules"][0]["days_from_uploading_to_hiding"], 14)
        list_bucket.assert_called_once()

    def test_fails_closed_when_key_cannot_read_bucket_retention(self):
        with patch("scripts.audit_b2_bucket_config._authorize", return_value={"accountId": "acct", "apiUrl": "https://api.example", "authorizationToken": "token", "capabilities": ["listBuckets"]}), patch("scripts.audit_b2_bucket_config._list_bucket", return_value={"buckets": [{"bucketName": "b", "fileLockConfiguration": {"isClientAuthorizedToRead": False, "value": None}, "lifecycleRules": []}]}):
            with self.assertRaisesRegex(ValueError, r"readBucketRetentions.*effective_capabilities=.*listBuckets"):
                audit_bucket("id", "secret", "b")

    def test_rejects_missing_or_duplicate_bucket(self):
        for buckets in ([], [{"bucketName": "b"}, {"bucketName": "b"}]):
            with self.subTest(buckets=buckets), patch("scripts.audit_b2_bucket_config._authorize", return_value={"accountId": "acct", "apiUrl": "https://api.example", "authorizationToken": "token", "capabilities": ["listBuckets", "readBucketRetentions"]}), patch("scripts.audit_b2_bucket_config._list_bucket", return_value={"buckets": buckets}):
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    audit_bucket("id", "secret", "b")

    def test_summary_never_contains_authorization_material(self):
        result = summarize_bucket({"bucketName": "b", "bucketType": "allPrivate", "lifecycleRules": [], "fileLockConfiguration": {"isClientAuthorizedToRead": True, "value": {"isFileLockEnabled": False, "defaultRetention": {"mode": None, "period": None}}}})
        rendered = repr(result)
        self.assertNotIn("authorizationToken", rendered)
        self.assertNotIn("applicationKey", rendered)
        self.assertFalse(result["object_lock"]["enabled"])


if __name__ == "__main__":
    unittest.main()

class B2AuditWorkflowSafetyTests(unittest.TestCase):
    def test_workflow_is_manual_default_branch_read_only_and_uses_shared_verified_b2_key(self):
        from pathlib import Path
        workflow = Path('.github/workflows/manual-audit-b2-bucket-config.yml').read_text(encoding='utf-8')
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn('contents: read', workflow)
        self.assertIn('ACTUAL_REF', workflow)
        self.assertIn('DEFAULT_BRANCH', workflow)
        self.assertIn('TRIGGERING_ACTOR', workflow)
        self.assertIn('Only the repository owner may run the B2 bucket configuration audit', workflow)
        self.assertIn('B2_APPLICATION_KEY_ID: ${{ secrets.B2_APPLICATION_KEY_ID }}', workflow)
        self.assertIn('B2_APPLICATION_KEY: ${{ secrets.B2_APPLICATION_KEY }}', workflow)
        self.assertNotIn('B2_AUDIT_APPLICATION_KEY_ID', workflow)
        self.assertNotIn('B2_AUDIT_APPLICATION_KEY:', workflow)
        self.assertIn('B2_BUCKET_NAME', workflow)
        self.assertIn('python scripts/audit_b2_bucket_config.py', workflow)
        self.assertNotIn('b2_update_bucket', workflow)
        self.assertNotIn('b2_create_bucket', workflow)
        self.assertNotIn('rclone delete', workflow)
        self.assertNotIn('writeBuckets', workflow)
