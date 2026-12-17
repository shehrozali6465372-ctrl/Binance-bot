import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

from unittest.mock import Mock

from scripts.check_backup_freshness import evaluate_inventory, evaluate_inventory_with_retry


class BackupFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

    def item(self, name, modified):
        return {"Name": name, "ModTime": modified.isoformat().replace("+00:00", "Z"), "IsDir": False}

    def test_accepts_latest_valid_backup_within_freshness_window(self):
        items = [
            self.item("binance_publisher_production-20261205T123041Z.dump.age", self.now - timedelta(hours=23)),
            self.item("binance_publisher_production-20261206T091650Z.dump.age", self.now - timedelta(minutes=10)),
        ]
        result = evaluate_inventory(items, now=self.now, max_age_hours=36)
        self.assertEqual(result["name"], "binance_publisher_production-20261206T091650Z.dump.age")
        self.assertEqual(result["age_seconds"], 600)

    def test_default_freshness_window_matches_one_hour_rpo(self):
        fresh = [self.item("binance_publisher_production-20261206T110100Z.dump.age", self.now - timedelta(minutes=59))]
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        self.assertEqual(evaluate_inventory(fresh, now=self.now)["age_seconds"], 59 * 60)
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory(stale, now=self.now)

    def test_retries_stale_inventory_during_concurrent_backup_then_passes(self):
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        fresh = [self.item("binance_publisher_production-20261206T115500Z.dump.age", self.now - timedelta(minutes=5))]
        fetch = Mock(side_effect=[stale, fresh])
        pause = Mock()
        result = evaluate_inventory_with_retry(fetch, now=self.now, attempts=2, delay_seconds=30, sleep=pause)
        self.assertEqual(result["age_seconds"], 300)
        self.assertEqual(fetch.call_count, 2)
        pause.assert_called_once_with(30)

    def test_retry_exhaustion_still_fails_closed_on_stale_inventory(self):
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        fetch = Mock(return_value=stale)
        pause = Mock()
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory_with_retry(fetch, now=self.now, attempts=3, delay_seconds=7, sleep=pause)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(pause.call_count, 2)

    def test_future_timestamp_fails_immediately_without_retry(self):
        future = [self.item("binance_publisher_production-20261206T120000Z.dump.age", self.now + timedelta(minutes=6))]
        fetch = Mock(return_value=future)
        pause = Mock()
        with self.assertRaisesRegex(ValueError, "future"):
            evaluate_inventory_with_retry(fetch, now=self.now, attempts=5, sleep=pause)
        fetch.assert_called_once_with()
        pause.assert_not_called()

    def test_rejects_empty_inventory(self):
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory([], now=self.now)

    def test_rejects_stale_latest_backup(self):
        items = [self.item("binance_publisher_production-20261204T234404Z.dump.age", self.now - timedelta(hours=37))]
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory(items, now=self.now, max_age_hours=36)

    def test_ignores_directories_and_unrelated_objects(self):
        items = [
            {"Name": "folder", "ModTime": self.now.isoformat(), "IsDir": True},
            self.item("notes.txt", self.now),
        ]
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory(items, now=self.now)

    def test_rejects_future_modification_timestamp_beyond_clock_skew(self):
        items = [self.item("binance_publisher_production-20261206T120000Z.dump.age", self.now + timedelta(minutes=6))]
        with self.assertRaisesRegex(ValueError, "future"):
            evaluate_inventory(items, now=self.now)

    def test_ignores_malformed_backup_names(self):
        items = [self.item("binance_publisher_production-latest.dump.age", self.now)]
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory(items, now=self.now)


class BackupFreshnessWorkflowTests(unittest.TestCase):
    def test_monitor_is_read_only_by_default_and_owner_gated_for_dispatch(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("group: binance-production-db-backup-freshness-monitor", workflow)
        self.assertNotIn("group: binance-production-db-backup\n", workflow)
        backup_workflow = Path(".github/workflows/hourly-database-backup.yml").read_text()
        self.assertIn("group: binance-production-db-backup\n", backup_workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("permissions:\n  actions: write\n  contents: read", workflow)
        self.assertIn("if: vars.BACKUP_AUTO_RECOVERY_ENABLED == 'true'", workflow)
        self.assertIn("python scripts/recover_hourly_backup_if_stale.py", workflow)
        self.assertIn("B2_APPLICATION_KEY_ID:", workflow)
        self.assertIn("B2_APPLICATION_KEY:", workflow)
        self.assertIn("python scripts/check_backup_freshness.py", workflow)
        self.assertIn("1-hour RPO target", workflow)
        self.assertNotIn("BACKUP_POSTGRES_DSN:", workflow)


if __name__ == "__main__":
    unittest.main()
