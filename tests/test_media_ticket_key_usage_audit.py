import unittest

from scripts.audit_media_ticket_key_usage import audit_media_ticket_key_usage


class FakeResult:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows


class FakeConnection:
    def __init__(self, rows): self.rows = rows; self.queries = []
    def execute(self, query, params=()):
        self.queries.append((query, params))
        if "publication_media_upload_intents" in query:
            return FakeResult(self.rows)
        raise AssertionError("unexpected query")


class MediaTicketKeyUsageAuditTests(unittest.TestCase):
    def test_empty_inventory_is_pass_but_not_full_retirement_proof(self):
        report = audit_media_ticket_key_usage(
            FakeConnection([]), retiring_key_id="old-key", configured_key_ids={"active-key"},
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["ticket_count"], 0)
        self.assertTrue(report["database_retirement_clear"])
        self.assertFalse(report["full_retirement_proven"])

    def test_reports_key_counts_without_ciphertext(self):
        rows = [
            {"ticket_key_id": "old-key", "state": "UPLOAD_IN_FLIGHT", "ticket_count": 2,
             "key_id_mismatch_count": 0, "malformed_envelope_count": 0},
            {"ticket_key_id": "active-key", "state": "UPLOAD_IN_FLIGHT", "ticket_count": 1,
             "key_id_mismatch_count": 0, "malformed_envelope_count": 0},
        ]
        report = audit_media_ticket_key_usage(
            FakeConnection(rows), configured_key_ids={"old-key", "active-key"},
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["ticket_count"], 3)
        self.assertEqual(report["key_ids"], ["active-key", "old-key"])
        self.assertNotIn("ciphertext", str(report).lower())

    def test_fails_when_persisted_key_is_not_configured(self):
        rows = [{"ticket_key_id": "retired-key", "state": "UPLOAD_IN_FLIGHT", "ticket_count": 1,
                 "key_id_mismatch_count": 0, "malformed_envelope_count": 0}]
        report = audit_media_ticket_key_usage(FakeConnection(rows), configured_key_ids={"active-key"})
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["missing_configured_key_ids"], ["retired-key"])

    def test_fails_on_envelope_key_mismatch_or_malformed_envelope(self):
        rows = [{"ticket_key_id": "active-key", "state": "UPLOAD_IN_FLIGHT", "ticket_count": 2,
                 "key_id_mismatch_count": 1, "malformed_envelope_count": 1}]
        report = audit_media_ticket_key_usage(FakeConnection(rows), configured_key_ids={"active-key"})
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["key_id_mismatch_count"], 1)
        self.assertEqual(report["malformed_envelope_count"], 1)

    def test_retirement_clear_only_covers_current_database_inventory(self):
        rows = [{"ticket_key_id": "active-key", "state": "UPLOAD_IN_FLIGHT", "ticket_count": 1,
                 "key_id_mismatch_count": 0, "malformed_envelope_count": 0}]
        report = audit_media_ticket_key_usage(
            FakeConnection(rows), retiring_key_id="old-key", configured_key_ids={"active-key"},
        )
        self.assertTrue(report["database_retirement_clear"])
        self.assertFalse(report["full_retirement_proven"])
        self.assertEqual(report["retiring_key_ticket_count"], 0)

    def test_rejects_invalid_key_id(self):
        with self.assertRaisesRegex(ValueError, "retiring key ID"):
            audit_media_ticket_key_usage(FakeConnection([]), retiring_key_id="bad key")


if __name__ == "__main__":
    unittest.main()
