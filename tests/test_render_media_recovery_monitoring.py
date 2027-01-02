import unittest
from datetime import datetime, timedelta, timezone


class RenderMediaRecoveryEventMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc)

    def test_render_event_summary_counts_failed_cancelled_and_successful_runs(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        events = [
            {"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}},
            {"timestamp": "2026-12-09T15:30:00Z", "type": "cron_job_run_ended", "details": {"status": "unsuccessful"}},
            {"timestamp": "2026-12-09T15:15:00Z", "type": "cron_job_run_ended", "details": {"status": "canceled"}},
            {"timestamp": "2026-12-09T15:00:00Z", "type": "cron_job_run_started", "details": {}},
        ]

        result = summarize_render_cron_events(events, now=self.now)

        self.assertEqual(result["completed_count"], 3)
        self.assertEqual(result["successful_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["canceled_count"], 1)
        self.assertEqual(result["started_count"], 1)
        self.assertEqual(result["latest_completed_at"], "2026-12-09T15:45:00+00:00")
        self.assertEqual(result["latest_completed_status"], "successful")
        self.assertTrue(result["healthy"])

    def test_render_event_summary_fails_closed_on_unknown_completion_status(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        result = summarize_render_cron_events(
            [{"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "mystery"}}],
            now=self.now,
        )

        self.assertFalse(result["healthy"])
        self.assertEqual(result["unknown_status_count"], 1)

    def test_render_event_summary_does_not_invent_missed_run_threshold(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        result = summarize_render_cron_events([], now=self.now)

        # Without any observed completed execution, the inventory is not
        # evidence of health. This does not infer a missed-run threshold.
        self.assertFalse(result["healthy"])
        self.assertEqual(result["completed_count"], 0)
        self.assertIsNone(result["latest_completed_at"])
        self.assertEqual(result["missed_run_status"], "NOT_EVALUATED_NO_APPROVED_GRACE")

    def test_render_log_summary_counts_repeated_poll_errors_without_exposing_messages(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        logs = [
            {"message": "media recovery: poll_errors=1 failed=0"},
            {"message": "media recovery: poll_errors=2 failed=0"},
            {"message": "media recovery disabled: MEDIA_RECOVERY_ENABLED is not true"},
            {"message": "unrelated log"},
        ]

        result = summarize_render_media_logs(logs)

        self.assertEqual(result["poll_error_run_count"], 2)
        self.assertEqual(result["poll_error_total"], 3)
        self.assertEqual(result["terminal_failure_run_count"], 0)
        self.assertEqual(result["disabled_guard_log_count"], 1)
        self.assertNotIn("messages", result)

    def test_render_log_summary_counts_terminal_failures_and_malformed_metrics_safely(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([
            {"message": "media recovery: poll_errors=0 failed=1"},
            {"message": "media recovery: poll_errors=unknown failed=0"},
        ])

        self.assertEqual(result["terminal_failure_run_count"], 1)
        self.assertEqual(result["malformed_metric_log_count"], 1)
        self.assertFalse(result["healthy"])

    def test_render_health_collection_uses_only_read_endpoints_and_bounded_window(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        calls = []
        def fake_get(url, token):
            calls.append(url)
            if "/events?" in url:
                return {"events": [
                    {"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}
                ]}
            if "/logs?" in url:
                return {"logs": [
                    {"timestamp": "2026-12-09T15:45:00Z", "message": "media recovery: poll_errors=0 failed=0"},
                    {"timestamp": "2026-12-09T15:45:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=backup"},
                    {"timestamp": "2026-12-09T15:45:00.100Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY"},
                ]}
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-db8u854s728c73b3pr60",
                now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
            )

        self.assertTrue(result["healthy"])
        self.assertTrue(result["watchdog_summary"]["healthy"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(url.startswith("https://api.render.com/v1/") for url in calls))
        self.assertTrue(all("POST" not in url and "trigger" not in url for url in calls))
        self.assertTrue(all("text=" not in url for url in calls if "/logs?" in url))
        self.assertTrue(all("ownerId=tea-db8u854s728c73b3pr60" in url for url in calls if "/logs?" in url))


class RenderRequestStageDiagnosticsTests(unittest.TestCase):
    def test_event_request_timeout_identifies_events_stage_without_url_or_token(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=TimeoutError()):
            with self.assertRaises(Exception) as caught:
                collect_render_media_health(
                    "crn-secret-id", "render-secret-token", "https://api.render.com/v1",
                    owner_id="tea-secret-owner", now=self_now(), window_hours=24,
                )
        self.assertEqual(getattr(caught.exception, "endpoint", None), "events")
        self.assertEqual(getattr(caught.exception, "error_type", None), "TimeoutError")
        self.assertNotIn("render-secret", str(caught.exception))
        self.assertNotIn("crn-secret", str(caught.exception))

    def test_logs_http_error_reports_status_code_without_provider_body(self):
        import io
        import urllib.error
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        provider_body = b"secret-bearing provider response"
        error = urllib.error.HTTPError(
            "https://api.render.com/v1/logs?token=must-not-leak", 403,
            "Forbidden", hdrs=None, fp=io.BytesIO(provider_body),
        )

        def fake_get(url, token):
            if "/events?" in url:
                return {"events": [{"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}]}
            raise error

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            with self.assertRaises(Exception) as caught:
                collect_render_media_health(
                    "crn-secret-id", "render-secret-token", "https://api.render.com/v1",
                    owner_id="tea-secret-owner", now=self_now(), window_hours=24,
                )
        self.assertEqual(getattr(caught.exception, "endpoint", None), "logs")
        self.assertEqual(getattr(caught.exception, "error_type", None), "HTTPError")
        self.assertEqual(getattr(caught.exception, "status_code", None), 403)
        self.assertIn("status_code=403", str(caught.exception))
        self.assertNotIn("secret-bearing", str(caught.exception))
        self.assertNotIn("render-secret", str(caught.exception))
        self.assertNotIn("must-not-leak", str(caught.exception))

    def test_logs_request_timeout_identifies_logs_stage_without_url_or_token(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        def fake_get(url, token):
            if "/events?" in url:
                return {"events": [{"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}]}
            raise TimeoutError()

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            with self.assertRaises(Exception) as caught:
                collect_render_media_health(
                    "crn-secret-id", "render-secret-token", "https://api.render.com/v1",
                    owner_id="tea-secret-owner", now=self_now(), window_hours=24,
                )
        self.assertEqual(getattr(caught.exception, "endpoint", None), "logs")
        self.assertEqual(getattr(caught.exception, "error_type", None), "TimeoutError")
        self.assertNotIn("render-secret", str(caught.exception))
        self.assertNotIn("crn-secret", str(caught.exception))


def self_now():
    return datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc)


class RenderCronEventPaginationTests(unittest.TestCase):
    def test_render_health_collection_paginates_cron_events_beyond_100(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        calls = []
        first_page = [
            {"event": {"timestamp": f"2026-12-09T15:{index % 60:02d}:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}}
            for index in range(100)
        ]
        second_page = [{"event": {"timestamp": "2026-12-09T15:59:00Z", "type": "cron_job_run_ended", "details": {"status": "failed"}}}]

        def fake_get(url, token):
            calls.append(url)
            if "/events?" in url:
                if "cursor=cursor-99" in url:
                    return {"items": second_page}
                return {"items": first_page, "cursor": "cursor-99"}
            if "/logs?" in url:
                return {"logs": []}
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
            )

        event_calls = [url for url in calls if "/events?" in url]
        self.assertEqual(len(event_calls), 2)
        self.assertIn("cursor=cursor-99", event_calls[1])
        self.assertEqual(result["event_summary"]["completed_count"], 101)
        self.assertEqual(result["event_summary"]["failed_count"], 1)
        self.assertFalse(result["healthy"])


    def test_render_health_collection_uses_cursor_from_last_event_wrapper(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        calls = []
        first_page = [
            {
                "event": {"timestamp": f"2026-12-09T15:{index % 60:02d}:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}},
                "cursor": f"cursor-{index}",
            }
            for index in range(100)
        ]
        second_page = [{
            "event": {"timestamp": "2026-12-09T15:59:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}},
            "cursor": "cursor-100",
        }]

        def fake_get(url, token):
            calls.append(url)
            if "/events?" in url:
                if "cursor=cursor-99" in url:
                    return {"items": second_page}
                return {"items": first_page}
            if "/logs?" in url:
                return {"logs": []}
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
            )

        event_calls = [url for url in calls if "/events?" in url]
        self.assertEqual(len(event_calls), 2)
        self.assertIn("cursor=cursor-99", event_calls[1])
        self.assertEqual(result["event_summary"]["completed_count"], 101)
        self.assertTrue(result["event_summary"]["healthy"])

    def test_full_render_event_page_without_cursor_fails_closed(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        def fake_get(url, token):
            if "/events?" in url:
                return {"items": [
                    {"event": {"timestamp": "2026-12-09T15:00:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}}
                    for _ in range(100)
                ]}
            return {"logs": []}

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            with self.assertRaisesRegex(ValueError, "cursor is missing or repeated"):
                collect_render_media_health(
                    "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                    now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
                )


if __name__ == "__main__":
    unittest.main()


class RenderMediaRecoveryMonitoringWorkflowTests(unittest.TestCase):
    def test_watchdog_wires_render_api_key_and_exact_cron_service_id(self):
        from pathlib import Path

        workflow = Path(".github/workflows/backup-workflow-health-alert.yml").read_text()
        self.assertIn("RENDER_API_KEY: ${{ secrets.RENDER_API_KEY }}", workflow)
        self.assertIn("RENDER_OWNER_ID: tea-db8u854s728c73b3pr60", workflow)
        self.assertIn("RENDER_MEDIA_RECOVERY_SERVICE_ID: crn-dc67756c6qcc73bao9gg", workflow)
        self.assertIn("actions: write", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("contents: write", workflow)

    def test_render_monitor_api_failure_becomes_alert_without_exposing_error_text(self):
        import os
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "github-token",
            "RENDER_API_KEY": "render-token",
            "RENDER_OWNER_ID": "tea-db8u854s728c73b3pr60",
            "RENDER_MEDIA_RECOVERY_SERVICE_ID": "crn-example",
        }
        with patch.dict(os.environ, env, clear=True), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=[]), \
             patch("scripts.check_backup_workflow_health.collect_render_media_health", side_effect=RuntimeError("secret-bearing provider detail")), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
        alert = send_alert.call_args.args[0][0]
        self.assertEqual(alert["workflow"], "Render backup and media monitor Cron")
        self.assertIn("RuntimeError", alert["reason"])
        self.assertNotIn("secret-bearing", alert["reason"])

    def test_render_http_status_is_logged_without_provider_response_body(self):
        import contextlib
        import io
        import os
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main, RenderRequestError

        output = io.StringIO()
        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "github-token",
            "RENDER_API_KEY": "render-token",
            "RENDER_OWNER_ID": "tea-db8u854s728c73b3pr60",
            "RENDER_MEDIA_RECOVERY_SERVICE_ID": "crn-example",
        }
        with patch.dict(os.environ, env, clear=True), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=[]), \
             patch("scripts.check_backup_workflow_health.collect_render_media_health", side_effect=RenderRequestError("logs", "HTTPError", 403)), \
             patch("scripts.check_backup_workflow_health.send_alert"), \
             contextlib.redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertIn("endpoint=logs", output.getvalue())
        self.assertIn("status_code=403", output.getvalue())
        self.assertNotIn("render-token", output.getvalue())

    def test_render_value_error_detail_is_included_in_alert_without_credentials(self):
        import os
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        env = {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "github-token",
            "RENDER_API_KEY": "render-token",
            "RENDER_OWNER_ID": "tea-db8u854s728c73b3pr60",
            "RENDER_MEDIA_RECOVERY_SERVICE_ID": "crn-example",
        }
        error = ValueError(
            "Render Cron event pagination cursor is missing or repeated"
        )
        with patch.dict(os.environ, env, clear=True), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=[]), \
             patch("scripts.check_backup_workflow_health.collect_render_media_health", side_effect=error), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert:
            self.assertEqual(main(), 0)
        alert = send_alert.call_args.args[0][0]
        self.assertIn("pagination cursor is missing or repeated", alert["reason"])
        self.assertNotIn("api.render.com", alert["reason"])
        self.assertNotIn("render-secret", alert["reason"])

    def test_missing_render_api_key_is_reported_as_not_configured(self):
        import contextlib
        import io
        import os
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import main

        output = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "github-token"}, clear=True), \
             patch("scripts.check_backup_workflow_health.collect_health", return_value=[]), \
             patch("scripts.check_backup_workflow_health.send_alert") as send_alert, \
             contextlib.redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertIn("RENDER_MEDIA_MONITOR=NOT_CONFIGURED", output.getvalue())
        send_alert.assert_called_once()
        self.assertEqual(send_alert.call_args.args[0][0]["workflow"], "Render backup and media monitor Cron")
        self.assertIn("configuration missing", send_alert.call_args.args[0][0]["reason"])


    def test_render_health_collection_follows_log_pagination_without_dropping_errors(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        calls = []
        def fake_get(url, token):
            calls.append(url)
            if "/events?" in url:
                return {"events": []}
            if "/logs?" in url and "startTime=2026-12-09T15%3A00%3A00Z" not in url:
                return {
                    "logs": [{"message": "media recovery: poll_errors=1 failed=0"}],
                    "hasMore": True,
                    "nextStartTime": "2026-12-09T15:00:00Z",
                    "nextEndTime": "2026-12-09T15:30:00Z",
                }
            if "/logs?" in url and "startTime=2026-12-09T15%3A00%3A00Z" in url:
                return {
                    "logs": [{"message": "media recovery: poll_errors=2 failed=0"}],
                    "hasMore": False,
                }
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-db8u854s728c73b3pr60",
                now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
            )

        self.assertEqual(result["log_summary"]["poll_error_run_count"], 2)
        self.assertEqual(result["log_summary"]["poll_error_total"], 3)
        self.assertEqual(len([url for url in calls if "/logs?" in url]), 2)
        self.assertTrue(all("ownerId=tea-db8u854s728c73b3pr60" in url for url in calls if "/logs?" in url))

    def test_render_health_collection_fails_closed_when_log_pagination_cursor_is_missing(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        def fake_get(url, token):
            if "/events?" in url:
                return {"events": []}
            return {"logs": [], "hasMore": True}

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            with self.assertRaisesRegex(ValueError, "pagination cursor"):
                collect_render_media_health(
                    "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-db8u854s728c73b3pr60",
                    now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc), window_hours=24,
                )


class RenderMediaMonitoringUnavailableTests(unittest.TestCase):
    def test_database_target_monitoring_skipped_is_unhealthy_not_hidden_by_disabled_guard(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([
            {"message": "media recovery monitoring skipped: read-only database target settings are not configured"},
            {"message": "media recovery disabled: MEDIA_RECOVERY_ENABLED is not true"},
        ])

        self.assertFalse(result["healthy"])
        self.assertEqual(result["monitoring_skipped_count"], 1)
        self.assertEqual(result["disabled_guard_log_count"], 1)


class RenderCronWebhookStatusCompatibilityTests(unittest.TestCase):
    def test_render_event_succeeded_status_is_accepted_as_success(self):
        from scripts.check_backup_workflow_health import summarize_render_cron_events

        result = summarize_render_cron_events([
            {"timestamp": "2026-12-09T15:45:00Z", "type": "cron_job_run_ended", "details": {"status": "succeeded"}},
        ], now=datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc))

        self.assertTrue(result["healthy"])
        self.assertEqual(result["successful_count"], 1)

class RenderMediaRecoveryStructuredMetricsTests(unittest.TestCase):
    def test_current_read_only_monitor_metrics_are_parsed_as_healthy(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([{
            "message": "media recovery monitoring: state_counts={'CLAIMED': 0, 'TICKET_ISSUED': 0, 'UPLOAD_IN_FLIGHT': 0, 'COMPLETED': 0, 'FAILED': 0}, state_oldest_age_seconds={'CLAIMED': None}, pending_count=0, failed_count=0, expired_lease_count=0, unacknowledged_upload_count=0, oldest_pending_age_seconds=None"
        }])

        self.assertTrue(result["healthy"])
        self.assertEqual(result["metric_run_count"], 1)
        self.assertEqual(result["monitoring_status"], "HEALTHY")

    def test_disabled_recovery_is_not_misreported_when_read_only_monitoring_succeeds(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([
            {"message": "media recovery disabled: MEDIA_RECOVERY_ENABLED is not true"},
            {"message": "media recovery monitoring: pending_count=0, failed_count=0, expired_lease_count=0, unacknowledged_upload_count=0"},
        ])

        self.assertTrue(result["healthy"])
        self.assertEqual(result["monitoring_status"], "RECOVERY_DISABLED_MONITORING_HEALTHY")
        self.assertEqual(result["disabled_guard_log_count"], 1)

    def test_structured_monitor_detects_failed_expired_and_unacknowledged_items(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([{
            "message": "media recovery monitoring: pending_count=2, failed_count=1, expired_lease_count=1, unacknowledged_upload_count=1"
        }])

        self.assertFalse(result["healthy"])
        self.assertEqual(result["terminal_failure_run_count"], 1)
        self.assertEqual(result["expired_lease_total"], 1)
        self.assertEqual(result["unacknowledged_upload_total"], 1)

    def test_monitoring_gap_without_a_valid_metrics_snapshot_fails_closed(self):
        from scripts.check_backup_workflow_health import summarize_render_media_logs

        result = summarize_render_media_logs([{
            "message": "media recovery monitoring skipped: read-only database target settings are not configured"
        }])

        self.assertFalse(result["healthy"])
        self.assertEqual(result["monitoring_status"], "UNAVAILABLE")
        self.assertEqual(result["monitoring_skipped_count"], 1)


class RenderBackupWatchdogLogSeparationTests(unittest.TestCase):
    def test_backup_watchdog_failure_is_distinct_from_healthy_media_monitor(self):
        from scripts.check_backup_workflow_health import (
            summarize_render_backup_watchdog_logs,
            summarize_render_media_logs,
        )

        logs = [
            {"timestamp": "2026-12-19T09:45:22Z", "message": "media recovery monitoring: pending_count=0, failed_count=0, expired_lease_count=0, unacknowledged_upload_count=0"},
            {"timestamp": "2026-12-19T09:45:22Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=ALERT workflow=hourly-database-backup.yml reason=missing scheduled slot"},
            {"timestamp": "2026-12-19T09:45:22.100Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows=1"},
        ]
        media = summarize_render_media_logs(logs)
        watchdog = summarize_render_backup_watchdog_logs(logs)

        self.assertTrue(media["healthy"])
        self.assertFalse(watchdog["healthy"])
        self.assertEqual(watchdog["status"], "FAILED")
        self.assertEqual(watchdog["alert_count"], 1)

    def test_watchdog_without_pass_or_alert_evidence_fails_closed(self):
        from scripts.check_backup_workflow_health import summarize_render_backup_watchdog_logs

        result = summarize_render_backup_watchdog_logs([])
        self.assertFalse(result["healthy"])
        self.assertEqual(result["status"], "NO_EVIDENCE")


class RenderLogPaginationCapacityRegressionTests(unittest.TestCase):
    def test_render_health_collection_reads_more_than_ten_log_pages(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        page = 0
        def fake_get(url, token):
            nonlocal page
            if "/events?" in url:
                return {"events": [
                    {"timestamp": "2026-12-18T23:59:00Z", "type": "cron_job_run_ended", "details": {"status": "successful"}}
                ]}
            if "/logs?" in url:
                page += 1
                logs = [{"timestamp": "2026-12-18T23:59:00Z", "message": "media recovery monitoring: pending_count=0, failed_count=0, expired_lease_count=0, unacknowledged_upload_count=0"}]
                if page == 1:
                    logs.extend([
                        {"timestamp": "2026-12-18T23:59:00Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=PASS workflow=backup"},
                        {"timestamp": "2026-12-18T23:59:00.100Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY"},
                    ])
                response = {"logs": logs, "hasMore": page < 11}
                if response["hasMore"]:
                    response["nextStartTime"] = "2026-12-18T00:00:00Z"
                    response["nextEndTime"] = f"2026-12-18T23:{59 - page:02d}:00Z"
                return response
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                now=datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc), window_hours=24,
            )

        self.assertEqual(page, 11)
        self.assertEqual(result["log_summary"]["metric_run_count"], 11)
        self.assertTrue(result["log_summary"]["healthy"])
        self.assertTrue(result["watchdog_summary"]["healthy"])
        self.assertTrue(result["healthy"])

    def test_render_health_collection_rejects_repeated_log_pagination_cursor(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        def fake_get(url, token):
            if "/events?" in url:
                return {"events": [{
                    "timestamp": "2026-12-18T23:59:00Z",
                    "type": "cron_job_run_ended",
                    "details": {"status": "successful"},
                }]}
            return {
                "logs": [],
                "hasMore": True,
                "nextStartTime": "2026-12-18T00:00:00Z",
                "nextEndTime": "2026-12-18T23:30:00Z",
            }

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            with self.assertRaisesRegex(ValueError, "repeated or does not advance backwards"):
                collect_render_media_health(
                    "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                    now=datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc), window_hours=24,
                )


class RenderLogPaginationHighVolumeRegressionTests(unittest.TestCase):
    def test_default_24_hour_monitor_window_can_read_more_than_30_log_pages(self):
        from unittest.mock import patch
        from scripts.check_backup_workflow_health import collect_render_media_health

        page = 0

        def fake_get(url, token):
            nonlocal page
            if "/events?" in url:
                return {"events": [{
                    "timestamp": "2026-12-18T23:59:00Z",
                    "type": "cron_job_run_ended",
                    "details": {"status": "successful"},
                }]}
            if "/logs?" in url:
                page += 1
                logs = []
                if page == 1:
                    logs = [
                        {"timestamp": "2026-12-18T23:59:00Z", "message": "media recovery monitoring: pending_count=0, failed_count=0, expired_lease_count=0, unacknowledged_upload_count=0"},
                        {"timestamp": "2026-12-18T23:59:00.100Z", "message": "INDEPENDENT_BACKUP_WATCHDOG=HEALTHY"},
                    ]
                has_more = page < 35
                response = {"logs": logs, "hasMore": has_more}
                if has_more:
                    response["nextStartTime"] = "2026-12-18T00:00:00Z"
                    response["nextEndTime"] = f"2026-12-18T23:{59 - page:02d}:00Z"
                return response
            raise AssertionError(f"unexpected Render URL: {url}")

        with patch("scripts.check_backup_workflow_health._render_get", side_effect=fake_get):
            result = collect_render_media_health(
                "crn-example", "render-token", "https://api.render.com/v1", owner_id="tea-example",
                now=datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc), window_hours=24,
            )

        self.assertEqual(page, 35)
        self.assertTrue(result["healthy"])
