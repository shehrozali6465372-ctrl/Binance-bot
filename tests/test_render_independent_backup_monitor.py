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

    def test_backup_watchdog_still_runs_when_media_database_config_is_missing(self):
        with patch.dict(os.environ, {"MEDIA_RECOVERY_ENABLED": "false", "GITHUB_TOKEN": "test-token"}, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
                self.assertEqual(main(), 1)
        self.assertEqual(run.call_count, 1)
        self.assertIn("independent_backup_watchdog.py", run.call_args.args[0][1])

    def test_backup_watchdog_still_runs_if_media_recovery_flag_is_not_false(self):
        env = self.valid_env()
        env["MEDIA_RECOVERY_ENABLED"] = "true"
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
                self.assertEqual(main(), 1)
        self.assertEqual(run.call_count, 1)
        self.assertIn("independent_backup_watchdog.py", run.call_args.args[0][1])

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

    def test_pending_backup_watchdog_is_reported_as_pending_not_monitor_failure(self):
        import contextlib
        import io
        env = self.valid_env()
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch(
            "scripts.run_render_backup_monitor.subprocess.run",
            side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=75)],
        ), contextlib.redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertIn("RENDER_BACKUP_MONITOR=PENDING", output.getvalue())
        self.assertNotIn("RENDER_BACKUP_MONITOR=HEALTHY", output.getvalue())

    def test_pending_backup_watchdog_does_not_mask_media_monitor_failure(self):
        env = self.valid_env()
        with patch.dict(os.environ, env, clear=True), patch(
            "scripts.run_render_backup_monitor.subprocess.run",
            side_effect=[SimpleNamespace(returncode=1), SimpleNamespace(returncode=75)],
        ):
            self.assertEqual(main(), 1)

    def test_returns_failure_if_either_monitor_fails(self):
        env = self.valid_env()
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "scripts.run_render_backup_monitor.subprocess.run",
                side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)],
            ):
                self.assertEqual(main(), 1)

    def test_media_monitor_can_run_when_github_backup_watchdog_token_is_missing(self):
        env = self.valid_env()
        env.pop("GITHUB_TOKEN")
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
                self.assertEqual(main(), 1)
        self.assertEqual(run.call_count, 1)
        self.assertIn("recover_media_upload_tickets.py", run.call_args.args[0][1])

    def test_child_processes_receive_only_their_own_credentials_and_bounded_timeouts(self):
        env = self.valid_env()
        env["SQUARE_API_KEY"] = "square-secret"
        env["SSL_CERT_FILE"] = "/etc/ssl/certs/custom-ca.pem"
        calls = []
        def fake_run(command, check, env, timeout):
            calls.append((command, env, timeout))
            return SimpleNamespace(returncode=0)
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run", side_effect=fake_run):
                self.assertEqual(main(), 0)
        self.assertEqual(len(calls), 2)
        media_env = calls[0][1]
        backup_env = calls[1][1]
        self.assertIn("POSTGRES_DSN", media_env)
        self.assertIn("SQUARE_API_KEY", media_env)
        self.assertEqual(media_env.get("SSL_CERT_FILE"), "/etc/ssl/certs/custom-ca.pem")
        self.assertNotIn("GITHUB_TOKEN", media_env)
        self.assertIn("GITHUB_TOKEN", backup_env)
        self.assertEqual(backup_env.get("SSL_CERT_FILE"), "/etc/ssl/certs/custom-ca.pem")
        self.assertNotIn("POSTGRES_DSN", backup_env)
        self.assertNotIn("SQUARE_API_KEY", backup_env)
        self.assertEqual(calls[0][2], 90)
        self.assertEqual(calls[1][2], 240)

    def test_media_timeout_does_not_prevent_backup_watchdog_execution(self):
        import subprocess as subprocess_module
        env = self.valid_env()
        calls = []
        def fake_run(command, check, env, timeout):
            calls.append(command)
            if "recover_media_upload_tickets.py" in command[1]:
                raise subprocess_module.TimeoutExpired(command, timeout)
            return SimpleNamespace(returncode=0)
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.run_render_backup_monitor.subprocess.run", side_effect=fake_run):
                self.assertEqual(main(), 1)
        self.assertEqual(len(calls), 2)
        self.assertIn("independent_backup_watchdog.py", calls[1][1])


if __name__ == "__main__":
    unittest.main()
