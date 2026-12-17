import unittest
from pathlib import Path

from scripts.check_backup_workflow_health import FRESHNESS_SLOTS_UTC, SCHEDULES, WORKFLOWS


class HourlyBackupRpoTests(unittest.TestCase):
    def test_hourly_backup_is_checked_for_every_half_hour_slot(self):
        self.assertEqual(WORKFLOWS["hourly-database-backup.yml"], 1)
        schedule = SCHEDULES["hourly-database-backup.yml"]
        self.assertEqual(len(schedule["slots"]), 48)
        self.assertEqual(schedule["slots"][:4], ((0, 7), (0, 37), (1, 7), (1, 37)))
        self.assertAlmostEqual(schedule["grace_hours"], 1 / 3)

    def test_freshness_monitor_runs_every_fifteen_minutes(self):
        self.assertEqual(len(FRESHNESS_SLOTS_UTC), 4)
        self.assertEqual(WORKFLOWS["monitor-database-backup-freshness.yml"], 1)
        self.assertEqual(SCHEDULES["monitor-database-backup-freshness.yml"]["grace_hours"], 2)

    def test_hourly_backup_workflow_uses_unique_timestamped_archives_and_bypasses_daily_marker(self):
        workflow = Path(".github/workflows/hourly-database-backup.yml").read_text()
        self.assertIn('cron: "7,37 * * * *"', workflow)
        self.assertIn('BACKUP_RECOVERY_DISPATCH: "true"', workflow)
        self.assertIn("python scripts/backup_postgres_to_b2.py", workflow)
        self.assertIn("secrets.BACKUP_POSTGRES_DSN", workflow)
        self.assertIn("secrets.B2_APPLICATION_KEY_ID", workflow)
        self.assertIn("secrets.B2_APPLICATION_KEY", workflow)

    def test_freshness_workflow_checks_every_fifteen_minutes(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn('cron: "*/15 * * * *"', workflow)

    def test_backup_exports_serialize_but_read_only_freshness_monitor_does_not_block_upload(self):
        backup_workflows = [
            Path(".github/workflows/daily-database-backup.yml").read_text(),
            Path(".github/workflows/hourly-database-backup.yml").read_text(),
        ]
        freshness_workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()

        for workflow in backup_workflows:
            with self.subTest(workflow=workflow.splitlines()[0]):
                self.assertRegex(workflow, r"(?m)^  group: binance-production-db-backup$")
                self.assertIn("cancel-in-progress: false", workflow)

        self.assertRegex(
            freshness_workflow,
            r"(?m)^  group: binance-production-db-backup-freshness-monitor$",
        )
        self.assertNotRegex(
            freshness_workflow,
            r"(?m)^  group: binance-production-db-backup$",
        )
        self.assertIn("cancel-in-progress: false", freshness_workflow)


if __name__ == "__main__":
    unittest.main()
