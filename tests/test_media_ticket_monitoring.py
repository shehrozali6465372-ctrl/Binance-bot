import unittest
from datetime import datetime, timedelta, timezone


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        return _Cursor(self.rows)


class MediaUploadBacklogMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    def test_reports_state_counts_ages_expired_leases_and_unacknowledged_uploads(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        rows = [
            {
                "state": "CLAIMED", "count": 2,
                "oldest_activity_at": self.now - timedelta(seconds=120),
                "expired_lease_count": 1,
                "oldest_expired_lease_at": self.now - timedelta(seconds=60),
                "unacknowledged_upload_count": 0,
            },
            {
                "state": "TICKET_ISSUED", "count": 1,
                "oldest_activity_at": self.now - timedelta(seconds=300),
                "expired_lease_count": 1,
                "oldest_expired_lease_at": self.now - timedelta(seconds=600),
                "unacknowledged_upload_count": 0,
            },
            {
                "state": "UPLOAD_IN_FLIGHT", "count": 3,
                "oldest_activity_at": self.now - timedelta(seconds=1800),
                "expired_lease_count": 0,
                "oldest_expired_lease_at": None,
                "unacknowledged_upload_count": 2,
            },
            {
                "state": "COMPLETED", "count": 10,
                "oldest_activity_at": self.now - timedelta(days=1),
                "expired_lease_count": 0,
                "oldest_expired_lease_at": None,
                "unacknowledged_upload_count": 0,
            },
            {
                "state": "FAILED", "count": 1,
                "oldest_activity_at": self.now - timedelta(hours=2),
                "expired_lease_count": 0,
                "oldest_expired_lease_at": None,
                "unacknowledged_upload_count": 0,
            },
        ]
        connection = _Connection(rows)

        result = monitor_media_upload_backlog(connection, now=self.now)

        self.assertEqual(result["state_counts"], {
            "CLAIMED": 2, "TICKET_ISSUED": 1, "UPLOAD_IN_FLIGHT": 3,
            "COMPLETED": 10, "FAILED": 1,
        })
        self.assertEqual(result["pending_count"], 6)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["expired_lease_count"], 2)
        self.assertEqual(result["unacknowledged_upload_count"], 2)
        self.assertEqual(result["oldest_pending_age_seconds"], 1800)
        self.assertEqual(result["oldest_failed_age_seconds"], 7200)
        self.assertEqual(result["oldest_expired_lease_age_seconds"], 600)

    def test_monitor_query_is_select_only_and_never_reads_ticket_or_owner_secrets(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        connection = _Connection([])
        monitor_media_upload_backlog(connection, now=self.now)

        self.assertEqual(len(connection.statements), 1)
        sql, params = connection.statements[0]
        normalized = " ".join(sql.upper().split())
        self.assertTrue(normalized.startswith("SELECT "))
        self.assertNotIn("ENCRYPTED_TICKET", normalized)
        self.assertNotIn("OWNER_TOKEN", normalized)
        self.assertNotIn("INSERT ", normalized)
        self.assertNotIn("UPDATE ", normalized)
        self.assertNotIn("DELETE ", normalized)
        self.assertEqual(params, (self.now, self.now))

    def test_empty_backlog_returns_zero_counts_and_null_ages(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        result = monitor_media_upload_backlog(_Connection([]), now=self.now)

        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(result["failed_count"], 0)
        self.assertEqual(result["expired_lease_count"], 0)
        self.assertEqual(result["unacknowledged_upload_count"], 0)
        self.assertIsNone(result["oldest_pending_age_seconds"])
        self.assertIsNone(result["oldest_failed_age_seconds"])

    def test_unknown_persisted_state_fails_closed(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        connection = _Connection([{
            "state": "UNRECOGNIZED", "count": 1,
            "oldest_activity_at": self.now, "expired_lease_count": 0,
            "oldest_expired_lease_at": None, "unacknowledged_upload_count": 0,
        }])
        with self.assertRaisesRegex(ValueError, "unknown media upload state"):
            monitor_media_upload_backlog(connection, now=self.now)

    def test_invalid_or_negative_aggregate_values_fail_closed(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        connection = _Connection([{
            "state": "CLAIMED", "count": -1,
            "oldest_activity_at": self.now, "expired_lease_count": 0,
            "oldest_expired_lease_at": None, "unacknowledged_upload_count": 0,
        }])
        with self.assertRaisesRegex(ValueError, "aggregate count"):
            monitor_media_upload_backlog(connection, now=self.now)

    def test_upload_in_flight_age_prefers_upload_start_over_ticket_issue_time(self):
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        connection = _Connection([])
        monitor_media_upload_backlog(connection, now=self.now)
        sql = " ".join(connection.statements[0][0].upper().split())

        self.assertIn(
            "COALESCE(PUT_ACKNOWLEDGED_AT, UPLOAD_STARTED_AT, TICKET_ISSUED_AT, UPDATED_AT)",
            sql,
        )


if __name__ == "__main__":
    unittest.main()
