import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class HourlyBackupRecoveryStepTests(unittest.TestCase):
    def test_disabled_owner_flag_is_a_noop_and_never_dispatches(self):
        from scripts.recover_hourly_backup_if_stale import main

        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "false",
        }, clear=True), patch(
            "scripts.recover_hourly_backup_if_stale.recover_missed_hourly_backup"
        ) as recover:
            self.assertEqual(main(), 0)
        recover.assert_not_called()

    def test_enabled_recovery_uses_existing_idempotent_hourly_recovery_gate(self):
        from scripts.recover_hourly_backup_if_stale import main

        expected = {"state": "dispatched", "reason": "stale hourly backup detected; encrypted recovery dispatched"}
        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch(
            "scripts.recover_hourly_backup_if_stale.recover_missed_hourly_backup",
            return_value=expected,
        ) as recover:
            self.assertEqual(main(), 0)
        recover.assert_called_once_with(
            "owner/repo", "token", "https://api.github.com", enabled=True
        )

    def test_enabled_recovery_fails_closed_on_dispatch_error(self):
        from scripts.recover_hourly_backup_if_stale import main

        with patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
            "BACKUP_AUTO_RECOVERY_ENABLED": "true",
        }, clear=True), patch(
            "scripts.recover_hourly_backup_if_stale.recover_missed_hourly_backup",
            return_value={"state": "dispatch_failed", "reason": "hourly encrypted backup dispatch failed (HTTPError)"},
        ):
            self.assertEqual(main(), 1)

    def test_enabled_recovery_requires_repository_and_token(self):
        from scripts.recover_hourly_backup_if_stale import main

        with patch.dict(os.environ, {"BACKUP_AUTO_RECOVERY_ENABLED": "true"}, clear=True):
            self.assertEqual(main(), 2)

    def test_fifteen_minute_freshness_workflow_has_scoped_dispatch_and_owner_gate(self):
        from pathlib import Path

        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn("actions: write", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("BACKUP_AUTO_RECOVERY_ENABLED: ${{ vars.BACKUP_AUTO_RECOVERY_ENABLED }}", workflow)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", workflow)
        self.assertIn("if: vars.BACKUP_AUTO_RECOVERY_ENABLED == 'true'", workflow)
        self.assertIn("python scripts/recover_hourly_backup_if_stale.py", workflow)
        self.assertLess(
            workflow.index("python scripts/recover_hourly_backup_if_stale.py"),
            workflow.index("python scripts/check_backup_freshness.py"),
        )

    def test_manual_read_only_rpo_mode_skips_entire_recovery_job(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn("if: github.event_name != 'workflow_dispatch' || inputs.read_only_check != true", workflow)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.read_only_check == true", workflow)
        self.assertIn("verify-offsite-backup-readonly:", workflow)

    def test_script_entrypoint_runs_from_repository_root(self):
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, BACKUP_AUTO_RECOVERY_ENABLED="false")
        result = subprocess.run(
            [sys.executable, "scripts/recover_hourly_backup_if_stale.py"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("BACKUP_HOURLY_RECOVERY=DISABLED", result.stdout)


if __name__ == "__main__":
    unittest.main()
