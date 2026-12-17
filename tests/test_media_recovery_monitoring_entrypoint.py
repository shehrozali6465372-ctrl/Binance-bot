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


class MediaMonitorFailureReasonCodeTests(unittest.TestCase):
    def test_known_read_only_target_guards_map_to_stable_safe_codes(self):
        from scripts.recover_media_upload_tickets import media_monitor_failure_reason_code

        cases = {
            "production database connection settings are invalid": "database_connection_settings_invalid",
            "media recovery database allowlist is required": "database_allowlist_missing",
            "media recovery database allowlist mismatch": "database_allowlist_mismatch",
            "media recovery database host allowlist mismatch": "database_host_allowlist_mismatch",
            "media recovery DSN hostaddr/service overrides are not permitted": "dsn_host_override_forbidden",
            "media recovery requires sslmode=verify-full": "sslmode_not_verify_full",
            "media recovery requires channel_binding=require": "channel_binding_not_required",
            "media recovery client TLS is not active": "client_tls_inactive",
            "connected database identity does not match the configured allowlist": "database_identity_mismatch",
        }
        for message, expected in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(media_monitor_failure_reason_code(RuntimeError(message)), expected)

    def test_unknown_exception_message_is_never_returned_or_logged(self):
        from scripts.recover_media_upload_tickets import media_monitor_failure_reason_code, main

        secret_bearing_message = "unexpected internal error with DSN password=do-not-log"
        self.assertEqual(
            media_monitor_failure_reason_code(RuntimeError(secret_bearing_message)),
            "monitor_runtime_error",
        )

        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        env = {
            "MEDIA_RECOVERY_ENABLED": "false",
            "POSTGRES_DSN": dsn,
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "POSTGRES_ALLOWED_DATABASE": "binance_publisher_production",
        }
        stderr = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "scripts.recover_media_upload_tickets.collect_media_recovery_monitoring",
                side_effect=RuntimeError(secret_bearing_message),
            ):
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main([]), 1)
        self.assertIn("reason_code=monitor_runtime_error", stderr.getvalue())
        self.assertNotIn("do-not-log", stderr.getvalue())
        self.assertNotIn("password", stderr.getvalue())

    def test_known_guard_failure_is_reported_as_reason_code_only(self):
        from scripts.recover_media_upload_tickets import main

        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        env = {
            "MEDIA_RECOVERY_ENABLED": "false",
            "POSTGRES_DSN": dsn,
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "POSTGRES_ALLOWED_DATABASE": "binance_publisher_production",
        }
        stderr = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "scripts.recover_media_upload_tickets.collect_media_recovery_monitoring",
                side_effect=RuntimeError("media recovery database host allowlist mismatch"),
            ):
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main([]), 1)
        self.assertIn("reason_code=database_host_allowlist_mismatch", stderr.getvalue())
        self.assertNotIn("allowlist mismatch", stderr.getvalue())
