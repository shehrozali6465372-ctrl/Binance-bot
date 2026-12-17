import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scripts.independent_backup_watchdog import collect_watchdog_health


class IndependentBackupWatchdogTests(unittest.TestCase):
    def test_all_required_workflows_must_be_active_and_cover_due_slots(self):
        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        runs = {
            1: [{"created_at": "2026-12-17T03:35:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
            2: [
                {"created_at": "2026-12-16T18:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-16T23:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-17T06:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-17T12:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
            ],
            4: [{"created_at": "2026-12-17T12:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
            3: [
                {"created_at": "2026-12-16T15:15:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-16T21:15:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-17T03:15:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-17T09:15:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
            ],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        self.assertEqual(len(results), 4)
        self.assertTrue(all(item["healthy"] for item in results), results)

    def test_missing_due_backup_slot_is_unhealthy(self):
        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": [] if workflow_id == 1 else [
                {"created_at": "2026-12-16T23:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"},
                {"created_at": "2026-12-17T06:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}
            ]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertFalse(daily["healthy"])
        self.assertIn("2026-12-17 03:30 UTC", daily["reason"])

    def test_hourly_backup_workflow_staleness_is_detected_outside_github_actions(self):
        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            if workflow_id == 4:
                return {"workflow_runs": [{"created_at": "2026-12-17T11:00:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}]}
            return {"workflow_runs": [{"created_at": "2026-12-17T12:10:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        hourly = next(item for item in results if item["workflow"] == "hourly-database-backup.yml")
        self.assertFalse(hourly["healthy"])
        self.assertIn("older than", hourly["reason"])

    def test_recent_manual_backup_counts_for_freshness_but_not_as_a_scheduled_slot(self):
        now = datetime(2026, 12, 17, 1, 32, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        runs = {
            1: [{"created_at": "2026-12-17T01:17:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
            4: [{"created_at": "2026-12-17T01:29:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
            2: [{"created_at": "2026-12-17T01:31:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
            3: [{"created_at": "2026-12-16T21:15:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        self.assertEqual(len(results), 4)
        self.assertTrue(all(item["healthy"] for item in results), results)

    def test_inactive_required_workflow_is_unhealthy(self):
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "disabled"},
        ]
        with patch("scripts.independent_backup_watchdog._github_get", return_value={"workflows": workflows}):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com")
        self.assertEqual(len(results), 4)
        self.assertTrue(all(not item["healthy"] for item in results))


if __name__ == "__main__":
    unittest.main()
