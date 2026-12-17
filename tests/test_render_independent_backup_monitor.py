import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts.run_render_backup_monitor import main


class RenderIndependentBackupMonitorTests(unittest.TestCase):
    def valid_env(self):
        return {
            "POSTGRES_DSN": "postgresql://readonly:secret@db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require",
            "POSTGRES_ALLOWED_HOST": "db.example.neon.tech",
            "POSTGRES_ALLOWED_DATABASE": "binance_publisher_production",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_REPOSITORY": "org/repo",
            "MEDIA_RECOVERY_ENABLED": "false",
        }

    def test_fails_closed_when_required_read_only_monitoring_config_is_missing(self):
        with patch.dict(os.environ, {"MEDIA_RECOVERY_ENABLED": "false"}, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run") as run:
                self.assertEqual(main(), 2)
                run.assert_not_called()

    def test_refuses_to_run_if_media_recovery_is_enabled(self):
        env = self.valid_env()
        env["MEDIA_RECOVERY_ENABLED"] = "true"
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run") as run:
                self.assertEqual(main(), 2)
                run.assert_not_called()

    def test_runs_media_monitor_and_independent_backup_watchdog(self):
        env = self.valid_env()
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "scripts.run_render_backup_monitor.subprocess.run",
                side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=0)],
            ) as run:
                self.assertEqual(main(), 0)
        self.assertEqual(run.call_count, 2)
        self.assertIn("recover_media_upload_tickets.py", run.call_args_list[0].args[0][1])
        self.assertIn("independent_backup_watchdog.py", run.call_args_list[1].args[0][1])

    def test_returns_failure_if_either_monitor_fails(self):
        env = self.valid_env()
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "scripts.run_render_backup_monitor.subprocess.run",
                side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)],
            ):
                self.assertEqual(main(), 1)


if __name__ == "__main__":
    unittest.main()
