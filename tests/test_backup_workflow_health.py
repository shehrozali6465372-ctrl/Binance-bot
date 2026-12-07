import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

from scripts.check_backup_workflow_health import evaluate_latest_run, evaluate_expected_slots


class BackupWorkflowHealthTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)

    def run_record(self, *, created=None, status="completed", conclusion="success"):
        created = created or self.now - timedelta(hours=1)
        return {
            "created_at": created.isoformat().replace("+00:00", "Z"),
            "status": status,
            "conclusion": conclusion,
            "html_url": "https://github.com/example/repo/actions/runs/123",
        }

    def test_missing_scheduled_run_is_unhealthy(self):
        result = evaluate_latest_run([], now=self.now, max_age_hours=30)
        self.assertFalse(result["healthy"])
        self.assertIn("no scheduled run", result["reason"])

    def test_stale_scheduled_run_is_unhealthy(self):
        result = evaluate_latest_run(
            [self.run_record(created=self.now - timedelta(hours=31))],
            now=self.now,
            max_age_hours=30,
        )
        self.assertFalse(result["healthy"])
        self.assertIn("older than", result["reason"])

    def test_failed_scheduled_run_is_unhealthy(self):
        result = evaluate_latest_run(
            [self.run_record(conclusion="failure")], now=self.now, max_age_hours=30
        )
        self.assertFalse(result["healthy"])
        self.assertIn("failure", result["reason"])

    def test_expected_slot_detector_does_not_flag_slots_before_rollout(self):
        result = evaluate_expected_slots(
            [], now=datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(result["healthy"])
        self.assertEqual(result["checked_slots"], 0)
        self.assertEqual(
            result["reason"],
            "no freshness-monitor slots have reached their grace deadline yet",
        )

    def test_expected_slot_detector_flags_a_missed_due_slot(self):
        result = evaluate_expected_slots(
            [], now=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
            slots=[(6, 7), (12, 7), (18, 7), (23, 7)], grace_hours=2,
        )
        self.assertFalse(result["healthy"])
        self.assertIn("06:07", result["reason"])

    def test_expected_slot_detector_accepts_run_inside_grace_window(self):
        run = self.run_record(created=datetime(2026, 12, 7, 7, 30, tzinfo=timezone.utc))
        prior = [self.run_record(created=datetime(2026, 12, 6, h, 20, tzinfo=timezone.utc)) for h in (12, 18, 23)]
        result = evaluate_expected_slots(
            [run, *prior], now=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
            slots=[(6, 7), (12, 7), (18, 7), (23, 7)], grace_hours=2,
        )
        self.assertTrue(result["healthy"])

    def test_expected_slot_detector_flags_failed_slot_even_when_later_slot_succeeded(self):
        runs = [
            self.run_record(created=datetime(2026, 12, 7, 6, 20, tzinfo=timezone.utc), conclusion="failure"),
            *[self.run_record(created=datetime(2026, 12, 6, h, 20, tzinfo=timezone.utc)) for h in (12, 18, 23)],
        ]
        result = evaluate_expected_slots(
            runs, now=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        )
        self.assertFalse(result["healthy"])
        self.assertIn("concluded failure", result["reason"])

    def test_daily_backup_is_not_declared_missed_before_30_hour_staleness_limit(self):
        result = evaluate_latest_run(
            [self.run_record(created=self.now - timedelta(hours=18))],
            now=self.now,
            max_age_hours=30,
        )
        self.assertTrue(result["healthy"])

    def test_expected_slot_detector_rejects_run_still_in_progress_after_grace(self):
        run = self.run_record(
            created=datetime(2026, 12, 7, 6, 20, tzinfo=timezone.utc),
            status="in_progress",
            conclusion=None,
        )
        result = evaluate_expected_slots(
            [run],
            now=datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        )
        self.assertFalse(result["healthy"])
        self.assertIn("did not complete successfully", result["reason"])

    def test_expected_slot_detector_ignores_not_yet_due_slots(self):
        prior = [self.run_record(created=datetime(2026, 12, 6, h, 20, tzinfo=timezone.utc)) for h in (12, 18, 23)]
        result = evaluate_expected_slots(
            prior, now=datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc),
            slots=[(6, 7), (12, 7), (18, 7), (23, 7)], grace_hours=2,
        )
        self.assertTrue(result["healthy"])

    def test_recent_successful_scheduled_run_is_healthy(self):
        result = evaluate_latest_run([self.run_record()], now=self.now, max_age_hours=30)
        self.assertTrue(result["healthy"])

    def test_recent_in_progress_run_is_not_reported_as_failed(self):
        result = evaluate_latest_run(
            [self.run_record(status="in_progress", conclusion=None)],
            now=self.now,
            max_age_hours=30,
        )
        self.assertTrue(result["healthy"])


class BackupWorkflowHealthWorkflowTests(unittest.TestCase):
    def test_watchdog_runs_every_six_hours_read_only_and_uses_only_alert_secrets(self):
        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text()
        self.assertIn('cron: "11 3,9,15,21 * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("ALERT_SMTP_USERNAME:", workflow)
        self.assertIn("ALERT_SMTP_PASSWORD:", workflow)
        self.assertIn("ALERT_EMAIL_TO:", workflow)
        self.assertIn("python scripts/check_backup_workflow_health.py", workflow)
        self.assertNotIn("BACKUP_POSTGRES_DSN:", workflow)

    def test_freshness_monitor_has_tighter_staleness_window_than_daily_backup(self):
        from scripts.check_backup_workflow_health import WORKFLOWS
        self.assertEqual(WORKFLOWS["daily-database-backup.yml"], 30)
        self.assertEqual(WORKFLOWS["monitor-database-backup-freshness.yml"], 8)


if __name__ == "__main__":
    unittest.main()
