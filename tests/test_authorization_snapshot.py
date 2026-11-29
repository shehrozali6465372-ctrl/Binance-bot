import unittest

from layer1.authorization_snapshot import verify_authorization_snapshot


class AuthorizationSnapshotTests(unittest.TestCase):
    def test_rejects_non_object_snapshot(self):
        with self.assertRaisesRegex(ValueError, "schema is invalid"):
            verify_authorization_snapshot([], "a" * 64)

    def test_rejects_incomplete_snapshot(self):
        with self.assertRaisesRegex(ValueError, "schema is invalid"):
            verify_authorization_snapshot({}, "a" * 64)

    def test_rejects_tampered_authorization_identity(self):
        payload = {
            "authorization_id": "a" * 64,
            "symbol": "BTC", "asset_id": "coingecko:bitcoin",
            "draft_id": "draft-1", "research_package_id": "research-1",
            "editorial_brief_id": "brief-1", "event_id": "event-1",
            "approved_claim_ids": ["b" * 64], "draft_provenance_hash": "c" * 64,
            "content_hash": "d" * 64, "image_hashes": ["e" * 64],
            "eligibility_snapshot_at": "2026-11-30T00:00:00+00:00",
            "eligibility_max_age_seconds": 3600, "event_state": "ACTIVE",
            "evidence_status": "VERIFIED", "text_validation_status": "PASS",
            "visual_validation_status": "PASS", "quota_reservation_id": "quota-1",
            "repetition_hard_hours": 24, "duplicate_policy_passed": True,
            "created_at": "2026-11-30T00:00:00+00:00",
            "expires_at": "2026-11-30T00:05:00+00:00",
        }
        with self.assertRaisesRegex(ValueError, "integrity check failed"):
            verify_authorization_snapshot(payload, payload["authorization_id"])


if __name__ == "__main__":
    unittest.main()
