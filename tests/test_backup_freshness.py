import hashlib
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from scripts.check_backup_freshness import evaluate_inventory, evaluate_inventory_with_retry, evaluate_rpo_coverage
from scripts.backup_manifest import create_backup_manifest_index


class BackupFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

    def item(self, name, modified):
        return {"Name": name, "ModTime": modified.isoformat().replace("+00:00", "Z"), "IsDir": False, "Size": 123, "ID": "b2-file-id-" + hashlib.sha1(name.encode("utf-8")).hexdigest(), "Hashes": {"SHA-1": hashlib.sha1(name.encode("utf-8")).hexdigest()}}

    def manifest_index_json(self, items):
        records = []
        for item in items:
            name = item.get("Name", "")
            if not name.startswith("binance_publisher_production-") or not name.endswith(".dump.age"):
                continue
            stamp = name.split("-", 1)[1].removesuffix(".dump.age")
            snapshot = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            records.append({"archive_name": name, "snapshot_at": snapshot.isoformat().replace("+00:00", "Z"), "archive_sha1": item["Hashes"]["SHA-1"], "archive_size_bytes": item["Size"], "archive_file_id": item["ID"]})
        return create_backup_manifest_index(backups=records, updated_at=self.now, database="binance_publisher_production", host="db.example.neon.tech", hmac_key="ab" * 32)

    def rpo_kwargs(self, items):
        return {"manifest_index_json": self.manifest_index_json(items), "manifest_hmac_key": "ab" * 32, "expected_database": "binance_publisher_production", "expected_host": "db.example.neon.tech"}

    def test_accepts_latest_valid_backup_within_freshness_window(self):
        items = [self.item("binance_publisher_production-20261205T123041Z.dump.age", self.now - timedelta(hours=23)), self.item("binance_publisher_production-20261206T091650Z.dump.age", self.now - timedelta(minutes=10))]
        result = evaluate_inventory(items, now=self.now, max_age_hours=36)
        self.assertEqual(result["name"], "binance_publisher_production-20261206T091650Z.dump.age")
        self.assertEqual(result["age_seconds"], 600)

    def test_default_freshness_window_matches_one_hour_rpo(self):
        fresh = [self.item("binance_publisher_production-20261206T110100Z.dump.age", self.now - timedelta(minutes=59))]
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        self.assertEqual(evaluate_inventory(fresh, now=self.now)["age_seconds"], 59 * 60)
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory(stale, now=self.now)

    def _continuous_items(self):
        items = []
        for step in range(51):
            snapshot = self.now - timedelta(hours=25) + timedelta(minutes=30 * step)
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
        return items

    def test_rpo_coverage_accepts_continuous_half_hour_backups_across_full_window(self):
        items = self._continuous_items()
        result = evaluate_rpo_coverage(items, now=self.now, **self.rpo_kwargs(items))
        self.assertLessEqual(result["max_gap_seconds"], 1800)
        self.assertGreaterEqual(result["checked_backups"], 49)

    def test_rpo_coverage_rejects_stale_latest_snapshot_even_when_b2_modtime_is_fresh(self):
        items = []
        snapshot = self.now - timedelta(hours=25)
        while snapshot <= self.now - timedelta(hours=2):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            modified = self.now if snapshot == self.now - timedelta(hours=2) else snapshot + timedelta(seconds=20)
            items.append(self.item(name, modified))
            snapshot += timedelta(minutes=30)
        with self.assertRaisesRegex(ValueError, "RPO trailing gap exceeded.*7200s"):
            evaluate_inventory(items, now=self.now, max_gap_hours=1, rpo_window_hours=24, **self.rpo_kwargs(items))

    def test_rpo_coverage_does_not_count_future_within_skew_as_current_snapshot(self):
        items = []
        snapshot = self.now - timedelta(hours=25)
        while snapshot <= self.now - timedelta(hours=2):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
            snapshot += timedelta(minutes=30)
        future = self.now + timedelta(minutes=2)
        future_name = "binance_publisher_production-" + future.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
        items.append(self.item(future_name, future))
        with self.assertRaisesRegex(ValueError, "RPO trailing gap exceeded.*7200s"):
            evaluate_inventory(items, now=self.now, max_gap_hours=1, rpo_window_hours=24, **self.rpo_kwargs(items))

    def test_rpo_coverage_rejects_stale_archive_renamed_with_a_fresh_timestamp(self):
        items = self._continuous_items()
        signed_index = self.manifest_index_json(items)
        items[-1] = dict(items[-1], Name="binance_publisher_production-20261206T120100Z.dump.age")
        with self.assertRaisesRegex(ValueError, "references a missing B2 archive"):
            evaluate_rpo_coverage(items, now=self.now, manifest_index_json=signed_index, manifest_hmac_key="ab" * 32, expected_database="binance_publisher_production", expected_host="db.example.neon.tech")

    def test_rpo_coverage_rejects_reuploaded_large_file_with_forged_matching_sha1_metadata(self):
        items = self._continuous_items()
        signed_index = self.manifest_index_json(items)
        items[-1] = dict(items[-1], ID="attacker-new-file-version-id")
        with self.assertRaisesRegex(ValueError, "B2 file ID does not match authenticated backup index"):
            evaluate_rpo_coverage(items, now=self.now, manifest_index_json=signed_index, manifest_hmac_key="ab" * 32, expected_database="binance_publisher_production", expected_host="db.example.neon.tech")

    def test_rpo_coverage_accepts_large_b2_files_without_sha1_metadata_when_signed_manifest_matches_file_id_and_size(self):
        items = self._continuous_items()
        signed_index = self.manifest_index_json(items)
        for item in items:
            item["Hashes"] = {}
        result = evaluate_rpo_coverage(
            items,
            now=self.now,
            manifest_index_json=signed_index,
            manifest_hmac_key="ab" * 32,
            expected_database="binance_publisher_production",
            expected_host="db.example.neon.tech",
        )
        self.assertLessEqual(result["max_gap_seconds"], 1800)
        self.assertGreaterEqual(result["checked_backups"], 49)

    def test_rpo_coverage_rejects_malformed_b2_hash_metadata(self):
        items = self._continuous_items()
        signed_index = self.manifest_index_json(items)
        malformed_values = (
            None,
            "not-an-object",
            {"SHA-1": None},
            {"SHA-1": "not-a-sha1"},
        )
        for hashes in malformed_values:
            candidate = [dict(item, Hashes=hashes) for item in items]
            with self.subTest(hashes=hashes), self.assertRaisesRegex(
                ValueError, "B2 hash metadata is invalid"
            ):
                evaluate_rpo_coverage(
                    candidate,
                    now=self.now,
                    manifest_index_json=signed_index,
                    manifest_hmac_key="ab" * 32,
                    expected_database="binance_publisher_production",
                    expected_host="db.example.neon.tech",
                )

    def test_rpo_coverage_rejects_candidate_archive_missing_from_signed_index(self):
        items = self._continuous_items()
        incomplete_index = self.manifest_index_json(items[:-1])
        with self.assertRaisesRegex(ValueError, "no authenticated index record"):
            evaluate_rpo_coverage(items, now=self.now, manifest_index_json=incomplete_index, manifest_hmac_key="ab" * 32, expected_database="binance_publisher_production", expected_host="db.example.neon.tech")

    def test_rpo_coverage_reports_all_candidate_archives_missing_from_signed_index(self):
        items = self._continuous_items()
        missing_items = items[-2:]
        incomplete_index = self.manifest_index_json(items[:-2])
        expected_names = [item["Name"] for item in missing_items]
        with self.assertRaises(ValueError) as caught:
            evaluate_rpo_coverage(
                items,
                now=self.now,
                manifest_index_json=incomplete_index,
                manifest_hmac_key="ab" * 32,
                expected_database="binance_publisher_production",
                expected_host="db.example.neon.tech",
            )
        message = str(caught.exception)
        self.assertIn("2 B2 backup archives have no authenticated index record", message)
        for name in expected_names:
            self.assertIn(name, message)

    def test_rpo_coverage_rejects_historical_gap_even_when_latest_backup_is_fresh(self):
        items = []
        snapshot = self.now - timedelta(hours=25)
        while snapshot <= self.now - timedelta(hours=2):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
            snapshot += timedelta(minutes=30)
        for snapshot in (self.now - timedelta(minutes=30), self.now):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
        with self.assertRaisesRegex(ValueError, "RPO gap exceeded.*5400s"):
            evaluate_rpo_coverage(items, now=self.now, **self.rpo_kwargs(items))

    def test_inventory_retry_fails_closed_without_retrying_historical_rpo_gap(self):
        items = []
        snapshot = self.now - timedelta(hours=25)
        while snapshot <= self.now - timedelta(hours=2):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
            snapshot += timedelta(minutes=30)
        for snapshot in (self.now - timedelta(minutes=30), self.now):
            name = "binance_publisher_production-" + snapshot.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
            items.append(self.item(name, snapshot + timedelta(seconds=20)))
        fetch = Mock(return_value=items)
        pause = Mock()
        with self.assertRaisesRegex(ValueError, "RPO gap exceeded.*5400s"):
            evaluate_inventory_with_retry(fetch, now=self.now, attempts=5, sleep=pause, max_gap_hours=1, rpo_window_hours=24, **self.rpo_kwargs(items))
        fetch.assert_called_once_with()
        pause.assert_not_called()

    def test_monitor_retries_archive_visible_before_signed_index_update(self):
        items = self._continuous_items()
        old_index = self.manifest_index_json(items[:-1])
        new_index = self.manifest_index_json(items)
        fetch_inventory = Mock(return_value=items)
        fetch_index = Mock(side_effect=[old_index, new_index])
        pause = Mock()
        result = evaluate_inventory_with_retry(
            fetch_inventory, now=self.now, attempts=2, sleep=pause,
            max_gap_hours=1, rpo_window_hours=24, fetch_manifest_index=fetch_index,
            manifest_hmac_key="ab" * 32, expected_database="binance_publisher_production",
            expected_host="db.example.neon.tech",
        )
        self.assertEqual(result["rpo"]["checked_backups"], 49)
        self.assertEqual(fetch_inventory.call_count, 2)
        self.assertEqual(fetch_index.call_count, 2)
        pause.assert_called_once_with(30)

    def test_rpo_coverage_requires_a_backup_anchor_at_the_start_of_the_window(self):
        items = [self.item("binance_publisher_production-20261205T130000Z.dump.age", self.now - timedelta(hours=23)), self.item("binance_publisher_production-20261206T120000Z.dump.age", self.now)]
        with self.assertRaisesRegex(ValueError, "cannot prove full RPO window"):
            evaluate_rpo_coverage(items, now=self.now, **self.rpo_kwargs(items))

    def test_rpo_coverage_rejects_future_backup_snapshot_time(self):
        future = self.now + timedelta(minutes=6)
        name = "binance_publisher_production-" + future.strftime("%Y%m%dT%H%M%SZ") + ".dump.age"
        items = [self.item(name, future)]
        with self.assertRaisesRegex(ValueError, "future"):
            evaluate_rpo_coverage(items, now=self.now, **self.rpo_kwargs(items))

    def test_retries_stale_inventory_during_concurrent_backup_then_passes(self):
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        fresh = [self.item("binance_publisher_production-20261206T115500Z.dump.age", self.now - timedelta(minutes=5))]
        fetch = Mock(side_effect=[stale, fresh])
        pause = Mock()
        result = evaluate_inventory_with_retry(fetch, now=self.now, attempts=2, delay_seconds=30, sleep=pause)
        self.assertEqual(result["age_seconds"], 300)
        self.assertEqual(fetch.call_count, 2)
        pause.assert_called_once_with(30)

    def test_retry_exhaustion_still_fails_closed_on_stale_inventory(self):
        stale = [self.item("binance_publisher_production-20261206T105900Z.dump.age", self.now - timedelta(minutes=61))]
        fetch = Mock(return_value=stale)
        pause = Mock()
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory_with_retry(fetch, now=self.now, attempts=3, delay_seconds=7, sleep=pause)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(pause.call_count, 2)

    def test_future_timestamp_fails_immediately_without_retry(self):
        future = [self.item("binance_publisher_production-20261206T120000Z.dump.age", self.now + timedelta(minutes=6))]
        fetch = Mock(return_value=future)
        pause = Mock()
        with self.assertRaisesRegex(ValueError, "future"):
            evaluate_inventory_with_retry(fetch, now=self.now, attempts=5, sleep=pause)
        fetch.assert_called_once_with()
        pause.assert_not_called()

    def test_rejects_empty_inventory(self):
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory([], now=self.now)

    def test_rejects_stale_latest_backup(self):
        items = [self.item("binance_publisher_production-20261204T234404Z.dump.age", self.now - timedelta(hours=37))]
        with self.assertRaisesRegex(ValueError, "stale"):
            evaluate_inventory(items, now=self.now, max_age_hours=36)

    def test_ignores_directories_and_unrelated_objects(self):
        items = [{"Name": "folder", "ModTime": self.now.isoformat(), "IsDir": True}, self.item("notes.txt", self.now)]
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory(items, now=self.now)

    def test_rejects_future_modification_timestamp_beyond_clock_skew(self):
        items = [self.item("binance_publisher_production-20261206T120000Z.dump.age", self.now + timedelta(minutes=6))]
        with self.assertRaisesRegex(ValueError, "future"):
            evaluate_inventory(items, now=self.now)

    def test_ignores_malformed_backup_names(self):
        items = [self.item("binance_publisher_production-latest.dump.age", self.now)]
        with self.assertRaisesRegex(ValueError, "no encrypted production backups"):
            evaluate_inventory(items, now=self.now)


class BackupFreshnessCredentialIsolationTests(unittest.TestCase):
    def test_rclone_receives_b2_credentials_but_not_manifest_hmac_key(self):
        from scripts.check_backup_freshness import _rclone_environment
        env = _rclone_environment({"PATH": "/usr/bin", "HOME": "/tmp", "B2_APPLICATION_KEY_ID": "b2-id", "B2_APPLICATION_KEY": "b2-secret", "BACKUP_MANIFEST_HMAC_KEY": "a" * 64})
        self.assertEqual(env["RCLONE_CONFIG_B2_ACCOUNT"], "b2-id")
        self.assertEqual(env["RCLONE_CONFIG_B2_KEY"], "b2-secret")
        self.assertNotIn("BACKUP_MANIFEST_HMAC_KEY", env)


class BackupFreshnessWorkflowTests(unittest.TestCase):
    def test_both_freshness_jobs_install_signature_and_checksum_verified_pinned_rclone_without_apt(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertEqual(workflow.count("- name: Install verified rclone release"), 2)
        self.assertNotIn("apt-get install", workflow)
        self.assertNotIn("apt-get update", workflow)
        self.assertEqual(workflow.count("RCLONE_VERSION=1.76.1"), 2)
        self.assertEqual(workflow.count("RCLONE_SIGNING_FINGERPRINT=FBF737ECE9F8AB18604BD2AC93935E02FF3B54FA"), 2)
        self.assertEqual(workflow.count("gpg --batch --verify SHA256SUMS"), 2)
        self.assertEqual(workflow.count("sha256sum --check --status"), 2)
        self.assertEqual(workflow.count('rclone version | grep -F "rclone v${RCLONE_VERSION}"'), 2)

    def test_freshness_jobs_use_the_scoped_read_only_b2_key(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        scheduled_job = workflow.split("  verify-offsite-backup:", 1)[1].split(
            "  verify-offsite-backup-readonly:", 1
        )[0]
        readonly_job = workflow.split("  verify-offsite-backup-readonly:", 1)[1]
        for job_name, job in (("scheduled", scheduled_job), ("manual read-only", readonly_job)):
            self.assertIn("B2_APPLICATION_KEY_ID: ${{ secrets.B2_READONLY_VERIFIER_KEY_ID }}", job, job_name)
            self.assertIn("B2_APPLICATION_KEY: ${{ secrets.B2_READONLY_VERIFIER_KEY }}", job, job_name)
            self.assertNotIn("secrets.B2_APPLICATION_KEY_ID", job, job_name)
            self.assertNotIn("secrets.B2_APPLICATION_KEY", job, job_name)
            self.assertIn("environment:\n      name: backup-restore", job, job_name)
            expected_gate = (
                "Enforce owner-only manual dispatch"
                if job_name == "scheduled"
                else "Enforce owner-or-watchdog manual dispatch"
            )
            self.assertIn(expected_gate, job, job_name)

    def test_manual_read_only_rpo_check_uses_job_scoped_read_permissions(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn("read_only_check:", workflow)
        self.assertIn("type: boolean", workflow)
        self.assertIn("default: false", workflow)
        self.assertIn("verify-offsite-backup-readonly:", workflow)
        readonly_job = workflow.split("  verify-offsite-backup-readonly:", 1)[1]
        self.assertIn("permissions:\n      contents: read", readonly_job)
        self.assertNotIn("actions: write", readonly_job)
        self.assertIn("python scripts/check_backup_freshness.py", readonly_job)
        self.assertNotIn("recover_hourly_backup_if_stale.py", readonly_job)
        self.assertNotIn("GITHUB_TOKEN:", readonly_job)
        self.assertNotIn("GITHUB_API_URL:", readonly_job)
        self.assertIn("Enforce owner-or-watchdog manual dispatch", readonly_job)
        self.assertIn("TRIGGERING_ACTOR", readonly_job)
        self.assertIn("EVENT_SENDER: ${{ github.event.sender.login }}", readonly_job)

    def test_read_only_freshness_dispatch_allows_owner_or_trusted_actions_bot_only(self):
        import os
        import subprocess
        import textwrap

        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        readonly_job = workflow.split("  verify-offsite-backup-readonly:", 1)[1]
        gate = readonly_job.split("- name: Enforce owner-or-watchdog manual dispatch", 1)[1].split(
            "- name: Checkout trusted default-branch source", 1
        )[0]
        self.assertIn("EVENT_SENDER: ${{ github.event.sender.login }}", gate)
        script = textwrap.dedent(gate.split("run: |", 1)[1])

        def invoke(actor, triggering_actor, sender):
            env = dict(os.environ)
            env.update({
                "GITHUB_ACTOR": actor,
                "REPOSITORY_OWNER": "shehrozali6465372-ctrl",
                "TRIGGERING_ACTOR": triggering_actor,
                "EVENT_SENDER": sender,
            })
            return subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True)

        self.assertEqual(
            invoke("shehrozali6465372-ctrl", "shehrozali6465372-ctrl", "shehrozali6465372-ctrl").returncode,
            0,
        )
        self.assertEqual(
            invoke("github-actions[bot]", "github-actions[bot]", "github-actions[bot]").returncode,
            0,
        )
        self.assertNotEqual(invoke("another-user", "another-user", "another-user").returncode, 0)
        self.assertNotEqual(
            invoke("github-actions[bot]", "github-actions[bot]", "another-user").returncode,
            0,
        )
        self.assertNotEqual(
            invoke("github-actions[bot]", "another-user", "github-actions[bot]").returncode,
            0,
        )

    def test_monitor_is_read_only_by_default_and_owner_gated_for_dispatch(self):
        workflow = Path(".github/workflows/monitor-database-backup-freshness.yml").read_text()
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("group: binance-production-db-backup-freshness-monitor", workflow)
        self.assertNotIn("group: binance-production-db-backup\n", workflow)
        backup_workflow = Path(".github/workflows/hourly-database-backup.yml").read_text()
        self.assertIn("group: binance-production-db-backup\n", backup_workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("permissions:\n  actions: write\n  contents: read", workflow)
        self.assertIn("if: vars.BACKUP_AUTO_RECOVERY_ENABLED == 'true'", workflow)
        self.assertIn("python scripts/recover_hourly_backup_if_stale.py", workflow)
        self.assertIn("B2_APPLICATION_KEY_ID:", workflow)
        self.assertIn("B2_APPLICATION_KEY:", workflow)
        self.assertIn("BACKUP_MANIFEST_HMAC_KEY:", workflow)
        self.assertIn("BACKUP_EXPECTED_DATABASE:", workflow)
        self.assertIn("BACKUP_EXPECTED_HOST:", workflow)
        script = Path("scripts/check_backup_freshness.py").read_text()
        self.assertIn("--hash-type", script)
        self.assertIn("MANIFEST_INDEX_NAME", script)
        self.assertIn("verify_backup_manifest_index", script)
        self.assertIn("BACKUP_RPO=PASS", script)
        self.assertNotIn("BACKUP_POSTGRES_DSN:", workflow)


if __name__ == "__main__":
    unittest.main()
