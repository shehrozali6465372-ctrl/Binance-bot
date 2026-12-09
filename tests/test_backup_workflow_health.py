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

    def test_requested_waiting_and_pending_workflow_runs_are_healthy_in_flight_states(self):
        for status in ("requested", "waiting", "pending"):
            with self.subTest(status=status):
                result = evaluate_latest_run(
                    [self.run_record(status=status, conclusion=None)],
                    now=self.now,
                    max_age_hours=30,
                )
                self.assertTrue(result["healthy"], result["reason"])
                self.assertIn("in-flight", result["reason"])

    def test_unknown_workflow_run_status_fails_closed(self):
        result = evaluate_latest_run(
            [self.run_record(status="unexpected_status", conclusion=None)],
            now=self.now,
            max_age_hours=30,
        )
        self.assertFalse(result["healthy"])
        self.assertIn("unknown workflow run status", result["reason"])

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
        self.assertEqual(WORKFLOWS["backup-workflow-health-alert.yml"], 8)


class BackupWorkflowScheduleCoverageTests(unittest.TestCase):
    def test_schedule_registry_includes_daily_backup_freshness_and_watchdog(self):
        from scripts.check_backup_workflow_health import SCHEDULES, WORKFLOWS

        self.assertEqual(
            set(WORKFLOWS),
            {
                "daily-database-backup.yml",
                "monitor-database-backup-freshness.yml",
                "backup-workflow-health-alert.yml",
            },
        )
        self.assertEqual(SCHEDULES["daily-database-backup.yml"]["slots"], ((3, 30),))
        self.assertEqual(
            SCHEDULES["backup-workflow-health-alert.yml"]["slots"],
            ((3, 11), (9, 11), (15, 11), (21, 11)),
        )

    def test_collect_health_alerts_for_late_backup_and_missing_watchdog_slots(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health

        now = datetime(2026, 12, 7, 21, 37, tzinfo=timezone.utc)
        workflows = [
            {"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 443455756, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        responses = {
            "workflows": {"workflows": workflows},
            "441503108": {"workflow_runs": [self_run("2026-12-07T14:04:05Z")]},
            "442927671": {"workflow_runs": [self_run("2026-12-07T19:03:29Z")]},
            "443455756": {"workflow_runs": []},
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return responses["workflows"]
            for workflow_id, payload in responses.items():
                if workflow_id != "workflows" and f"/{workflow_id}/runs" in url:
                    return payload
            self.fail(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            results = collect_health("owner/repo", "token", "https://api.github.com", now=now)

        by_name = {item["workflow"]: item for item in results}
        self.assertEqual(set(by_name), {item["path"].split("/")[-1] for item in workflows})
        # Successful scheduled runs remain healthy even when GitHub dispatches
        # them outside the nominal cron-slot grace window.
        self.assertTrue(by_name["daily-database-backup.yml"]["healthy"])
        self.assertTrue(by_name["monitor-database-backup-freshness.yml"]["healthy"])
        # A genuinely absent scheduled watchdog run is still an alert.
        self.assertFalse(by_name["backup-workflow-health-alert.yml"]["healthy"])
        self.assertIn("no scheduled run", by_name["backup-workflow-health-alert.yml"]["reason"])


def self_run(created_at):
    return {
        "created_at": created_at,
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/example/repo/actions/runs/123",
    }


class BackupWorkflowMainTests(unittest.TestCase):
    def test_successfully_sent_alert_does_not_fail_watchdog_run(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        unhealthy = [{
            "workflow": "daily-database-backup.yml",
            "healthy": False,
            "reason": "missing scheduled slot",
            "url": "",
        }]
        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_API_URL": "https://api.github.com",
        }
        with patch.dict("os.environ", env), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=unhealthy), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
            send_alert.assert_called_once_with(unhealthy)

    def test_failed_alert_delivery_still_fails_watchdog_run(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        unhealthy = [{
            "workflow": "daily-database-backup.yml",
            "healthy": False,
            "reason": "missing scheduled slot",
            "url": "",
        }]
        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_API_URL": "https://api.github.com",
        }
        with patch.dict("os.environ", env), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=unhealthy), \
             patch("scripts.check_backup_workflow_health.send_alert", side_effect=RuntimeError("SMTP unavailable")):
            with self.assertRaisesRegex(RuntimeError, "SMTP unavailable"):
                main()


if __name__ == "__main__":
    unittest.main()


class BackupWorkflowDelayedScheduleRegressionTests(unittest.TestCase):

    def test_collect_health_checks_all_three_workflows_and_tolerates_delayed_runs(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health

        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        def record(created_at):
            return {"created_at": created_at, "status": "completed", "conclusion": "success", "html_url": "https://example.test/run"}
        responses = {
            "workflows": {"workflows": workflows},
            "1": {"workflow_runs": [record("2026-12-08T14:45:00Z")]},
            "2": {"workflow_runs": [record("2026-12-09T10:45:00Z")]},
            "3": {"workflow_runs": [record("2026-12-09T10:50:00Z")]},
        }
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return responses["workflows"]
            for workflow_id in ("1", "2", "3"):
                if f"/{workflow_id}/runs?event=schedule&per_page=100" in url:
                    return responses[workflow_id]
            raise AssertionError(f"unexpected GitHub API URL: {url}")
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            results = collect_health("owner/repo", "token", "https://api.github.com", now=now)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(item["healthy"] for item in results))

    def test_disabled_workflow_is_unhealthy_even_with_a_recent_success(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health

        workflow = {
            "id": 1,
            "path": ".github/workflows/daily-database-backup.yml",
            "state": "disabled_manually",
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [workflow]}
            if "/1/runs?" in url:
                return {"workflow_runs": [self_run("2026-12-09T11:30:00Z")]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            result = collect_health("owner/repo", "token", "https://api.github.com", now=now)[0]

        self.assertFalse(result["healthy"])
        self.assertIn("workflow is not active", result["reason"])

    def test_successful_run_outside_cron_slot_is_healthy_within_age_limit(self):
        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        delayed = {
            "created_at": "2026-12-09T10:45:00Z",
            "status": "completed",
            "conclusion": "success",
            "html_url": "https://github.com/example/repo/actions/runs/456",
        }
        result = evaluate_latest_run([delayed], now=now, max_age_hours=8)
        self.assertTrue(result["healthy"])
        self.assertEqual(result["url"], delayed["html_url"])

    def test_workflow_registry_includes_watchdog_with_eight_hour_freshness_limit(self):
        from scripts.check_backup_workflow_health import WORKFLOWS
        self.assertEqual(WORKFLOWS["backup-workflow-health-alert.yml"], 8)
