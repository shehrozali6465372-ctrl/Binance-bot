import contextlib
import io
import os
import unittest
from unittest.mock import patch


class MediaRecoveryReadOnlyMonitoringEntrypointTests(unittest.TestCase):
    def test_disabled_recovery_runs_aggregate_monitor_without_provider_or_ticket_access(self):
        from scripts.recover_media_upload_tickets import main

        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        env = {
            "MEDIA_RECOVERY_ENABLED": "false",
            "POSTGRES_DSN": dsn,
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "POSTGRES_ALLOWED_DATABASE": "binance_publisher_production",
        }
        metrics = {"pending_count": 4, "failed_count": 1, "oldest_pending_age_seconds": 900}
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.recover_media_upload_tickets.collect_media_recovery_monitoring", return_value=metrics) as monitor:
                with patch("scripts.recover_media_upload_tickets.media_ticket_cipher_from_env") as cipher:
                    with patch("scripts.recover_media_upload_tickets.ImageUploader") as uploader:
                        self.assertEqual(main([]), 0)
        monitor.assert_called_once_with(dsn, "db.example.test", "binance_publisher_production")
        cipher.assert_not_called()
        uploader.assert_not_called()

    def test_monitor_only_works_without_recovery_flag_or_square_api_key(self):
        from scripts.recover_media_upload_tickets import main

        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        env = {
            "POSTGRES_DSN": dsn,
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "POSTGRES_ALLOWED_DATABASE": "binance_publisher_production",
        }
        metrics = {"pending_count": 0, "failed_count": 0, "oldest_pending_age_seconds": None}
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.recover_media_upload_tickets.collect_media_recovery_monitoring", return_value=metrics) as monitor:
                with patch("scripts.recover_media_upload_tickets.media_ticket_cipher_from_env") as cipher:
                    with patch("scripts.recover_media_upload_tickets.ImageUploader") as uploader:
                        self.assertEqual(main(["--monitor-only"]), 0)
        monitor.assert_called_once_with(dsn, "db.example.test", "binance_publisher_production")
        cipher.assert_not_called()
        uploader.assert_not_called()

    def test_monitor_only_requires_exact_read_only_database_target_settings(self):
        from scripts.recover_media_upload_tickets import main

        stderr = io.StringIO()
        env = {
            "POSTGRES_DSN": "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require",
            "POSTGRES_ALLOWED_HOST": "db.example.test",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.recover_media_upload_tickets.collect_media_recovery_monitoring") as monitor:
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main(["--monitor-only"]), 2)
        self.assertIn("POSTGRES_ALLOWED_DATABASE", stderr.getvalue())
        monitor.assert_not_called()
