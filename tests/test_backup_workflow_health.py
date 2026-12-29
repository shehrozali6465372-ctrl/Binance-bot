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

    def test_expected_slot_detector_accepts_scheduled_run_just_before_cron_minute(self):
        run = self.run_record(created=datetime(2026, 12, 28, 21, 6, 54, tzinfo=timezone.utc))
        result = evaluate_expected_slots(
            [run],
            now=datetime(2026, 12, 28, 21, 40, tzinfo=timezone.utc),
            slots=((21, 7), (21, 37)),
            grace_hours=1 / 3,
            enforcement_start_utc=datetime(2026, 12, 28, 21, 7, tzinfo=timezone.utc),
            early_tolerance_minutes=5,
        )
        self.assertTrue(result["healthy"], result["reason"])

    def test_expected_slot_detector_does_not_accept_run_beyond_early_tolerance(self):
        run = self.run_record(created=datetime(2026, 12, 28, 21, 1, 59, tzinfo=timezone.utc))
        result = evaluate_expected_slots(
            [run],
            now=datetime(2026, 12, 28, 21, 40, tzinfo=timezone.utc),
            slots=((21, 7), (21, 37)),
            grace_hours=1 / 3,
            enforcement_start_utc=datetime(2026, 12, 28, 21, 7, tzinfo=timezone.utc),
            early_tolerance_minutes=5,
        )
        self.assertFalse(result["healthy"])
        self.assertIn("2026-12-28 21:07 UTC", result["reason"])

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

    def test_late_successful_run_before_next_daily_slot_satisfies_delayed_backup_slot(self):
        result = evaluate_expected_slots(
            [self.run_record(created=datetime(2026, 12, 17, 10, 24, tzinfo=timezone.utc))],
            now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            slots=((3, 30),),
            grace_hours=2,
            enforcement_start_utc=datetime(2026, 12, 17, 3, 30, tzinfo=timezone.utc),
            allow_late_success_until_next_slot=True,
        )
        self.assertTrue(result["healthy"], result["reason"])

    def test_late_success_after_next_slot_does_not_cover_previous_slot(self):
        result = evaluate_expected_slots(
            [self.run_record(created=datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc))],
            now=datetime(2026, 12, 17, 12, 45, tzinfo=timezone.utc),
            slots=((6, 7), (12, 7)),
            grace_hours=2,
            enforcement_start_utc=datetime(2026, 12, 17, 6, 7, tzinfo=timezone.utc),
            allow_late_success_until_next_slot=True,
        )
        self.assertFalse(result["healthy"])
        self.assertIn("06:07", result["reason"])

    def test_late_failed_run_does_not_cover_delayed_slot(self):
        result = evaluate_expected_slots(
            [self.run_record(
                created=datetime(2026, 12, 17, 10, 24, tzinfo=timezone.utc),
                conclusion="failure",
            )],
            now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            slots=((3, 30),),
            grace_hours=2,
            enforcement_start_utc=datetime(2026, 12, 17, 3, 30, tzinfo=timezone.utc),
            allow_late_success_until_next_slot=True,
        )
        self.assertFalse(result["healthy"])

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
    def test_watchdog_requires_explicit_variable_to_dispatch_production_backup_recovery(self):
        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text()
        self.assertIn("BACKUP_AUTO_RECOVERY_ENABLED: ${{ inputs.alert_only && 'false' || vars.BACKUP_AUTO_RECOVERY_ENABLED }}", workflow)

    def test_daily_backup_workflow_supports_tagged_recovery_only_on_default_branch(self):
        workflow = Path(".github/workflows/daily-database-backup.yml").read_text()
        self.assertIn("recovery_slot_utc:", workflow)
        self.assertIn("recovery_run:", workflow)
        self.assertIn("BACKUP_RECOVERY_DISPATCH: ${{ inputs.recovery_run }}", workflow)
        self.assertIn("Exact UTC cron slot", workflow)
        self.assertIn("refs/heads/$DEFAULT_BRANCH", workflow)

    def test_daily_recovery_uses_a_separate_owner_authorization_flag(self):
        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text()
        source = Path("scripts/check_backup_workflow_health.py").read_text()
        self.assertIn("DAILY_BACKUP_AUTO_RECOVERY_ENABLED: ${{ inputs.alert_only && 'false' || vars.DAILY_BACKUP_AUTO_RECOVERY_ENABLED }}", workflow)
        self.assertIn('os.environ.get("DAILY_BACKUP_AUTO_RECOVERY_ENABLED", "false")', source)

    def test_watchdog_checks_twice_hourly_and_has_scoped_action_dispatch_permission(self):
        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text()
        self.assertIn('cron: "17,47 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("actions: write", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("ALERT_SMTP_USERNAME:", workflow)
        self.assertIn("ALERT_SMTP_PASSWORD:", workflow)
        self.assertIn("ALERT_EMAIL_TO:", workflow)
        self.assertIn("python scripts/check_backup_workflow_health.py", workflow)
        self.assertNotIn("BACKUP_POSTGRES_DSN:", workflow)

    def test_freshness_workflow_tags_recovery_dispatches_with_the_exact_missed_slot(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn("run-name: Backup freshness recovery [${{ github.event.inputs.expected_slot_utc || 'scheduled' }}]", workflow)
        self.assertIn("expected_slot_utc:", workflow)
        self.assertIn("required: false", workflow)
        self.assertIn('cron: "*/15 * * * *"', workflow)

    def test_freshness_monitor_has_tighter_staleness_window_than_daily_backup(self):
        from scripts.check_backup_workflow_health import WORKFLOWS
        self.assertEqual(WORKFLOWS["daily-database-backup.yml"], 30)
        self.assertEqual(WORKFLOWS["monitor-database-backup-freshness.yml"], 1)
        self.assertEqual(WORKFLOWS["backup-workflow-health-alert.yml"], 8)


class BackupWorkflowScheduleCoverageTests(unittest.TestCase):
    def test_health_alert_slot_registry_matches_its_twice_hourly_cron(self):
        from scripts.check_backup_workflow_health import SCHEDULES

        self.assertEqual(
            SCHEDULES["backup-workflow-health-alert.yml"]["slots"],
            tuple((hour, minute) for hour in range(24) for minute in (17, 47)),
        )
        self.assertEqual(
            SCHEDULES["backup-workflow-health-alert.yml"]["grace_hours"],
            1 / 3,
        )

    def test_schedule_registry_includes_daily_backup_freshness_and_watchdog(self):
        from scripts.check_backup_workflow_health import SCHEDULES, WORKFLOWS

        self.assertEqual(
            set(WORKFLOWS),
            {
                "daily-database-backup.yml",
                "hourly-database-backup.yml",
                "monitor-database-backup-freshness.yml",
                "backup-workflow-health-alert.yml",
            },
        )
        self.assertEqual(SCHEDULES["daily-database-backup.yml"]["slots"], ((3, 30),))
        self.assertEqual(
            SCHEDULES["backup-workflow-health-alert.yml"]["slots"],
            tuple((hour, minute) for hour in range(24) for minute in (17, 47)),
        )

    def test_collect_health_alerts_for_late_backup_and_missing_watchdog_slots(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health

        now = datetime(2026, 12, 7, 21, 37, tzinfo=timezone.utc)
        workflows = [
            {"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 444000001, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 443455756, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        responses = {
            "workflows": {"workflows": workflows},
            "441503108": {"workflow_runs": [{**self_run("2026-12-07T14:04:05Z"), "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/21/jobs"}]},
            "444000001": {"workflow_runs": [self_run("2026-12-07T21:10:00Z")]},
            "442927671": {"workflow_runs": [self_run("2026-12-07T21:20:00Z")]},
            "443455756": {"workflow_runs": []},
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return responses["workflows"]
            if url == "https://api.github.com/repos/owner/repo/actions/runs/21/jobs":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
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


class BackupFreshnessRecoveryTests(unittest.TestCase):
    def test_missed_due_slot_dispatches_one_read_only_recovery_with_slot_identity(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        now = datetime(2026, 12, 13, 9, 11, tzinfo=timezone.utc)
        workflows = [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]
        calls = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": workflows}
            if "event=schedule" in url:
                from urllib.parse import parse_qs, urlsplit
                self.assertEqual(
                    parse_qs(urlsplit(url).query)["created"],
                    ["2026-12-13..2026-12-13"],
                )
                return {"workflow_runs": [{"created_at": "2026-12-12T21:58:10Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/old"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)

        def fake_post(url, token, payload):
            calls.append((url, payload))

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=fake_post):
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=now)

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["slot"], "2026-12-13T06:07:00Z")
        self.assertEqual(result["workflow_id"], 442927671)
        self.assertEqual(result["dispatched_at"], now.isoformat())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], {"ref": "main", "inputs": {"expected_slot_utc": "2026-12-13T06:07:00Z", "read_only_check": True}})

    def test_successful_recovery_run_satisfies_only_its_exact_missed_slot(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        slot = "2026-12-13T06:07:00Z"
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-12T21:58:10Z", "status": "completed", "conclusion": "success"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"display_title": f"Backup freshness recovery [{slot}]", "created_at": "2026-12-13T09:12:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/recovery"}]}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=now)

        self.assertEqual(result["state"], "recovered")
        self.assertEqual(result["url"], "https://example.test/recovery")
        post.assert_not_called()

    def test_untagged_manual_success_after_missed_slot_is_accepted_as_recovery(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-12T21:58:10Z", "status": "completed", "conclusion": "success"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"display_title": "Daily encrypted PostgreSQL backup freshness monitor", "created_at": "2026-12-13T09:11:52Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/manual-recovery"}]}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc))

        self.assertEqual(result["state"], "recovered")
        self.assertEqual(result["url"], "https://example.test/manual-recovery")
        post.assert_not_called()

    def test_in_progress_recovery_is_not_dispatched_twice(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        slot = "2026-12-13T06:07:00Z"
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-12T21:58:10Z", "status": "completed", "conclusion": "success"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"event": "workflow_dispatch", "display_title": f"Backup freshness recovery [{slot}]", "created_at": "2026-12-13T09:12:00Z", "status": "in_progress", "conclusion": None}]}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc))

        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["workflow_id"], 442927671)
        self.assertEqual(result["dispatched_at"], "2026-12-13T09:12:00Z")
        post.assert_not_called()

    def test_recent_scheduled_run_prevents_fallback_dispatch(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-13T07:10:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/scheduled"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 8, 10, tzinfo=timezone.utc))

        self.assertEqual(result["state"], "scheduled_run_verified")
        post.assert_not_called()

    def test_failed_recovery_run_is_reported_and_not_retried_automatically(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        slot = "2026-12-13T06:07:00Z"
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-12T21:58:10Z", "status": "completed", "conclusion": "success"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"display_title": f"Backup freshness recovery [{slot}]", "created_at": "2026-12-13T09:12:00Z", "status": "completed", "conclusion": "failure", "html_url": "https://example.test/failed"}]}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc))

        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["url"], "https://example.test/failed")
        post.assert_not_called()

    def test_not_yet_due_slot_does_not_dispatch(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        with patch("scripts.check_backup_workflow_health._github_get") as get, \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc))

        self.assertEqual(result["state"], "not_due")
        get.assert_not_called()
        post.assert_not_called()


    def test_recent_scheduled_run_satisfies_freshness_even_if_slot_registry_is_older(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot
        calls = []
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-13T14:30:00Z", "status": "completed", "conclusion": "success"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=lambda u,t,p: calls.append(p)):
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(result["state"], "scheduled_run_verified")
        self.assertEqual(calls, [])

    def test_previous_slot_manual_success_does_not_satisfy_newer_missed_slot(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot
        calls = []
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 442927671, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": []}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"display_title": "Daily encrypted PostgreSQL backup freshness monitor", "created_at": "2026-12-13T09:11:52Z", "status": "completed", "conclusion": "success"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=lambda u,t,p: calls.append(p)):
            result = recover_missed_freshness_slot("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["slot"], "2026-12-13T12:07:00Z")
        self.assertEqual(len(calls), 1)


class BackupMissedDailyRecoveryTests(unittest.TestCase):
    def test_missed_daily_backup_slot_dispatches_encrypted_backup_with_recovery_mode(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        calls = []
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": []}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=lambda u,t,p: calls.append((u,p))):
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["slot"], "2026-12-15T03:30:00Z")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], {"ref": "main", "inputs": {"recovery_run": True, "recovery_slot_utc": "2026-12-15T03:30:00Z"}})

    def test_successful_scheduled_backup_in_grace_window_prevents_recovery_dispatch(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-15T04:15:00Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/11/jobs"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            if url == "https://api.github.com/repos/owner/repo/actions/runs/11/jobs":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "scheduled_run_verified")
        post.assert_not_called()

    def test_late_successful_scheduled_run_prevents_duplicate_recovery_dispatch(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-15T19:55:44Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/12/jobs"}]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            if url == "https://api.github.com/repos/owner/repo/actions/runs/12/jobs":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "scheduled_run_verified")
        post.assert_not_called()

    def test_existing_tagged_recovery_is_not_dispatched_twice(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        slot = "2026-12-15T03:30:00Z"
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": []}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [{"display_title": f"Encrypted PostgreSQL backup recovery [{slot}]", "created_at": "2026-12-15T05:40:00Z", "status": "in_progress", "conclusion": None}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "pending")
        post.assert_not_called()

    def test_daily_recovery_selects_yesterdays_missed_slot_before_today_slot_is_due(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        calls = []
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url or "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=lambda u,t,p: calls.append(p)):
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["slot"], "2026-12-15T03:30:00Z")
        self.assertEqual(calls[0]["inputs"]["recovery_run"], True)

    def test_successful_late_scheduled_backup_is_verified_even_when_recovery_is_disabled(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [{"created_at": "2026-12-15T09:41:18Z", "status": "completed", "conclusion": "success", "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/13/jobs"}]}
            if url == "https://api.github.com/repos/owner/repo/actions/runs/13/jobs":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup(
                "owner/repo", "token", "https://api.github.com",
                now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc), enabled=False,
            )

        self.assertEqual(result["state"], "scheduled_run_verified")
        post.assert_not_called()

    def test_due_daily_backup_does_not_dispatch_without_owner_enable_flag(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url or "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get) as get, \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(result["state"], "approval_required")
        self.assertEqual(get.call_count, 3)
        post.assert_not_called()

    def test_daily_backup_recovery_does_not_dispatch_before_grace_expires(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        with patch("scripts.check_backup_workflow_health._github_get") as get, \
             patch("scripts.check_backup_workflow_health._github_post") as post:
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(result["state"], "not_due")
        get.assert_not_called()
        post.assert_not_called()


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
             patch("scripts.check_backup_workflow_health.recover_missed_hourly_backup", return_value={"state": "not_due", "reason": "recent hourly backup"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_daily_backup", return_value={"state": "not_due", "reason": "no daily slot due"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_freshness_slot", return_value={"state": "not_due", "reason": "no slot due"}), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
            send_alert.assert_called_once_with(unhealthy)

    def test_successful_recovery_dispatch_clears_only_the_freshness_alert(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        stale = [{
            "workflow": "monitor-database-backup-freshness.yml",
            "healthy": False,
            "reason": "latest scheduled run is older than 8 hours",
            "url": "",
        }]
        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_API_URL": "https://api.github.com",
            "RENDER_API_KEY": "render-token",
            "RENDER_OWNER_ID": "owner-id",
            "RENDER_MEDIA_RECOVERY_SERVICE_ID": "cron-id",
        }
        recovered = {
            "state": "recovered",
            "slot": "2026-12-13T06:07:00Z",
            "reason": "recovery run completed/success",
            "url": "https://example.test/recovery",
        }
        healthy_render = {
            "healthy": True,
            "event_summary": {"completed_count": 1, "failed_count": 0, "canceled_count": 0, "unknown_status_count": 0, "missed_run_status": "NOT_EVALUATED_NO_APPROVED_GRACE"},
            "log_summary": {"poll_error_run_count": 0, "poll_error_total": 0, "terminal_failure_run_count": 0, "monitoring_skipped_count": 0, "malformed_metric_log_count": 0},
        }
        with patch.dict("os.environ", env), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=stale), \
             patch("scripts.check_backup_workflow_health.recover_missed_hourly_backup", return_value={"state": "not_due", "reason": "recent hourly backup"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_daily_backup", return_value={"state": "not_due", "reason": "no daily slot due"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_freshness_slot", return_value=recovered), \
             patch("scripts.check_backup_workflow_health.collect_render_media_health", return_value=healthy_render), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
            send_alert.assert_not_called()

    def test_missed_daily_backup_dispatch_is_reported_as_unhealthy_until_recovered(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main
        daily = [{"workflow": "daily-database-backup.yml", "healthy": True, "reason": "old scheduled run", "url": ""}]
        env = {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "test-token", "GITHUB_API_URL": "https://api.github.com"}
        recovery = {"state": "dispatched", "slot": "2026-12-15T03:30:00Z", "reason": "encrypted backup recovery dispatched"}
        with patch.dict("os.environ", env), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=daily), \
             patch("scripts.check_backup_workflow_health.recover_missed_hourly_backup", return_value={"state": "not_due", "reason": "recent hourly backup"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_daily_backup", return_value=recovery), \
             patch("scripts.check_backup_workflow_health.recover_missed_freshness_slot", return_value={"state": "not_due", "reason": "no freshness slot due"}), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
            self.assertFalse(daily[0]["healthy"])
            self.assertIn("03:30:00Z", daily[0]["reason"])
            send_alert.assert_called_once()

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
             patch("scripts.check_backup_workflow_health.recover_missed_hourly_backup", return_value={"state": "not_due", "reason": "recent hourly backup"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_daily_backup", return_value={"state": "not_due", "reason": "no daily slot due"}), \
             patch("scripts.check_backup_workflow_health.recover_missed_freshness_slot", return_value={"state": "not_due", "reason": "no slot due"}), \
             patch("scripts.check_backup_workflow_health.send_alert", side_effect=RuntimeError("SMTP unavailable")):
            with self.assertRaisesRegex(RuntimeError, "SMTP unavailable"):
                main()



class BackupWorkflowDelayedScheduleRegressionTests(unittest.TestCase):

    def test_collect_health_checks_all_four_workflows_and_tolerates_delayed_runs(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health

        now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        workflows = [
            {"id": 1, "path": ".github/workflows/daily-database-backup.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/monitor-database-backup-freshness.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/backup-workflow-health-alert.yml", "state": "active"},
        ]
        def record(created_at):
            return {"created_at": created_at, "status": "completed", "conclusion": "success", "html_url": "https://example.test/run"}
        daily_record = {**record("2026-12-08T14:45:00Z"), "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/31/jobs"}
        responses = {
            "workflows": {"workflows": workflows},
            "1": {"workflow_runs": [daily_record]},
            "4": {"workflow_runs": [{**record("2026-12-09T11:45:00Z"), "event": "workflow_dispatch"}]},
            "2": {"workflow_runs": [{**record("2026-12-09T11:45:00Z"), "event": "workflow_dispatch"}]},
            "3": {"workflow_runs": [record("2026-12-09T10:50:00Z")]},
        }
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return responses["workflows"]
            if url == daily_record["jobs_url"]:
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            for workflow_id in ("1", "2", "3", "4"):
                if f"/{workflow_id}/runs?branch=main&per_page=100" in url:
                    return responses[workflow_id]
            raise AssertionError(f"unexpected GitHub API URL: {url}")
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            results = collect_health("owner/repo", "token", "https://api.github.com", now=now)
        self.assertEqual(len(results), 4)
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


    def test_stale_hourly_backup_dispatches_one_encrypted_recovery(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        scheduled = {"workflow_runs": [{**{"created_at": "2026-12-17T10:37:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/old"}, "event": "schedule"}]}
        dispatched = {"workflow_runs": []}
        posts = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": scheduled["workflow_runs"] + dispatched["workflow_runs"]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        def fake_post(url, token, payload):
            posts.append((url, payload))

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post", side_effect=fake_post
        ):
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["workflow_id"], 42)
        self.assertEqual(result["dispatched_at"], now.isoformat())
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][1], {"ref": "main"})

    def test_in_flight_dispatched_hourly_backup_returns_identity_for_bounded_verification(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        runs = {"workflow_runs": [{
            "created_at": "2026-12-17T12:18:00Z",
            "status": "in_progress",
            "event": "workflow_dispatch",
            "html_url": "https://example.test/recovery",
        }]}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return runs
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup(
                "owner/repo", "token", "https://api.github.com", now=now, enabled=True,
            )

        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["workflow_id"], 42)
        self.assertEqual(result["dispatched_at"], "2026-12-17T12:18:00Z")
        post.assert_not_called()

    def test_long_running_dispatched_hourly_backup_remains_pending_across_later_slots(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 14, 30, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        runs = {"workflow_runs": [{
            "created_at": "2026-12-17T12:18:00Z",
            "status": "in_progress",
            "event": "workflow_dispatch",
            "html_url": "https://example.test/long-recovery",
        }]}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return runs
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup(
                "owner/repo", "token", "https://api.github.com", now=now, enabled=True,
            )

        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["workflow_id"], 42)
        self.assertEqual(result["dispatched_at"], "2026-12-17T12:18:00Z")
        self.assertEqual(result["url"], "https://example.test/long-recovery")
        post.assert_not_called()

    def test_stale_hourly_backup_requires_owner_enable_flag(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        stale = {"workflow_runs": [{"created_at": "2026-12-17T10:37:00Z", "status": "completed", "conclusion": "success", "event": "schedule"}]}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return stale
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=False)

        self.assertEqual(result["state"], "approval_required")
        post.assert_not_called()

    def test_recent_successful_hourly_backup_does_not_dispatch_recovery(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        scheduled = {"workflow_runs": [{**{"created_at": (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"), "status": "completed", "conclusion": "success", "html_url": "https://example.test/recent", "jobs_url": "https://api.github.com/jobs/1"}, "event": "schedule"}]}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return scheduled
            if url == "https://api.github.com/jobs/1":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now)

        self.assertEqual(result["state"], "not_due")
        post.assert_not_called()


    def test_recent_hourly_workflow_success_with_skipped_backup_job_is_not_healthy(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": (now - timedelta(minutes=20)).isoformat().replace("+00:00", "Z"), "status": "completed", "conclusion": "success", "html_url": "https://example.test/skipped", "jobs_url": "https://api.github.com/jobs/2", "event": "schedule"}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/2":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=False)

        self.assertEqual(result["state"], "approval_required")
        post.assert_not_called()

    def test_successful_backup_for_previous_slot_does_not_dispatch_before_next_slot_grace(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 15, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": "2026-12-17T11:45:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/previous-slot", "jobs_url": "https://api.github.com/jobs/previous-slot", "event": "schedule"}
        posts = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/previous-slot":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post", side_effect=lambda url, token, payload: posts.append((url, payload))
        ):
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "not_due")
        self.assertEqual(posts, [])

    def test_recent_recovery_within_15_minute_cooldown_is_not_dispatched_twice(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 15, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": "2026-12-17T12:00:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/recovery", "jobs_url": "https://api.github.com/jobs/recovery", "event": "workflow_dispatch"}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/recovery":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "recovered")
        post.assert_not_called()

    def test_hourly_recovery_does_not_dispatch_when_latest_slot_has_success_older_than_15_minutes(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        workflow = {"id": 7, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}
        run = {
            "id": 700,
            "event": "schedule",
            "created_at": "2026-12-18T02:37:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/jobs/hourly",
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [workflow]}
            if "/workflows/7/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/hourly":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        now = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as dispatch:
            result = recover_missed_hourly_backup(
                "org/repo", "token", "https://api.github.com", enabled=True, now=now
            )

        self.assertEqual(result["state"], "not_due")
        dispatch.assert_not_called()

    def test_hourly_recovery_waits_pending_until_next_slot_grace_expires(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        workflow = {"id": 7, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}
        run = {
            "id": 701,
            "event": "workflow_dispatch",
            "created_at": "2026-12-18T02:01:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/jobs/hourly",
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [workflow]}
            if "/workflows/7/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/hourly":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        now = datetime(2026, 12, 18, 2, 50, tzinfo=timezone.utc)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as dispatch:
            result = recover_missed_hourly_backup(
                "org/repo", "token", "https://api.github.com", enabled=True, now=now
            )

        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["slot"], "2026-12-18T02:07:00+00:00")
        self.assertEqual(result["next_slot"], "2026-12-18T02:37:00+00:00")
        self.assertEqual(result["retry_after"], "2026-12-18T02:57:00+00:00")
        dispatch.assert_not_called()

    def test_hourly_recovery_dispatches_for_latest_slot_after_its_grace_expires(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        workflow = {"id": 7, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}
        run = {
            "id": 702,
            "event": "workflow_dispatch",
            "created_at": "2026-12-18T02:01:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/jobs/hourly",
        }

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [workflow]}
            if "/workflows/7/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/hourly":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        now = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post", return_value={"id": 703}
        ) as dispatch:
            result = recover_missed_hourly_backup(
                "org/repo", "token", "https://api.github.com", enabled=True, now=now
            )

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["slot"], "2026-12-18T02:37:00+00:00")
        dispatch.assert_called_once()

    def test_new_half_hour_slot_can_recover_after_previous_recovery_cooldown_expires(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": "2026-12-17T12:00:00Z", "status": "completed", "conclusion": "success", "html_url": "https://example.test/recovery", "jobs_url": "https://api.github.com/jobs/recovery", "event": "workflow_dispatch"}
        posts = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/recovery":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post", side_effect=lambda url, token, payload: posts.append((url, payload))
        ):
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(len(posts), 1)

    def test_successful_backup_under_15_minutes_does_not_dispatch(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z"), "status": "completed", "conclusion": "success", "html_url": "https://example.test/recent", "jobs_url": "https://api.github.com/jobs/3", "event": "schedule"}

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/3":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post"
        ) as post:
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "not_due")
        post.assert_not_called()

    def test_stale_successful_backup_is_recovered_before_one_hour_rpo(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_hourly_backup

        now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
        workflows = {"workflows": [{"id": 42, "path": ".github/workflows/hourly-database-backup.yml", "state": "active"}]}
        run = {"created_at": (now - timedelta(minutes=46)).isoformat().replace("+00:00", "Z"), "status": "completed", "conclusion": "success", "html_url": "https://example.test/stale", "jobs_url": "https://api.github.com/jobs/4", "event": "schedule"}
        posts = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return workflows
            if "/42/runs?" in url:
                return {"workflow_runs": [run]}
            if url == "https://api.github.com/jobs/4":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "success"}]}
            raise AssertionError(f"unexpected GitHub API URL: {url}")

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post", side_effect=lambda url, token, payload: posts.append((url, payload))
        ):
            result = recover_missed_hourly_backup("owner/repo", "token", "https://api.github.com", now=now, enabled=True)

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(len(posts), 1)


class RenderCronEmptyInventoryRegressionTests(unittest.TestCase):
    def test_empty_render_cron_event_inventory_is_not_reported_healthy(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        result = summarize_render_cron_events(
            [], now=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        )

        self.assertFalse(result["healthy"])
        self.assertEqual(result["completed_count"], 0)
        self.assertIsNone(result["latest_completed_at"])
        self.assertEqual(result["missed_run_status"], "NOT_EVALUATED_NO_APPROVED_GRACE")



class BackupFreshnessRecoveryStaleSlotTests(unittest.TestCase):
    def test_old_recovery_for_previous_slot_does_not_hide_stale_monitor(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_freshness_slot

        now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)
        workflow = {
            "id": 103,
            "path": ".github/workflows/monitor-database-backup-freshness.yml",
            "state": "active",
        }
        scheduled = [{
            "event": "schedule",
            "created_at": "2026-12-18T15:14:00Z",
            "status": "completed",
            "conclusion": "success",
        }]
        old_recovery = [{
            "event": "workflow_dispatch",
            "display_title": "Backup freshness recovery [2026-12-18T12:07:00Z]",
            "created_at": "2026-12-18T14:15:00Z",
            "status": "completed",
            "conclusion": "success",
            "html_url": "https://example.test/old-recovery",
        }]
        calls = []

        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [workflow]}
            if "event=schedule" in url:
                return {"workflow_runs": scheduled}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": old_recovery}
            raise AssertionError(url)

        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), patch(
            "scripts.check_backup_workflow_health._github_post",
            side_effect=lambda url, token, payload: calls.append((url, payload)),
        ):
            result = recover_missed_freshness_slot(
                "owner/repo", "token", "https://api.github.com", now=now
            )

        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["slot"], "2026-12-18T12:07:00Z")
        self.assertEqual(len(calls), 1)


class RenderWatchdogLatestStateRegressionTests(unittest.TestCase):
    def test_latest_successful_cron_run_clears_historical_failure_state(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        events = [
            {
                "type": "cron_job_run_ended",
                "timestamp": "2026-12-19T09:45:44Z",
                "details": {"status": "unsuccessful"},
            },
            {
                "type": "cron_job_run_ended",
                "timestamp": "2026-12-19T10:00:55Z",
                "details": {"status": "successful"},
            },
        ]

        result = summarize_render_cron_events(
            events, now=datetime(2026, 12, 19, 10, 1, tzinfo=timezone.utc)
        )

        self.assertTrue(result["healthy"])
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["successful_count"], 1)
        self.assertEqual(result["latest_completed_status"], "successful")

    def test_latest_failed_cron_run_remains_unhealthy_after_prior_success(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        events = [
            {
                "type": "cron_job_run_ended",
                "timestamp": "2026-12-19T09:45:44Z",
                "details": {"status": "successful"},
            },
            {
                "type": "cron_job_run_ended",
                "timestamp": "2026-12-19T10:00:55Z",
                "details": {"status": "unsuccessful"},
            },
        ]

        result = summarize_render_cron_events(
            events, now=datetime(2026, 12, 19, 10, 1, tzinfo=timezone.utc)
        )

        self.assertFalse(result["healthy"])
        self.assertEqual(result["latest_completed_status"], "unsuccessful")

    def test_latest_healthy_watchdog_state_clears_historical_alerts(self):
        from scripts.check_backup_workflow_health import summarize_render_backup_watchdog_logs

        logs = [
            {
                "timestamp": "2026-12-19T09:45:22Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows=1",
            },
            {
                "timestamp": "2026-12-19T09:45:22Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=ALERT workflow=hourly-database-backup.yml reason=slot pending",
            },
            {
                "timestamp": "2026-12-19T10:00:55Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=hourly-database-backup.yml reason=verified backup",
            },
            {
                "timestamp": "2026-12-19T10:00:55.100Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY",
            },
        ]

        result = summarize_render_backup_watchdog_logs(logs)

        self.assertTrue(result["healthy"])
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["alert_count"], 1)
        self.assertEqual(result["status"], "HEALTHY")

    def test_latest_failed_watchdog_state_remains_unhealthy_after_prior_healthy(self):
        from scripts.check_backup_workflow_health import summarize_render_backup_watchdog_logs

        logs = [
            {
                "timestamp": "2026-12-19T10:00:00Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY",
            },
            {
                "timestamp": "2026-12-19T10:15:00Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=ALERT workflow=hourly-database-backup.yml",
            },
            {
                "timestamp": "2026-12-19T10:15:00.100Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows=1",
            },
        ]

        result = summarize_render_backup_watchdog_logs(logs)

        self.assertFalse(result["healthy"])
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["alert_count"], 1)

    def test_latest_pending_watchdog_state_is_incomplete_not_healthy_even_at_same_timestamp(self):
        from scripts.check_backup_workflow_health import summarize_render_backup_watchdog_logs

        logs = [
            {"timestamp": "2026-12-23T13:00:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=daily-database-backup.yml"},
            {"timestamp": "2026-12-23T13:00:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=PENDING workflow=hourly-database-backup.yml reason=backup still running"},
            {"timestamp": "2026-12-23T13:00:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY"},
            {"timestamp": "2026-12-23T13:00:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=PENDING pending_workflows=1"},
        ]
        result = summarize_render_backup_watchdog_logs(logs)
        self.assertFalse(result["healthy"])
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["pending_count"], 1)

    def test_newer_incomplete_watchdog_invocation_fails_closed(self):
        from scripts.check_backup_workflow_health import summarize_render_backup_watchdog_logs

        logs = [
            {
                "timestamp": "2026-12-19T10:00:00Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY",
            },
            {
                "timestamp": "2026-12-19T10:15:00Z",
                "message": "INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=hourly-database-backup.yml",
            },
        ]

        result = summarize_render_backup_watchdog_logs(logs)

        self.assertFalse(result["healthy"])
        self.assertEqual(result["status"], "INCOMPLETE")

class DailyBackupJobEvidenceRegressionTests(unittest.TestCase):
    def test_daily_scheduled_workflow_success_with_skipped_backup_job_does_not_suppress_recovery(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        calls = []
        scheduled = {
            "created_at": "2026-12-15T04:00:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/1/jobs",
        }
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": [scheduled]}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": []}
            if url == scheduled["jobs_url"]:
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get), \
             patch("scripts.check_backup_workflow_health._github_post", side_effect=lambda u, t, p: calls.append(p)):
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(len(calls), 1)

    def test_daily_recovery_workflow_success_with_skipped_backup_job_is_not_recovered(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import recover_missed_daily_backup
        recovery = {
            "display_title": "Encrypted PostgreSQL backup recovery [2026-12-15T03:30:00Z]",
            "created_at": "2026-12-15T05:40:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/2/jobs",
        }
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "event=schedule" in url:
                return {"workflow_runs": []}
            if "event=workflow_dispatch" in url:
                return {"workflow_runs": [recovery]}
            if url == recovery["jobs_url"]:
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            result = recover_missed_daily_backup("owner/repo", "token", "https://api.github.com", now=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc), enabled=True)
        self.assertEqual(result["state"], "failed")
        self.assertIn("backup job", result["reason"])

    def test_collect_health_rejects_successful_daily_workflow_when_backup_job_was_skipped(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        run = {
            "created_at": "2026-12-15T03:45:00Z",
            "status": "completed",
            "conclusion": "success",
            "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/1/jobs",
            "html_url": "https://github.com/owner/repo/actions/runs/1",
        }
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "/441503108/runs" in url:
                return {"workflow_runs": [run]}
            if url == run["jobs_url"]:
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            results = collect_health("owner/repo", "token", "https://api.github.com", now=now)
        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertFalse(daily["healthy"])
        self.assertIn("encrypted backup job", daily["reason"])

class DailyBackupWorkflowInputSafetyRegressionTests(unittest.TestCase):
    def test_recovery_inputs_are_passed_through_environment_not_shell_interpolation(self):
        workflow = Path(".github/workflows/daily-database-backup.yml").read_text()
        self.assertIn("RECOVERY_RUN: ${{ inputs.recovery_run }}", workflow)
        self.assertIn("RECOVERY_SLOT_UTC: ${{ inputs.recovery_slot_utc }}", workflow)
        self.assertIn('if [ "$RECOVERY_RUN" = "true" ]; then', workflow)
        self.assertIn('[[ "$RECOVERY_SLOT_UTC" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T03:30:00Z$ ]]', workflow)
        self.assertNotIn('${{ inputs.recovery_slot_utc }}" =~', workflow)
        self.assertNotIn('[ "${{ inputs.recovery_run }}" = "true" ]', workflow)

class DailyBackupInFlightHealthRegressionTests(unittest.TestCase):
    def test_in_flight_daily_backup_is_not_overridden_by_an_older_skipped_job(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_health
        now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        runs = [
            {
                "created_at": "2026-12-15T11:55:00Z",
                "status": "in_progress",
                "conclusion": None,
                "html_url": "https://github.com/owner/repo/actions/runs/2",
            },
            {
                "created_at": "2026-12-15T03:45:00Z",
                "status": "completed",
                "conclusion": "success",
                "jobs_url": "https://api.github.com/repos/owner/repo/actions/runs/1/jobs",
                "html_url": "https://github.com/owner/repo/actions/runs/1",
            },
        ]
        def fake_get(url, token):
            if "/actions/workflows?" in url:
                return {"workflows": [{"id": 441503108, "path": ".github/workflows/daily-database-backup.yml", "state": "active"}]}
            if "/441503108/runs" in url:
                return {"workflow_runs": runs}
            if url == "https://api.github.com/repos/owner/repo/actions/runs/1/jobs":
                return {"jobs": [{"name": "Read-only encrypted off-site backup", "conclusion": "skipped"}]}
            raise AssertionError(url)
        with patch("scripts.check_backup_workflow_health._github_get", side_effect=fake_get):
            results = collect_health("owner/repo", "token", "https://api.github.com", now=now)
        daily = next(item for item in results if item["workflow"] == "daily-database-backup.yml")
        self.assertTrue(daily["healthy"])
        self.assertIn("in-flight", daily["reason"])


if __name__ == "__main__":
    unittest.main()


class RenderErrorDiagnosticsTests(unittest.TestCase):
    def test_render_value_error_detail_is_bounded_and_redacts_urls_and_tokens(self):
        from scripts.check_backup_workflow_health import _safe_render_error_detail

        detail = _safe_render_error_detail(
            ValueError("Render Cron event pagination cursor is missing or repeated")
        )
        self.assertEqual(
            detail,
            "Render Cron event pagination cursor is missing or repeated",
        )

        unknown = _safe_render_error_detail(ValueError(
            "private payload https://api.render.com/v1/logs?token=secret "
            "github_pat_abcdefghijklmnopqrstuvwxyz123456"
        ))
        self.assertEqual(unknown, "Render API returned invalid response data")
        self.assertNotIn("api.render.com", unknown)
        self.assertNotIn("secret", unknown)
        self.assertNotIn("github_pat_", unknown)

    def test_non_value_errors_do_not_expose_exception_text(self):
        from scripts.check_backup_workflow_health import _safe_render_error_detail

        self.assertIsNone(_safe_render_error_detail(RuntimeError("private detail")))
