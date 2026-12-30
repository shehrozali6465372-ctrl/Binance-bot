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
            1: [{"created_at": "2026-12-17T03:35:00Z", "status": "completed", "conclusion": "success", "event": "schedule", "jobs_url": "https://api.github.com/jobs/daily"}],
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
                {
                    "created_at": f"2026-12-{day:02d}T{hour:02d}:{minute + 2:02d}:00Z",
                    "status": "completed",
                    "conclusion": "success",
                    "event": "schedule",
                }
                for day, hours in ((16, range(12, 24)), (17, range(0, 12)))
                for hour in hours
                for minute in (17, 47)
                if (day, hour, minute) >= (16, 12, 47)
                and (day, hour, minute) <= (17, 11, 47)
            ],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            if url == "https://api.github.com/jobs/daily":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_get", side_effect=fake_get
        ):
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

    def test_recent_verified_hourly_backup_covers_daily_data_slot_but_not_native_daily_schedule(self):
        now = datetime(2026, 12, 21, 8, 50, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        runs = {
            1: [{"created_at": "2026-12-20T09:41:18Z", "status": "completed", "conclusion": "success", "event": "schedule", "jobs_url": "https://api.github.com/jobs/daily"}],
            4: [
                {"created_at": "2026-12-21T08:00:19Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch", "jobs_url": "https://api.github.com/jobs/hourly-older"},
                {"created_at": "2026-12-21T08:30:19Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch", "jobs_url": "https://api.github.com/jobs/hourly"},
            ],
            2: [{"created_at": "2026-12-21T08:30:22Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
            3: [{"created_at": "2026-12-21T08:40:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            if url == "https://api.github.com/jobs/daily":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            if url == "https://api.github.com/jobs/hourly":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            if url == "https://api.github.com/jobs/hourly-older":
                raise AssertionError("older hourly run should not be inspected once the newest run is verified")
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_get", side_effect=fake_get
        ):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertTrue(daily["healthy"], daily)
        self.assertIn("scheduler_warning", daily)
        self.assertIn("2026-12-21 03:30 UTC", daily["scheduler_warning"])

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
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "not_due", "reason": "recent verified encrypted backup"},
        ) as recover:
            self.assertEqual(main(), 0)
        recover.assert_called_once_with("owner/repo", "token", "https://api.github.com", enabled=False)

    def test_render_watchdog_fails_closed_when_backup_job_is_not_verified_and_recovery_is_not_authorized(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "workflow run appears recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "approval_required", "reason": "backup job was skipped"},
        ) as recover:
            self.assertEqual(main(), 1)
        recover.assert_called_once_with("owner/repo", "token", "https://api.github.com", enabled=False)

    def test_render_watchdog_does_not_pass_stale_hourly_backup_after_dispatch(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "dispatched", "reason": "stale hourly backup"},
        ) as recover, patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ):
            self.assertEqual(main(), 75)
        recover.assert_called_once_with("owner/repo", "token", "https://api.github.com", enabled=True)

    def test_dispatched_hourly_recovery_is_not_healthy_until_backup_job_is_verified(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        unhealthy = [{
            "workflow": "hourly-database-backup.yml",
            "healthy": False,
            "reason": "missing scheduled slot",
            "checked_slots": 48,
        }]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=unhealthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "dispatched", "slot": "2026-12-19T14:07:00Z", "reason": "recovery dispatched"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ):
            self.assertEqual(main(), 75)

    def test_render_watchdog_fails_when_owner_enabled_recovery_dispatch_fails(self):
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch

        healthy = [{"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "dispatch_failed", "reason": "forbidden"},
        ):
            self.assertEqual(main(), 1)


class VerifiedScheduledRecoveryMustRemainHealthyTests(unittest.TestCase):
    def test_verified_scheduled_daily_backup_preserves_healthy_result(self):
        from scripts.independent_backup_watchdog import main
        healthy = [{"workflow": "daily-database-backup.yml", "healthy": True, "reason": "scheduled backup success", "checked_slots": 1}]
        with patch.dict("os.environ", {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token", "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "false", "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true"}, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch("scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}), patch("scripts.independent_backup_watchdog.recover_missed_daily_backup", return_value={"state": "scheduled_run_verified", "reason": "the scheduled encrypted backup job completed successfully"}):
            self.assertEqual(main(), 0)

    def test_verified_scheduled_freshness_run_preserves_healthy_result(self):
        from scripts.independent_backup_watchdog import main
        healthy = [
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 1},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "latest_run_healthy": True, "reason": "scheduled monitor success", "checked_slots": 1},
        ]
        with patch.dict("os.environ", {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token", "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "true", "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false"}, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch("scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}), patch("scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "scheduled_run_verified", "reason": "the latest freshness monitor run completed successfully"}):
            self.assertEqual(main(), 0)


class IndependentBackupRecoveryCoverageTests(unittest.TestCase):
    def test_render_watchdog_runs_daily_and_freshness_recovery_when_owner_enabled(self):
        from scripts.independent_backup_watchdog import main

        healthy = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "latest_run_healthy": True, "reason": "recent", "checked_slots": 3},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "recent", "checked_slots": 3},
        ]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due", "reason": "fresh"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup", return_value={"state": "recovered", "slot": "2026-12-17T03:30:00Z", "reason": "done"}
        ) as daily, patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "recovered", "slot": "2026-12-17T18:07:00Z", "reason": "done"}
        ) as freshness:
            self.assertEqual(main(), 0)
        daily.assert_called_once_with("owner/repo", "token", "https://api.github.com", enabled=True)
        freshness.assert_called_once_with("owner/repo", "token", "https://api.github.com")

    def test_hourly_recovery_flag_does_not_authorize_daily_backup_dispatch(self):
        from scripts.independent_backup_watchdog import main

        healthy = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "reason": "recent", "checked_slots": 3},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "recent", "checked_slots": 3},
        ]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup"
        ) as daily, patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ):
            self.assertEqual(main(), 0)
        daily.assert_not_called()

    def test_render_watchdog_fails_closed_when_daily_or_freshness_recovery_fails(self):
        from scripts.independent_backup_watchdog import main

        healthy = [{"workflow": "daily-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 1}]
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup", return_value={"state": "dispatch_failed"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ):
            self.assertEqual(main(), 1)

class IndependentBackupSlotRecoveryCorrelationTests(unittest.TestCase):
    def test_delayed_daily_schedule_run_before_next_daily_slot_is_accepted_by_watchdog(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.independent_backup_watchdog import collect_watchdog_health

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = [
            {"id": 101, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 102, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 103, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 104, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": workflows}
            if "/101/runs" in url:
                return {"workflow_runs": [
                    {"id": 50030884861, "event": "schedule", "created_at": "2026-12-17T10:24:00Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/jobs/daily"}
                ]}
            if url == "https://api.github.com/jobs/daily":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            if "/102/runs" in url:
                return {"workflow_runs": [
                    {"event": "schedule", "created_at": "2026-12-17T11:45:00Z", "status": "completed", "conclusion": "success"}
                ]}
            if "/103/runs" in url:
                return {"workflow_runs": [
                    {"event": "schedule", "created_at": "2026-12-17T11:30:00Z", "status": "completed", "conclusion": "success"}
                ]}
            if "/104/runs" in url:
                return {"workflow_runs": [
                    {"event": "schedule", "created_at": "2026-12-17T09:38:00Z", "status": "completed", "conclusion": "success"}
                ]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        import io
        import os
        from contextlib import redirect_stdout

        output = io.StringIO()
        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_get", side_effect=fake_get
        ), redirect_stdout(output):
            results = collect_watchdog_health("owner/repo", "token", "https://api.github.com", now=now)

        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertTrue(daily["healthy"], daily["reason"])
        self.assertIn("DAILY_BACKUP_JOB_CHECK run_id=50030884861 event=schedule created_at=2026-12-17T10:24:00Z verified=true", output.getvalue())
        self.assertIn("DAILY_BACKUP_SLOT_AUDIT healthy=true", output.getvalue())

    def test_daily_workflow_success_with_skipped_backup_job_does_not_cover_slot(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.independent_backup_watchdog import collect_watchdog_health

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = [
            {"id": 101, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 102, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 103, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 104, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": workflows}
            if "/101/runs" in url:
                return {"workflow_runs": [
                    {"event": "schedule", "created_at": "2026-12-17T10:24:00Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/jobs/daily"}
                ]}
            if url == "https://api.github.com/jobs/daily":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            if "/102/runs" in url or "/103/runs" in url or "/104/runs" in url:
                return {"workflow_runs": []}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_get", side_effect=fake_get
        ):
            results = collect_watchdog_health("owner/repo", "token", "https://api.github.com", now=now)

        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertFalse(daily["healthy"], daily["reason"])

    def test_successful_hourly_workflow_dispatch_counts_for_its_actual_backup_slot(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.independent_backup_watchdog import collect_watchdog_health

        now = datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc)
        workflows = [
            {"id": 101, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 102, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 103, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 104, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": workflows}
            if "/102/runs" in url:
                return {"workflow_runs": [
                    {"event": "workflow_dispatch", "created_at": "2026-12-17T01:45:00Z", "status": "completed", "conclusion": "success"}
                ]}
            if "/101/runs" in url:
                return {"workflow_runs": [{"event": "schedule", "created_at": "2026-12-16T03:35:00Z", "status": "completed", "conclusion": "success"}]}
            if "/103/runs" in url:
                return {"workflow_runs": [{"event": "schedule", "created_at": "2026-12-16T23:10:00Z", "status": "completed", "conclusion": "success"}]}
            if "/104/runs" in url:
                return {"workflow_runs": [{"event": "schedule", "created_at": "2026-12-16T21:15:00Z", "status": "completed", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("owner/repo", "token", "https://api.github.com", now=now)

        hourly = next(item for item in results if item["workflow"] == "hourly-database-backup.yml")
        self.assertTrue(hourly["healthy"], hourly["reason"])


class BackupHealthAlertFallbackDispatchTests(unittest.TestCase):
    def test_disabled_flag_never_calls_github_api(self):
        from scripts.independent_backup_watchdog import dispatch_backup_health_alert_fallback

        with patch("scripts.independent_backup_watchdog._github_get") as get, patch(
            "scripts.independent_backup_watchdog._github_post"
        ) as post:
            result = dispatch_backup_health_alert_fallback(
                "owner/repo", "token", "https://api.github.com",
                enabled=False, unhealthy=True,
                now=datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc),
            )
        self.assertEqual(result["state"], "disabled")
        get.assert_not_called()
        post.assert_not_called()

    def test_healthy_watchdog_does_not_dispatch_alert_fallback(self):
        from scripts.independent_backup_watchdog import dispatch_backup_health_alert_fallback

        with patch("scripts.independent_backup_watchdog._github_get") as get, patch(
            "scripts.independent_backup_watchdog._github_post"
        ) as post:
            result = dispatch_backup_health_alert_fallback(
                "owner/repo", "token", "https://api.github.com",
                enabled=True, unhealthy=False,
                now=datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc),
            )
        self.assertEqual(result["state"], "not_needed")
        get.assert_not_called()
        post.assert_not_called()

    def test_stale_unhealthy_health_alert_workflow_dispatches_alert_only(self):
        from scripts.independent_backup_watchdog import dispatch_backup_health_alert_fallback

        workflows = [{
            "id": 443455756,
            "path": ".github/workflows/backup-workflow-health-alert.yml",
            "state": "active",
        }]
        runs = {"workflow_runs": [{
            "created_at": "2026-12-18T15:03:13Z",
            "status": "completed",
            "conclusion": "success",
            "event": "schedule",
        }]}

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            if "/actions/workflows/443455756/runs" in url:
                return runs
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        now = datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc)
        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.independent_backup_watchdog._github_post"
        ) as post:
            result = dispatch_backup_health_alert_fallback(
                "owner/repo", "token", "https://api.github.com",
                enabled=True, unhealthy=True, now=now, cooldown_minutes=30,
            )

        self.assertEqual(result["state"], "dispatched")
        post.assert_called_once_with(
            "https://api.github.com/repos/owner/repo/actions/workflows/443455756/dispatches",
            "token",
            {"ref": "main", "inputs": {"alert_only": "true"}},
        )

    def test_recent_health_alert_run_suppresses_duplicate_fallback_dispatch(self):
        from scripts.independent_backup_watchdog import dispatch_backup_health_alert_fallback

        workflows = [{
            "id": 443455756,
            "path": ".github/workflows/backup-workflow-health-alert.yml",
            "state": "active",
        }]
        runs = {"workflow_runs": [{
            "created_at": "2026-12-18T16:30:00Z",
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
        }]}

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            if "/actions/workflows/443455756/runs" in url:
                return runs
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.independent_backup_watchdog._github_post"
        ) as post:
            result = dispatch_backup_health_alert_fallback(
                "owner/repo", "token", "https://api.github.com",
                enabled=True, unhealthy=True,
                now=datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc),
                cooldown_minutes=30,
            )
        self.assertEqual(result["state"], "not_due")
        post.assert_not_called()

    def test_in_flight_health_alert_run_suppresses_fallback_dispatch(self):
        from scripts.independent_backup_watchdog import dispatch_backup_health_alert_fallback

        workflows = [{
            "id": 443455756,
            "path": ".github/workflows/backup-workflow-health-alert.yml",
            "state": "active",
        }]
        runs = {"workflow_runs": [{
            "created_at": "2026-12-18T16:40:00Z",
            "status": "in_progress",
            "conclusion": None,
            "event": "schedule",
        }]}

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            if "/actions/workflows/443455756/runs" in url:
                return runs
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get), patch(
            "scripts.independent_backup_watchdog._github_post"
        ) as post:
            result = dispatch_backup_health_alert_fallback(
                "owner/repo", "token", "https://api.github.com",
                enabled=True, unhealthy=True,
                now=datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc),
            )
        self.assertEqual(result["state"], "in_flight")
        post.assert_not_called()

    def test_alert_workflow_dispatch_has_alert_only_input_and_disables_recovery(self):
        from pathlib import Path

        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text(encoding="utf-8")
        self.assertIn("alert_only:", workflow)
        self.assertIn("inputs.alert_only", workflow)
        self.assertIn("BACKUP_AUTO_RECOVERY_ENABLED", workflow)
        self.assertIn("DAILY_BACKUP_AUTO_RECOVERY_ENABLED", workflow)


class IndependentBackupWatchdogHistoricalSlotWarningTests(unittest.TestCase):
    def test_recent_health_alert_run_is_healthy_while_historical_slot_gaps_remain_auditable(self):
        now = datetime(2026, 12, 18, 23, 15, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        runs = {
            1: [],
            4: [{"created_at": "2026-12-18T23:07:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
            2: [{"created_at": "2026-12-18T23:07:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
            3: [{"created_at": "2026-12-18T23:08:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("org/repo", "token", "https://api.github.com", now=now)

        health_alert = next(item for item in results if item["workflow"] == "backup-workflow-health-alert.yml")
        self.assertTrue(health_alert["healthy"])
        self.assertIn("missing/failed scheduled slot(s)", health_alert["schedule_warning"])

    def test_verified_hourly_recovery_clears_current_alert_but_preserves_slot_warning(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        results = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "recent", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "missing/failed scheduled slot(s): old slot", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "reason": "recent", "checked_slots": 4},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "recent", "checked_slots": 48},
        ]
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "org/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=results), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "recovered", "slot": "2026-12-18T22:37:00Z", "reason": "verified encrypted backup covers latest due slot"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "not_due", "reason": "freshness monitor current"},
        ), contextlib.redirect_stdout(output):
            exit_code = main()

        self.assertEqual(exit_code, 0)
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=SCHEDULE_WARNING workflow=hourly-database-backup.yml", output.getvalue())
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=hourly-database-backup.yml", output.getvalue())


class IndependentBackupRecoveryStaleFreshnessTests(unittest.TestCase):
    def test_old_recovered_freshness_slot_does_not_mask_stale_latest_monitor_run(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        health = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "daily backup verified", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "encrypted backup verified", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": False, "reason": "latest scheduled run is older than 1 hours", "checked_slots": 4, "latest_run_healthy": False},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "recent scheduled run succeeded", "checked_slots": 48},
        ]
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "not_due", "reason": "recent encrypted backup verified"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "recovered", "slot": "2026-12-18T12:07:00Z", "reason": "older slot recovered"},
        ), contextlib.redirect_stdout(output):
            result = main()

        self.assertEqual(result, 1)
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=ALERT workflow=monitor-database-backup-freshness.yml", output.getvalue())
        self.assertIn("latest scheduled run is older than 1 hours", output.getvalue())


class IndependentBackupVerifiedLatestSlotNotDueTests(unittest.TestCase):
    def test_verified_latest_hourly_slot_turns_older_slot_gaps_into_warnings(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        health = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "recent daily backup", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "missing/failed scheduled slot(s): 2026-12-18 00:37 UTC", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "reason": "latest freshness run is recent", "checked_slots": 3, "latest_run_healthy": True},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "latest alert run is recent", "checked_slots": 48},
        ]
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "not_due", "slot": "2026-12-18T23:37:00Z", "next_slot": "2026-12-19T00:07:00Z", "reason": "successful encrypted backup job covers the latest due hourly slot", "latest_slot_covered": True},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "not_due", "reason": "latest freshness run is recent"},
        ), contextlib.redirect_stdout(output):
            result = main()

        self.assertEqual(result, 0)
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=SCHEDULE_WARNING workflow=hourly-database-backup.yml", output.getvalue())
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=hourly-database-backup.yml", output.getvalue())


class SchedulerEventIntegrityRegressionTests(unittest.TestCase):
    def test_manual_dispatch_covers_backup_slot_but_not_native_scheduler_slot(self):
        from scripts.independent_backup_watchdog import collect_watchdog_health

        now = datetime(2026, 12, 17, 12, 35, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        runs = {
            1: [],
            4: [
                *[
                    {"created_at": f"2026-12-17T{hour:02d}:{minute + 1:02d}:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}
                    for hour in range(1, 13)
                    for minute in (7, 37)
                    if (hour, minute) >= (1, 37) and (hour, minute) < (12, 7)
                ],
                {"created_at": "2026-12-17T12:30:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"},
            ],
            2: [{"created_at": "2026-12-17T12:45:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
            3: [{"created_at": "2026-12-17T12:47:00Z", "status": "completed", "conclusion": "success", "event": "workflow_dispatch"}],
        }

        def fake_get(url, token):
            if url.endswith("/actions/workflows?per_page=100"):
                return {"workflows": workflows}
            workflow_id = int(url.split("/workflows/")[1].split("/")[0])
            return {"workflow_runs": runs[workflow_id]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=fake_get):
            results = collect_watchdog_health("owner/repo", "token", "https://api.github.com", now=now)

        hourly = next(item for item in results if item["workflow"] == "hourly-database-backup.yml")
        self.assertTrue(hourly["healthy"], hourly)
        self.assertTrue(hourly["latest_run_healthy"], hourly)
        self.assertIn("native scheduled slot", hourly["scheduler_warning"])

class WatchdogHttpDiagnosticTests(unittest.TestCase):
    def test_logs_http_status_without_leaking_url_or_token(self):
        import io
        import os
        from contextlib import redirect_stdout
        from urllib.error import HTTPError
        from unittest.mock import patch
        from scripts.independent_backup_watchdog import main
        output = io.StringIO()
        error = HTTPError("https://api.github.com/repos/owner/repo/actions/workflows?token=secret", 403, "Forbidden", {}, None)
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "secret"}, clear=True), \
             patch("scripts.independent_backup_watchdog.collect_watchdog_health", side_effect=error), \
             redirect_stdout(output):
            self.assertEqual(main(), 2)
        self.assertIn("error_type=HTTPError", output.getvalue())
        self.assertIn("http_status=403", output.getvalue())
        self.assertNotIn("secret", output.getvalue())
        self.assertNotIn("api.github.com", output.getvalue())


class PendingRecoveryMustNotPassTests(unittest.TestCase):
    def test_pending_hourly_recovery_is_not_healthy_until_backup_job_is_verified(self):
        import os
        from scripts.independent_backup_watchdog import main
        from unittest.mock import patch
        unhealthy = [{"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "missing scheduled slot", "checked_slots": 48}]
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=unhealthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "pending", "slot": "2026-12-19T14:07:00Z", "reason": "recovery is still running"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ):
            self.assertEqual(main(), 75)


    def test_pending_recovery_keeps_health_alert_fallback_enabled(self):
        import os
        from scripts.independent_backup_watchdog import main
        health = [{"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "hourly slot missing", "checked_slots": 48}]
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false", "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "pending", "slot": "2026-12-19T14:07:00Z", "reason": "still running"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.dispatch_backup_health_alert_fallback",
            return_value={"state": "dispatched", "reason": "alert queued"},
        ) as alert:
            self.assertEqual(main(), 75)
        alert.assert_called_once_with(
            "owner/repo", "token", "https://api.github.com", enabled=True, unhealthy=True,
        )

class PendingDailyAndFreshnessRecoveryMustNotPassTests(unittest.TestCase):
    def test_pending_daily_recovery_does_not_leave_recent_success_as_healthy(self):
        import os
        from scripts.independent_backup_watchdog import main
        healthy = [{"workflow": "daily-database-backup.yml", "healthy": True, "reason": "latest workflow success", "checked_slots": 1}]
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_daily_backup",
            return_value={"state": "pending", "slot": "2026-12-20T03:30:00Z", "reason": "daily recovery still running"},
        ):
            self.assertEqual(main(), 75)

    def test_pending_freshness_recovery_does_not_leave_recent_success_as_healthy(self):
        import os
        from scripts.independent_backup_watchdog import main
        healthy = [
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "latest workflow success", "checked_slots": 1},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "latest_run_healthy": True, "reason": "latest workflow success", "checked_slots": 1},
        ]
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com", "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch("scripts.independent_backup_watchdog.collect_watchdog_health", return_value=healthy), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value={"state": "not_due"}
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "pending", "slot": "2026-12-20T06:07:00Z", "reason": "freshness recovery still running"},
        ):
            self.assertEqual(main(), 75)


class GitHubAuthenticationInputTests(unittest.TestCase):
    def test_bearer_prefixed_secret_is_normalized_before_authorization_header(self):
        from scripts.check_backup_workflow_health import _normalize_github_token

        self.assertEqual(_normalize_github_token("Bearer ghp_example-token"), "ghp_example-token")
        self.assertEqual(_normalize_github_token("bearer github_pat_example"), "github_pat_example")

    def test_raw_github_token_is_preserved(self):
        from scripts.check_backup_workflow_health import _normalize_github_token

        self.assertEqual(_normalize_github_token("ghp_example-token"), "ghp_example-token")

    def test_github_http_error_diagnostic_extracts_only_message_and_request_id(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from scripts.independent_backup_watchdog import _safe_http_error_diagnostics

        error = HTTPError(
            "https://api.github.com/private/path",
            401,
            "Unauthorized",
            {"X-GitHub-Request-Id": "ABC123:DEF456:789"},
            BytesIO(b'{"message":"Bad credentials","documentation_url":"https://docs.github.com/"}'),
        )
        self.assertEqual(
            _safe_http_error_diagnostics(error),
            {"message": "Bad credentials", "request_id": "ABC123:DEF456:789"},
        )

    def test_get_and_post_do_not_double_prefix_bearer_tokens(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import _github_get, _github_post

        class Response:
            status = 204
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b"{}"

        with patch("scripts.check_backup_workflow_health.urllib.request.urlopen", return_value=Response()) as request:
            _github_get("https://api.github.com/repos/owner/repo", "Bearer ghp_example-token")
            self.assertEqual(request.call_args.args[0].get_header("Authorization"), "Bearer ghp_example-token")
            _github_post("https://api.github.com/repos/owner/repo/actions/workflows/1/dispatches", "Bearer ghp_example-token", {"ref": "main"})
            self.assertEqual(request.call_args.args[0].get_header("Authorization"), "Bearer ghp_example-token")

class DirectExecutionImportFallbackTests(unittest.TestCase):
    def test_direct_execution_import_fallback_exposes_alert_post_helper(self):
        import builtins
        import importlib.util
        import sys
        import types
        from pathlib import Path
        from unittest.mock import Mock

        repo_root = Path(__file__).resolve().parents[1]
        scripts_dir = repo_root / "scripts"
        fallback = types.ModuleType("check_backup_workflow_health")
        fallback.SCHEDULES = {}
        fallback.WORKFLOWS = {}
        fallback._github_get = Mock(side_effect=[
            {"workflows": [{
                "id": 123,
                "path": ".github/workflows/backup-workflow-health-alert.yml",
                "state": "active",
            }]},
            {"workflow_runs": []},
        ])
        fallback._github_post = Mock()
        for name in (
            "evaluate_expected_slots",
            "evaluate_latest_run",
            "_hourly_backup_job_succeeded",
            "_timestamp",
            "recover_missed_hourly_backup",
            "recover_missed_daily_backup",
            "recover_missed_freshness_slot",
        ):
            setattr(fallback, name, lambda *args, **kwargs: None)

        real_import = builtins.__import__

        def force_direct_execution_fallback(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "scripts.check_backup_workflow_health":
                raise ModuleNotFoundError("No module named 'scripts.check_backup_workflow_health'")
            return real_import(name, globals, locals, fromlist, level)

        with patch.dict(sys.modules, {"check_backup_workflow_health": fallback}), patch(
            "builtins.__import__", side_effect=force_direct_execution_fallback
        ):
            spec = importlib.util.spec_from_file_location(
                "independent_backup_watchdog_direct_execution_test",
                scripts_dir / "independent_backup_watchdog.py",
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            result = module.dispatch_backup_health_alert_fallback(
                "owner/repo",
                "token",
                "https://api.github.com",
                enabled=True,
                unhealthy=True,
                now=datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
            )

        self.assertEqual(result["state"], "dispatched")
        fallback._github_post.assert_called_once_with(
            "https://api.github.com/repos/owner/repo/actions/workflows/123/dispatches",
            "token",
            {"ref": "main", "inputs": {"alert_only": "true"}},
        )


class DispatchedHourlyRecoveryCompletionTests(unittest.TestCase):
    def test_dispatched_hourly_recovery_waits_until_the_backup_job_is_verified(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery

        dispatched = {
            "state": "dispatched",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48+00:00",
            "slot": "2026-12-23T12:07:00+00:00",
        }
        runs = [
            {
                "event": "workflow_dispatch",
                "created_at": "2026-12-23T12:30:48Z",
                "status": "in_progress",
                "html_url": "https://github.com/example/repo/actions/runs/1",
            },
            {
                "event": "workflow_dispatch",
                "created_at": "2026-12-23T12:30:48Z",
                "status": "completed",
                "conclusion": "success",
                "jobs_url": "https://api.github.com/repos/example/repo/actions/runs/1/jobs",
                "html_url": "https://github.com/example/repo/actions/runs/1",
            },
        ]

        with patch(
            "scripts.independent_backup_watchdog._github_get",
            side_effect=[{"workflow_runs": [runs[0]]}, {"workflow_runs": [runs[1]]}],
        ), patch(
            "scripts.independent_backup_watchdog._hourly_backup_job_succeeded",
            return_value=True,
        ), patch("scripts.independent_backup_watchdog.time.sleep") as sleep:
            result = wait_for_hourly_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatched,
            )

        self.assertEqual(result["state"], "recovered")
        self.assertEqual(result["url"], runs[1]["html_url"])
        sleep.assert_called_once()

    def test_hourly_recovery_waits_long_enough_for_a_slow_successful_backup(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery

        dispatched = {
            "state": "dispatched",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48+00:00",
        }
        clock = [0.0]
        calls = [0]

        def monotonic():
            return clock[0]

        def sleep(seconds):
            clock[0] += seconds

        def get_run(url, token):
            calls[0] += 1
            status = "completed" if calls[0] >= 22 else "in_progress"
            run = {
                "event": "workflow_dispatch",
                "created_at": "2026-12-23T12:30:48Z",
                "status": status,
                "html_url": "https://github.com/example/repo/actions/runs/1",
            }
            if status == "completed":
                run["conclusion"] = "success"
                run["jobs_url"] = "https://api.github.com/repos/example/repo/actions/runs/1/jobs"
            return {"workflow_runs": [run]}

        with patch("scripts.independent_backup_watchdog._github_get", side_effect=get_run), patch(
            "scripts.independent_backup_watchdog._hourly_backup_job_succeeded", return_value=True,
        ), patch("scripts.independent_backup_watchdog.time.monotonic", side_effect=monotonic), patch(
            "scripts.independent_backup_watchdog.time.sleep", side_effect=sleep,
        ):
            result = wait_for_hourly_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatched,
            )

        self.assertEqual(result["state"], "recovered")
        self.assertGreaterEqual(clock[0], 100)

    def test_dispatched_hourly_recovery_fails_closed_when_completion_times_out(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery

        dispatched = {
            "state": "dispatched",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48+00:00",
        }
        clock = [0.0]

        def monotonic():
            return clock[0]

        def sleep(seconds):
            clock[0] += seconds

        with patch(
            "scripts.independent_backup_watchdog._github_get",
            return_value={"workflow_runs": [{
                "event": "workflow_dispatch",
                "created_at": "2026-12-23T12:30:48Z",
                "status": "in_progress",
                "html_url": "https://github.com/example/repo/actions/runs/1",
            }]},
        ), patch("scripts.independent_backup_watchdog.time.monotonic", side_effect=monotonic), patch(
            "scripts.independent_backup_watchdog.time.sleep", side_effect=sleep,
        ):
            result = wait_for_hourly_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatched,
                timeout_seconds=10, poll_interval_seconds=5,
            )

        self.assertEqual(result["state"], "pending")
        self.assertIn("after 10 seconds", result["reason"])

    def test_main_waits_for_dispatched_recovery_before_reporting_watchdog_result(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        health = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "daily backup verified", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "hourly slot missing", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": True, "reason": "freshness current", "checked_slots": 3, "latest_run_healthy": True},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "alert workflow current", "checked_slots": 47},
        ]
        dispatch = {
            "state": "dispatched",
            "slot": "2026-12-23T12:07:00+00:00",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48+00:00",
        }
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health,
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value=dispatch,
        ), patch(
            "scripts.independent_backup_watchdog.wait_for_hourly_backup_recovery",
            return_value={**dispatch, "state": "recovered", "reason": "encrypted backup job verified"},
        ) as wait_for_recovery, patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "not_due", "reason": "freshness current"},
        ), contextlib.redirect_stdout(output):
            exit_code = main()

        self.assertEqual(exit_code, 0)
        wait_for_recovery.assert_called_once_with(
            "example/repo", "token", "https://api.github.com", dispatch,
        )
        self.assertIn("BACKUP_HOURLY_RECOVERY=RECOVERED", output.getvalue())
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=hourly-database-backup.yml", output.getvalue())


class ExistingPendingHourlyRecoveryCompletionTests(unittest.TestCase):
    def test_main_waits_for_an_existing_dispatched_run_when_it_is_still_in_flight(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        health = [
            {"workflow": "hourly-database-backup.yml", "healthy": False, "reason": "hourly slot missing", "checked_slots": 48},
        ]
        pending = {
            "state": "pending",
            "slot": "2026-12-23T12:07:00+00:00",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48Z",
        }
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health,
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup", return_value=pending,
        ), patch(
            "scripts.independent_backup_watchdog.wait_for_hourly_backup_recovery",
            return_value={**pending, "state": "recovered", "reason": "encrypted backup job verified"},
        ) as wait_for_recovery, patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={"state": "not_due", "reason": "freshness current"},
        ), contextlib.redirect_stdout(output):
            exit_code = main()

        self.assertEqual(exit_code, 0)
        wait_for_recovery.assert_called_once_with(
            "example/repo", "token", "https://api.github.com", pending,
        )
        self.assertIn("BACKUP_HOURLY_RECOVERY=RECOVERED", output.getvalue())




class HourlyRecoveryVerificationFailureTests(unittest.TestCase):
    def test_successful_workflow_with_unverified_backup_job_fails_closed(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery

        dispatch = {
            "state": "dispatched",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48Z",
        }
        run = {
            "event": "workflow_dispatch",
            "created_at": "2026-12-23T12:30:48Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/repos/example/repo/actions/runs/1/jobs",
            "html_url": "https://github.com/example/repo/actions/runs/1",
        }
        with patch(
            "scripts.independent_backup_watchdog._github_get",
            return_value={"workflow_runs": [run]},
        ), patch(
            "scripts.independent_backup_watchdog._hourly_backup_job_succeeded",
            return_value=False,
        ):
            result = wait_for_hourly_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatch,
            )

        self.assertEqual(result["state"], "failed")
        self.assertIn("did not complete the encrypted backup job successfully", result["reason"])

    def test_github_api_error_fails_closed_without_exposing_exception_text(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery

        dispatch = {
            "state": "dispatched",
            "workflow_id": 42,
            "dispatched_at": "2026-12-23T12:30:48Z",
        }
        with patch(
            "scripts.independent_backup_watchdog._github_get",
            side_effect=RuntimeError("sensitive-token-and-url-must-not-be-logged"),
        ):
            result = wait_for_hourly_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatch,
            )

        self.assertEqual(result["state"], "failed")
        self.assertIn("RuntimeError", result["reason"])
        self.assertNotIn("sensitive-token-and-url-must-not-be-logged", result["reason"])




class FreshnessRecoveryCompletionTests(unittest.TestCase):
    def test_dispatched_readonly_freshness_check_waits_for_verified_job(self):
        from scripts.independent_backup_watchdog import wait_for_freshness_backup_recovery

        dispatch = {
            "state": "dispatched",
            "workflow_id": 442927671,
            "dispatched_at": "2026-12-23T12:40:43Z",
            "slot": "2026-12-23T06:07:00Z",
        }
        runs = [
            {"event": "workflow_dispatch", "display_title": "Backup freshness recovery [2026-12-23T06:07:00Z]", "created_at": "2026-12-23T12:40:43Z", "status": "in_progress", "html_url": "https://github.com/example/repo/actions/runs/1"},
            {"event": "workflow_dispatch", "display_title": "Backup freshness recovery [2026-12-23T06:07:00Z]", "created_at": "2026-12-23T12:40:43Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/repos/example/repo/actions/runs/1/jobs", "html_url": "https://github.com/example/repo/actions/runs/1"},
        ]
        with patch(
            "scripts.independent_backup_watchdog._github_get",
            side_effect=[{"workflow_runs": [runs[0]]}, {"workflow_runs": [runs[1]]}],
        ), patch(
            "scripts.independent_backup_watchdog._freshness_readonly_job_succeeded",
            return_value=True,
        ), patch("scripts.independent_backup_watchdog.time.sleep") as sleep:
            result = wait_for_freshness_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatch,
            )

        self.assertEqual(result["state"], "recovered")
        self.assertTrue(result["verified_current_run"])
        self.assertEqual(result["url"], runs[1]["html_url"])
        sleep.assert_called_once()

    def test_freshness_recovery_times_out_without_a_verified_run(self):
        from scripts.independent_backup_watchdog import wait_for_freshness_backup_recovery

        dispatch = {
            "state": "dispatched",
            "workflow_id": 442927671,
            "dispatched_at": "2026-12-23T12:40:43Z",
            "slot": "2026-12-23T06:07:00Z",
        }
        clock = [0.0]
        def monotonic():
            return clock[0]
        def sleep(seconds):
            clock[0] += seconds
        with patch(
            "scripts.independent_backup_watchdog._github_get",
            return_value={"workflow_runs": [{
                "event": "workflow_dispatch",
                "display_title": "Backup freshness recovery [2026-12-23T06:07:00Z]",
                "created_at": "2026-12-23T12:40:43Z",
                "status": "in_progress",
            }]},
        ), patch("scripts.independent_backup_watchdog.time.monotonic", side_effect=monotonic), patch(
            "scripts.independent_backup_watchdog.time.sleep", side_effect=sleep,
        ):
            result = wait_for_freshness_backup_recovery(
                "example/repo", "token", "https://api.github.com", dispatch,
                timeout_seconds=10, poll_interval_seconds=5,
            )
        self.assertEqual(result["state"], "pending")
        self.assertIn("after 10 seconds", result["reason"])

    def test_freshness_readonly_job_requires_named_job_and_verification_step(self):
        from scripts.independent_backup_watchdog import _freshness_readonly_job_succeeded

        run = {"jobs_url": "https://api.github.com/repos/example/repo/actions/runs/1/jobs"}
        jobs = {"jobs": [{
            "name": "Read-only authenticated B2 RPO verification",
            "conclusion": "success",
            "steps": [{
                "name": "Verify authenticated encrypted backups without recovery side effects",
                "conclusion": "success",
            }],
        }]}
        with patch("scripts.independent_backup_watchdog._github_get", return_value=jobs):
            self.assertTrue(_freshness_readonly_job_succeeded(run, "token"))

    def test_freshness_readonly_job_fails_closed_when_verification_step_is_missing(self):
        from scripts.independent_backup_watchdog import _freshness_readonly_job_succeeded

        run = {"jobs_url": "https://api.github.com/repos/example/repo/actions/runs/1/jobs"}
        jobs = {"jobs": [{
            "name": "Read-only authenticated B2 RPO verification",
            "conclusion": "success",
            "steps": [{"name": "Install rclone", "conclusion": "success"}],
        }]}
        with patch("scripts.independent_backup_watchdog._github_get", return_value=jobs):
            self.assertFalse(_freshness_readonly_job_succeeded(run, "token"))

    def test_main_waits_for_dispatched_freshness_and_accepts_verified_current_run(self):
        import contextlib
        import io
        from scripts.independent_backup_watchdog import main

        health = [
            {"workflow": "daily-database-backup.yml", "healthy": True, "reason": "daily verified", "checked_slots": 1},
            {"workflow": "hourly-database-backup.yml", "healthy": True, "reason": "hourly verified", "checked_slots": 48},
            {"workflow": "monitor-database-backup-freshness.yml", "healthy": False, "reason": "latest freshness run is stale", "checked_slots": 3, "latest_run_healthy": False},
            {"workflow": "backup-workflow-health-alert.yml", "healthy": True, "reason": "alert workflow current", "checked_slots": 47},
        ]
        dispatch = {
            "state": "dispatched",
            "slot": "2026-12-23T06:07:00Z",
            "workflow_id": 442927671,
            "dispatched_at": "2026-12-23T12:40:43Z",
        }
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health", return_value=health,
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "not_due", "reason": "hourly current"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot", return_value=dispatch,
        ), patch(
            "scripts.independent_backup_watchdog.wait_for_freshness_backup_recovery",
            return_value={**dispatch, "state": "recovered", "verified_current_run": True, "reason": "read-only B2 RPO job verified"},
        ) as wait_for_recovery, contextlib.redirect_stdout(output):
            exit_code = main()

        self.assertEqual(exit_code, 0)
        wait_for_recovery.assert_called_once_with(
            "example/repo", "token", "https://api.github.com", dispatch,
        )
        self.assertIn("BACKUP_FRESHNESS_RECOVERY=RECOVERED", output.getvalue())
        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=monitor-database-backup-freshness.yml", output.getvalue())




class MissingDispatchedRunMustFailTests(unittest.TestCase):
    def test_hourly_dispatch_without_visible_run_fails_closed(self):
        from scripts.independent_backup_watchdog import wait_for_hourly_backup_recovery
        clock = [0.0]
        def monotonic(): return clock[0]
        def sleep(seconds): clock[0] += seconds
        dispatch = {"state": "dispatched", "workflow_id": 42, "dispatched_at": "2026-12-23T12:30:48Z"}
        with patch("scripts.independent_backup_watchdog._github_get", return_value={"workflow_runs": []}), patch(
            "scripts.independent_backup_watchdog.time.monotonic", side_effect=monotonic,
        ), patch("scripts.independent_backup_watchdog.time.sleep", side_effect=sleep):
            result = wait_for_hourly_backup_recovery("example/repo", "token", "https://api.github.com", dispatch, timeout_seconds=10, poll_interval_seconds=5)
        self.assertEqual(result["state"], "failed")
        self.assertIn("did not produce a verifiable workflow run", result["reason"])

    def test_freshness_dispatch_without_matching_run_fails_closed(self):
        from scripts.independent_backup_watchdog import wait_for_freshness_backup_recovery
        clock = [0.0]
        def monotonic(): return clock[0]
        def sleep(seconds): clock[0] += seconds
        dispatch = {"state": "dispatched", "workflow_id": 42, "dispatched_at": "2026-12-23T12:40:43Z", "slot": "2026-12-23T06:07:00Z"}
        with patch("scripts.independent_backup_watchdog._github_get", return_value={"workflow_runs": []}), patch(
            "scripts.independent_backup_watchdog.time.monotonic", side_effect=monotonic,
        ), patch("scripts.independent_backup_watchdog.time.sleep", side_effect=sleep):
            result = wait_for_freshness_backup_recovery("example/repo", "token", "https://api.github.com", dispatch, timeout_seconds=10, poll_interval_seconds=5)
        self.assertEqual(result["state"], "failed")
        self.assertIn("did not produce a verifiable workflow run", result["reason"])


if __name__ == "__main__":
    unittest.main()



class FreshnessRecoveryFailureAccountingRegressionTests(unittest.TestCase):
    def test_freshness_failure_is_counted_once_when_workflow_result_already_exists(self):
        import contextlib
        import io
        from unittest.mock import patch
        from scripts.independent_backup_watchdog import main

        health = [{
            "workflow": "monitor-database-backup-freshness.yml",
            "healthy": False,
            "reason": "read-only freshness verification failed",
            "checked_slots": 4,
        }]
        output = io.StringIO()
        with patch.dict("os.environ", {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
            "DAILY_BACKUP_AUTO_RECOVERY_ENABLED": "false",
            "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED": "false",
        }, clear=True), patch(
            "scripts.independent_backup_watchdog.collect_watchdog_health",
            return_value=health,
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_hourly_backup",
            return_value={"state": "not_due", "reason": "hourly backup currently covered"},
        ), patch(
            "scripts.independent_backup_watchdog.recover_missed_freshness_slot",
            return_value={
                "state": "failed",
                "slot": "2026-12-30T06:07:00Z",
                "reason": "read-only freshness verification failed",
            },
        ), patch(
            "scripts.independent_backup_watchdog.dispatch_backup_health_alert_fallback",
            return_value={"state": "disabled", "reason": "alert fallback disabled"},
        ), contextlib.redirect_stdout(output):
            self.assertEqual(main(), 1)

        self.assertIn("INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows=1", output.getvalue())
        self.assertNotIn("unhealthy_workflows=2", output.getvalue())
