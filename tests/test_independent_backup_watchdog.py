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
            4: [
                {"created_at": f"2026-12-17T{hour:02d}:{minute + 2:02d}:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}
                for hour in range(1, 13)
                for minute in (7, 37)
                if (hour, minute) >= (1, 37) and (hour, minute) <= (12, 7)
            ],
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


class IndependentHourlyBackupSlotCoverageTests(unittest.TestCase):
    def test_missing_half_hour_backup_slot_is_detected_even_when_latest_run_is_fresh(self):
        from scripts.check_backup_workflow_health import evaluate_expected_slots, SCHEDULES

        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        schedule = SCHEDULES["hourly-database-backup.yml"]
        runs = [{
            "created_at": "2026-12-17T12:10:00Z",
            "status": "completed",
            "conclusion": "success",
        }]
        result = evaluate_expected_slots(
            runs,
            now=now,
            slots=schedule["slots"],
            grace_hours=schedule["grace_hours"],
            enforcement_start_utc=schedule["enforcement_start_utc"],
        )

        self.assertFalse(result["healthy"])
        self.assertIn("2026-12-17 11:37 UTC", result["reason"])
        self.assertGreater(result["checked_slots"], 1)


class IndependentBackupRecoveryDispatchTests(unittest.TestCase):
    def test_render_watchdog_does_not_dispatch_without_owner_flag(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup"
        ) as recover:
            self.assertEqual(main(), 0)
        recover.assert_not_called()

    def test_render_watchdog_dispatches_stale_hourly_backup_when_owner_enabled(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "dispatched", "reason": "stale hourly backup"},
        ) as recover:
            self.assertEqual(main(), 0)
        recover.assert_called_once_with("owner/repo", "token", "https://api.github.com", enabled=True)

    def test_render_watchdog_fails_when_owner_enabled_recovery_dispatch_fails(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "dispatch_failed", "reason": "forbidden"},
        ):
            self.assertEqual(main(), 1)
