import hashlib
import hmac
import json
import unittest
from datetime import datetime, timedelta, timezone

from scripts.backup_receipts import (
    create_backup_receipt,
    parse_receipt_keyring,
    reconcile_backup_receipts,
    verify_backup_receipt,
)


class BackupArchiveReceiptTests(unittest.TestCase):
    def setUp(self):
        self.keyring = {"receipt-v1": "ab" * 32, "receipt-v2": "cd" * 32}
        self.trusted = ("receipt-v1", "receipt-v2")
        self.database = "binance_publisher_production"
        self.host = "ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech"
        self.now = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)
        self.fields = {
            "archive_name": "binance_publisher_production-20261222T160000Z.dump.age",
            "snapshot_at": "2026-12-22T16:00:00Z",
            "database": self.database,
            "host": self.host,
            "archive_size_bytes": 987654,
            "archive_sha256": "0123456789abcdef" * 4,
            "b2_file_id": "4_immutable_b2_version_id",
            "verification_outcome": "VERIFIED",
            "verified_at": "2026-12-22T16:05:00Z",
            "retention_days": 14,
        }

    def create(self, **overrides):
        fields = dict(self.fields)
        fields.update(overrides)
        return create_backup_receipt(
            **fields,
            keyring=self.keyring,
            active_key_id="receipt-v1",
        )

    def verify(self, receipt=None, **overrides):
        args = {
            "receipt_json": self.create() if receipt is None else receipt,
            "keyring": self.keyring,
            "trusted_key_ids": self.trusted,
            "expected_database": self.database,
            "expected_host": self.host,
            "now": self.now,
        }
        args.update(overrides)
        return verify_backup_receipt(**args)

    def test_signed_receipt_binds_every_required_archive_identity_field(self):
        payload = self.verify()
        for key, value in self.fields.items():
            self.assertEqual(payload[key], value)
        self.assertEqual(payload["schema_version"], 1)

    def test_schema_version_must_be_an_integer_not_boolean_or_float(self):
        domain = b"binance-square-write-to-earn:backup-archive-receipt:v1\x00"
        key = bytes.fromhex(self.keyring["receipt-v1"])
        for invalid_version in (True, 1.0, "1"):
            with self.subTest(schema_version=invalid_version):
                envelope = json.loads(self.create())
                envelope["payload"]["schema_version"] = invalid_version
                canonical = json.dumps(
                    envelope["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=True
                ).encode("utf-8")
                envelope["signature"]["value"] = hmac.new(
                    key, domain + canonical, hashlib.sha256
                ).hexdigest()
                with self.assertRaisesRegex(ValueError, "schema version"):
                    self.verify(receipt=json.dumps(envelope))

    def test_receipt_signature_is_domain_separated_and_verifies(self):
        envelope = json.loads(self.create())
        self.assertEqual(envelope["signature"]["algorithm"], "hmac-sha256")
        self.assertEqual(envelope["signature"]["key_id"], "receipt-v1")
        self.assertEqual(len(envelope["signature"]["value"]), 64)
        self.assertEqual(self.verify()["archive_name"], self.fields["archive_name"])

    def test_tampered_receipt_fields_are_rejected(self):
        for field, value in (("archive_sha256", "f" * 64), ("b2_file_id", "4_other"), ("archive_size_bytes", 1), ("verification_outcome", "PENDING")):
            with self.subTest(field=field):
                envelope = json.loads(self.create())
                envelope["payload"][field] = value
                with self.assertRaises(ValueError):
                    self.verify(receipt=json.dumps(envelope))

    def test_wrong_database_or_host_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "database"):
            self.verify(expected_database="other_database")
        with self.assertRaisesRegex(ValueError, "host"):
            self.verify(expected_host="other.example")

    def test_untrusted_or_unknown_signing_key_is_rejected(self):
        receipt = self.create()
        with self.assertRaisesRegex(ValueError, "not trusted"):
            verify_backup_receipt(
                receipt_json=receipt, keyring=self.keyring,
                trusted_key_ids=("receipt-v2",), expected_database=self.database,
                expected_host=self.host, now=self.now,
            )
        with self.assertRaisesRegex(ValueError, "key is unavailable"):
            verify_backup_receipt(
                receipt_json=receipt, keyring={"receipt-v2": "cd" * 32},
                trusted_key_ids=self.trusted, expected_database=self.database,
                expected_host=self.host, now=self.now,
            )

    def test_keyring_parser_supports_legacy_fallback_and_rotation_overlap(self):
        legacy, active, trusted = parse_receipt_keyring(
            legacy_hmac_key="ab" * 32,
            keyring_json=json.dumps({"receipt-v2": "cd" * 32}),
            active_key_id="receipt-v2",
            trusted_key_ids="legacy-manifest-v1,receipt-v2",
        )
        self.assertEqual(active, "receipt-v2")
        self.assertEqual(set(trusted), {"legacy-manifest-v1", "receipt-v2"})
        self.assertEqual(legacy["legacy-manifest-v1"], "ab" * 32)
        self.assertEqual(legacy["receipt-v2"], "cd" * 32)

    def test_rejects_snapshot_name_mismatch_and_future_verification_time(self):
        with self.assertRaisesRegex(ValueError, "snapshot timestamp"):
            self.create(snapshot_at="2026-12-22T15:59:00Z")
        with self.assertRaisesRegex(ValueError, "future"):
            self.verify(now=self.now - timedelta(hours=1))

    def test_rejects_invalid_digest_size_file_id_and_retention(self):
        cases = (
            ({"archive_sha256": "not-a-digest"}, "SHA-256"),
            ({"archive_size_bytes": 0}, "size"),
            ({"b2_file_id": " "}, "file ID"),
            ({"retention_days": 1}, "retention"),
        )
        for overrides, message in cases:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, message):
                self.create(**overrides)

    def test_reconciliation_detects_missing_duplicate_altered_and_orphaned_objects(self):
        good = self.create()
        altered = self.create(
            archive_name="binance_publisher_production-20261222T161000Z.dump.age",
            snapshot_at="2026-12-22T16:10:00Z",
            verified_at="2026-12-22T16:15:00Z",
            b2_file_id="4_receipt_version_id",
        )
        objects = [
            {"Name": self.fields["archive_name"], "ID": self.fields["b2_file_id"], "Size": self.fields["archive_size_bytes"]},
            {"Name": self.fields["archive_name"], "ID": "4_duplicate_version", "Size": self.fields["archive_size_bytes"]},
            {"Name": "binance_publisher_production-20261222T161000Z.dump.age", "ID": "4_changed_version", "Size": 7},
            {"Name": "binance_publisher_production-20261222T162000Z.dump.age", "ID": "4_no_receipt", "Size": 9},
        ]
        report = reconcile_backup_receipts(
            receipt_documents=(good, good, altered), archive_objects=objects,
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host,
            now=self.now, expected_retention_days=14,
        )
        self.assertFalse(report["healthy"])
        self.assertIn(self.fields["archive_name"], report["duplicate_receipts"])
        self.assertIn(self.fields["archive_name"], report["duplicate_archives"])
        self.assertIn("binance_publisher_production-20261222T161000Z.dump.age", report["altered_archives"])
        self.assertIn("binance_publisher_production-20261222T162000Z.dump.age", report["missing_receipts"])

    def test_reconciliation_preserves_legacy_signed_manifest_only_during_migration(self):
        from scripts.backup_manifest import create_backup_manifest_index
        legacy_record = {
            "archive_name": self.fields["archive_name"],
            "snapshot_at": self.fields["snapshot_at"],
            "archive_sha1": "0123456789abcdef0123456789abcdef01234567",
            "archive_size_bytes": self.fields["archive_size_bytes"],
            "archive_file_id": self.fields["b2_file_id"],
        }
        manifest = create_backup_manifest_index(
            backups=[legacy_record], updated_at=self.now, database=self.database,
            host=self.host, hmac_key=self.keyring["receipt-v1"],
        )
        report = reconcile_backup_receipts(
            receipt_documents=(),
            archive_objects=[{
                "Name": self.fields["archive_name"], "ID": self.fields["b2_file_id"],
                "Size": self.fields["archive_size_bytes"], "Hashes": {},
            }],
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host, now=self.now,
            expected_retention_days=14, legacy_manifest_json=manifest,
            legacy_manifest_hmac_key=self.keyring["receipt-v1"],
        )
        self.assertTrue(report["healthy"], report)
        self.assertEqual(report["legacy_index_only"], [self.fields["archive_name"]])
        self.assertEqual(report["missing_receipts"], [])

    def test_per_archive_receipt_remains_independently_valid_when_legacy_manifest_is_tampered(self):
        receipt = self.create()
        report = reconcile_backup_receipts(
            receipt_documents=(receipt,),
            archive_objects=[{
                "Name": self.fields["archive_name"], "ID": self.fields["b2_file_id"],
                "Size": self.fields["archive_size_bytes"],
            }],
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host, now=self.now,
            expected_retention_days=14, legacy_manifest_json="{\"tampered\":true}",
            legacy_manifest_hmac_key=self.keyring["receipt-v1"],
        )
        self.assertTrue(report["healthy"], report)
        self.assertTrue(report["legacy_manifest_error"])

    def test_reconciliation_detects_receipt_without_archive(self):
        report = reconcile_backup_receipts(
            receipt_documents=(self.create(),), archive_objects=[],
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host,
            now=self.now, expected_retention_days=14,
        )
        self.assertIn(self.fields["archive_name"], report["orphaned_receipts"])

    def test_reconciliation_rejects_retention_mismatch(self):
        receipt = self.create(retention_days=15)
        report = reconcile_backup_receipts(
            receipt_documents=(receipt,),
            archive_objects=[{"Name": self.fields["archive_name"], "ID": self.fields["b2_file_id"], "Size": self.fields["archive_size_bytes"]}],
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host,
            now=self.now, expected_retention_days=14,
        )
        self.assertIn(self.fields["archive_name"], report["retention_mismatches"])

    def test_reconciliation_rejects_expected_retention_above_receipt_schema_limit(self):
        with self.assertRaisesRegex(ValueError, "expected backup retention"):
            reconcile_backup_receipts(
                receipt_documents=(), archive_objects=(), keyring=self.keyring,
                trusted_key_ids=self.trusted, expected_database=self.database,
                expected_host=self.host, now=self.now, expected_retention_days=3651,
            )

    def test_reconciliation_rejects_unbounded_retention_grace_before_date_arithmetic(self):
        with self.assertRaisesRegex(ValueError, "backup retention grace"):
            reconcile_backup_receipts(
                receipt_documents=(), archive_objects=(), keyring=self.keyring,
                trusted_key_ids=self.trusted, expected_database=self.database,
                expected_host=self.host, now=self.now, expected_retention_days=14,
                retention_grace_days=10**9,
            )

    def test_reconciliation_flags_objects_past_declared_retention(self):
        old_receipt = self.create(
            archive_name="binance_publisher_production-20261201T120000Z.dump.age",
            snapshot_at="2026-12-01T12:00:00Z",
            verified_at="2026-12-01T12:05:00Z",
        )
        old_name = "binance_publisher_production-20261201T120000Z.dump.age"
        report = reconcile_backup_receipts(
            receipt_documents=(old_receipt,),
            archive_objects=[{"Name": old_name, "ID": self.fields["b2_file_id"], "Size": self.fields["archive_size_bytes"]}],
            keyring=self.keyring, trusted_key_ids=self.trusted,
            expected_database=self.database, expected_host=self.host,
            now=self.now, expected_retention_days=14,
        )
        self.assertIn(old_name, report["expired_archives"])
        self.assertIn(old_name, report["expired_receipts"])

    def test_receipt_retry_is_deterministic_and_conflicting_reissue_is_rejected(self):
        first = self.create()
        retry = self.create()
        self.assertEqual(first, retry)
        conflicting = self.create(archive_sha256="f" * 64)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            verify_backup_receipt(
                receipt_json=conflicting, keyring=self.keyring,
                trusted_key_ids=self.trusted, expected_database=self.database,
                expected_host=self.host, now=self.now,
                expected_payload=json.loads(first)["payload"],
            )


if __name__ == "__main__":
    unittest.main()

class BackupReceiptB2ReconciliationTests(unittest.TestCase):
    def test_b2_reconciliation_rejects_retention_above_schema_limit_before_network_io(self):
        from unittest.mock import patch
        from scripts.reconcile_backup_receipts import reconcile_b2_prefix
        with patch("scripts.reconcile_backup_receipts.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "expected backup retention"):
                reconcile_b2_prefix(
                    remote="b2:bucket/prefix", rclone_env={}, keyring={"receipt-v1": "ab" * 32},
                    trusted_key_ids=("receipt-v1",), expected_database="db",
                    expected_host="db.example.neon.tech", expected_retention_days=3651,
                )
        run.assert_not_called()

    def test_version_aware_inventory_and_receipt_reads_are_read_only(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.reconcile_backup_receipts import reconcile_b2_prefix

        keyring = {"receipt-v1": "ab" * 32}
        now = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)
        name = "binance_publisher_production-20261222T160000Z.dump.age"
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-22T16:00:00Z",
            database="binance_publisher_production", host="db.example.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32,
            b2_file_id="4_current_version", verification_outcome="VERIFIED",
            verified_at="2026-12-22T16:05:00Z", retention_days=14,
            keyring=keyring, active_key_id="receipt-v1",
        )
        inventory = [
            {"Name": name, "ID": "4_current_version", "Size": 123},
            {"Name": name + ".receipt.json", "ID": "4_receipt_version", "Size": len(receipt)},
        ]
        commands = []
        def fake_run(command, check, env, **kwargs):
            commands.append(command)
            if command[1] == "lsjson":
                return SimpleNamespace(stdout=json.dumps(inventory))
            if command[1] == "cat":
                return SimpleNamespace(stdout=receipt)
            raise AssertionError("reconciliation must not invoke a B2 write command")
        with patch("scripts.reconcile_backup_receipts.subprocess.run", side_effect=fake_run):
            report = reconcile_b2_prefix(
                remote="b2:bucket/prefix", rclone_env={}, keyring=keyring,
                trusted_key_ids=("receipt-v1",), expected_database="binance_publisher_production",
                expected_host="db.example.neon.tech", now=now,
            )
        self.assertTrue(report["healthy"], report)
        self.assertIn("--b2-versions", commands[0])
        self.assertIn("--hash", commands[0])
        self.assertIn("SHA-1", commands[0])
        self.assertEqual([command[1] for command in commands], ["lsjson", "cat"])

    def test_version_aware_inventory_flags_duplicate_archive_versions(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.reconcile_backup_receipts import reconcile_b2_prefix
        keyring = {"receipt-v1": "ab" * 32}
        name = "binance_publisher_production-20261222T160000Z.dump.age"
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-22T16:00:00Z",
            database="binance_publisher_production", host="db.example.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32,
            b2_file_id="4_current_version", verification_outcome="VERIFIED",
            verified_at="2026-12-22T16:05:00Z", retention_days=14,
            keyring=keyring, active_key_id="receipt-v1",
        )
        inventory = [
            {"Name": name, "ID": "4_current_version", "Size": 123},
            {"Name": name, "ID": "4_old_version", "Size": 122},
            {"Name": name + ".receipt.json", "ID": "4_receipt_version", "Size": len(receipt)},
        ]
        def fake_run(command, check, env, **kwargs):
            if command[1] == "lsjson": return SimpleNamespace(stdout=json.dumps(inventory))
            if command[1] == "cat": return SimpleNamespace(stdout=receipt)
            raise AssertionError("unexpected B2 command")
        with patch("scripts.reconcile_backup_receipts.subprocess.run", side_effect=fake_run):
            report = reconcile_b2_prefix(
                remote="b2:bucket/prefix", rclone_env={}, keyring=keyring,
                trusted_key_ids=("receipt-v1",), expected_database="binance_publisher_production",
                expected_host="db.example.neon.tech", now=datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc),
            )
        self.assertFalse(report["healthy"])
        self.assertIn(name, report["duplicate_archives"])

    def test_reconciliation_rejects_receipt_stored_under_another_archive_name(self):
        keyring = {"receipt-v1": "ab" * 32}
        name = "binance_publisher_production-20261222T160000Z.dump.age"
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-22T16:00:00Z",
            database="binance_publisher_production", host="ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32, b2_file_id="4_version",
            verification_outcome="VERIFIED", verified_at="2026-12-22T16:05:00Z",
            retention_days=14, keyring=keyring, active_key_id="receipt-v1",
        )
        wrong_object_name = "binance_publisher_production-20261222T161000Z.dump.age.receipt.json"
        report = reconcile_backup_receipts(
            receipt_documents=((wrong_object_name, receipt),),
            archive_objects=[{"Name": name, "ID": "4_version", "Size": 123}],
            receipt_object_names=(wrong_object_name,),
            keyring=keyring, trusted_key_ids=("receipt-v1",),
            expected_database="binance_publisher_production",
            expected_host="ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech",
            now=datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc), expected_retention_days=14,
        )
        self.assertFalse(report["healthy"])
        self.assertTrue(report["invalid_receipts"])

class BackupReceiptWorkflowContractTests(unittest.TestCase):
    def test_backup_workflows_keep_legacy_manifest_and_forward_optional_receipt_keyring(self):
        root = __import__('pathlib').Path(__file__).resolve().parents[1]
        for filename in ('hourly-database-backup.yml', 'daily-database-backup.yml'):
            source = (root / '.github' / 'workflows' / filename).read_text()
            self.assertIn('BACKUP_MANIFEST_HMAC_KEY: ${{ secrets.BACKUP_MANIFEST_HMAC_KEY }}', source)
            self.assertIn('BACKUP_RECEIPT_HMAC_KEYRING_JSON: ${{ secrets.BACKUP_RECEIPT_HMAC_KEYRING_JSON }}', source)
            self.assertIn('BACKUP_RECEIPT_ACTIVE_KEY_ID: ${{ vars.BACKUP_RECEIPT_ACTIVE_KEY_ID }}', source)
            self.assertIn('BACKUP_RECEIPT_TRUSTED_KEY_IDS: ${{ vars.BACKUP_RECEIPT_TRUSTED_KEY_IDS }}', source)
            self.assertIn('concurrency:', source)
            self.assertIn('cancel-in-progress: false', source)

    def test_reconciliation_workflow_uses_dedicated_read_list_only_restore_key(self):
        root = __import__('pathlib').Path(__file__).resolve().parents[1]
        source = (root / '.github' / 'workflows' / 'reconcile-b2-backup-receipts.yml').read_text()
        self.assertIn('workflow_dispatch:', source)
        self.assertIn('schedule:', source)
        self.assertIn('cron: "17,47 * * * *"', source)
        self.assertIn("if: vars.BINANCE_BACKUP_ENABLED == 'true' && vars.BACKUP_RECEIPT_RECONCILIATION_ENABLED == 'true'", source)
        self.assertIn('group: binance-production-db-backup', source)
        self.assertIn('cancel-in-progress: false', source)
        self.assertIn('contents: read', source)
        self.assertIn('environment:\n      name: backup-restore', source)
        self.assertIn('github.triggering_actor', source)
        self.assertNotIn('secrets.B2_RESTORE_APPLICATION_KEY_ID', source)
        self.assertIn('B2_RECEIPT_VERIFY_APPLICATION_KEY_ID: ${{ secrets.B2_READONLY_VERIFIER_KEY_ID }}', source)
        self.assertIn('B2_RECEIPT_VERIFY_APPLICATION_KEY: ${{ secrets.B2_READONLY_VERIFIER_KEY }}', source)
        self.assertNotIn('B2_RECEIPT_VERIFY_APPLICATION_KEY_ID: ${{ secrets.B2_APPLICATION_KEY_ID }}', source)
        self.assertNotIn('B2_RECEIPT_VERIFY_APPLICATION_KEY: ${{ secrets.B2_APPLICATION_KEY }}', source)
        self.assertIn('python scripts/reconcile_backup_receipts.py', source)

    def test_reconciliation_workflow_pins_verified_rclone_release(self):
        root = __import__('pathlib').Path(__file__).resolve().parents[1]
        source = (root / '.github' / 'workflows' / 'reconcile-b2-backup-receipts.yml').read_text()
        self.assertIn('RCLONE_VERSION=1.76.1', source)
        self.assertIn('RCLONE_SIGNING_FINGERPRINT=FBF737ECE9F8AB18604BD2AC93935E02FF3B54FA', source)
        self.assertIn('"https://downloads.rclone.org/v${RCLONE_VERSION}/SHA256SUMS"', source)
        self.assertIn('gpg --batch --verify SHA256SUMS', source)
        self.assertIn('sha256sum --check --status', source)
        self.assertIn('rclone version', source)
        self.assertNotIn('apt-get install --yes --no-install-recommends rclone', source)

class BackupReceiptFailClosedEdgeTests(unittest.TestCase):
    def test_empty_b2_inventory_is_not_reported_healthy(self):
        report = reconcile_backup_receipts(
            receipt_documents=(), archive_objects=(), keyring={"receipt-v1": "ab" * 32},
            trusted_key_ids=("receipt-v1",), expected_database="binance_publisher_production",
            expected_host="db.example.neon.tech", now=datetime(2026, 12, 22, tzinfo=timezone.utc),
        )
        self.assertFalse(report["healthy"])
        self.assertTrue(report["empty_inventory"])

class BackupReceiptRetryPolicyTests(unittest.TestCase):
    def test_read_only_b2_retry_uses_bounded_exponential_backoff_with_jitter(self):
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.backup_postgres_to_b2 import _run_rclone_read
        attempts = [
            subprocess.CalledProcessError(1, ["rclone"], stderr="503 service unavailable"),
            subprocess.TimeoutExpired(["rclone"], 120),
            SimpleNamespace(stdout="ok"),
        ]
        delays = []
        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=attempts) as run:
            result = _run_rclone_read(
                ["rclone", "lsjson", "b2:bucket/prefix"], {}, attempts=3,
                base_delay_seconds=0.5, sleep=delays.append, jitter=lambda low, high: high,
            )
        self.assertEqual(result.stdout, "ok")
        self.assertEqual(run.call_count, 3)
        self.assertEqual(delays, [0.625, 1.25])

    def test_read_only_b2_retry_does_not_retry_authentication_failures(self):
        import subprocess
        from unittest.mock import patch
        from scripts.backup_postgres_to_b2 import _run_rclone_read
        failure = subprocess.CalledProcessError(1, ["rclone"], stderr="401 bad_auth_token")
        with patch("scripts.backup_postgres_to_b2.subprocess.run", side_effect=failure) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                _run_rclone_read(["rclone", "lsjson", "b2:bucket/prefix"], {}, sleep=lambda _: None)
        self.assertEqual(run.call_count, 1)

    def test_b2_write_helper_disables_high_level_retries_but_keeps_bounded_low_level_retries(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.backup_postgres_to_b2 import _run_rclone_write
        with patch("scripts.backup_postgres_to_b2.subprocess.run", return_value=SimpleNamespace()) as run:
            _run_rclone_write(["rclone", "copyto", "/tmp/archive", "b2:bucket/archive"], {})
        command = run.call_args.args[0]
        self.assertEqual(command[0:2], ["rclone", "copyto"])
        self.assertEqual(command[2], "/tmp/archive")
        self.assertIn("--retries", command)
        self.assertEqual(command[command.index("--retries") + 1], "1")
        self.assertIn("--low-level-retries", command)
        self.assertEqual(command[command.index("--low-level-retries") + 1], "10")
        self.assertEqual(command[-1], "b2:bucket/archive")

    def test_retention_grace_window_is_reported_without_false_expiry_failure(self):
        grace_now = datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc)
        name = "binance_publisher_production-20261208T150000Z.dump.age"
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-08T15:00:00Z",
            database="binance_publisher_production", host="db.example.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32, b2_file_id="4_version",
            verification_outcome="VERIFIED", verified_at="2026-12-08T15:05:00Z",
            retention_days=14, keyring={"receipt-v1": "ab" * 32}, active_key_id="receipt-v1",
        )
        report = reconcile_backup_receipts(
            receipt_documents=(),
            archive_objects=[{"Name": name, "ID": "4_version", "Size": 123}],
            receipt_object_names=(name + ".receipt.json",),
            keyring={"receipt-v1": "ab" * 32}, trusted_key_ids=("receipt-v1",),
            expected_database="binance_publisher_production", expected_host="db.example.neon.tech",
            now=grace_now, expected_retention_days=14, retention_grace_days=1,
        )
        self.assertTrue(report["healthy"], report)
        self.assertIn(name, report["retention_grace_archives"])
        self.assertIn(name, report["retention_grace_receipts"])

    def test_rclone_b2_version_suffixes_are_detected_for_archives_and_receipts(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts.reconcile_backup_receipts import reconcile_b2_prefix
        keyring = {"receipt-v1": "ab" * 32}
        name = "binance_publisher_production-20261222T160000Z.dump.age"
        receipt_name = name + ".receipt.json"
        inventory = [
            {"Name": name, "ID": "4_current_archive", "Size": 123, "Hashes": {}},
            {"Name": "binance_publisher_production-20261222T160000Z.dump-v2026-12-22-160500-000.age", "ID": "4_old_archive", "Size": 120, "Hashes": {}},
            {"Name": receipt_name, "ID": "4_current_receipt", "Size": 300},
            {"Name": "binance_publisher_production-20261222T160000Z.dump.age.receipt-v2026-12-22-160501-000.json", "ID": "4_old_receipt", "Size": 299},
        ]
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-22T16:00:00Z",
            database="binance_publisher_production", host="db.example.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32, b2_file_id="4_current_archive",
            verification_outcome="VERIFIED", verified_at="2026-12-22T16:05:00Z",
            retention_days=14, keyring=keyring, active_key_id="receipt-v1",
        )
        def fake_run(command, check, env, **kwargs):
            if command[1] == "lsjson": return SimpleNamespace(stdout=json.dumps(inventory))
            if command[1] == "cat" and command[-1].endswith(receipt_name): return SimpleNamespace(stdout=receipt)
            raise AssertionError("unexpected B2 read")
        with patch("scripts.reconcile_backup_receipts.subprocess.run", side_effect=fake_run):
            report = reconcile_b2_prefix(
                remote="b2:bucket/prefix", rclone_env={}, keyring=keyring,
                trusted_key_ids=("receipt-v1",), expected_database="binance_publisher_production",
                expected_host="db.example.neon.tech", now=datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc),
            )
        self.assertFalse(report["healthy"])
        self.assertEqual(report["versioned_archive_objects"], ["binance_publisher_production-20261222T160000Z.dump-v2026-12-22-160500-000.age"])
        self.assertEqual(report["versioned_receipt_objects"], ["binance_publisher_production-20261222T160000Z.dump.age.receipt-v2026-12-22-160501-000.json"])

class BackupReceiptOrphanDeduplicationRegressionTests(unittest.TestCase):
    def test_orphan_receipt_is_reported_once_when_document_and_inventory_name_both_exist(self):
        keyring = {"receipt-v1": "ab" * 32}
        name = "binance_publisher_production-20261222T160000Z.dump.age"
        now = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)
        receipt = create_backup_receipt(
            archive_name=name, snapshot_at="2026-12-22T16:00:00Z",
            database="binance_publisher_production", host="ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech",
            archive_size_bytes=123, archive_sha256="01" * 32, b2_file_id="4_version",
            verification_outcome="VERIFIED", verified_at="2026-12-22T16:05:00Z",
            retention_days=14, keyring=keyring, active_key_id="receipt-v1",
        )
        report = reconcile_backup_receipts(
            receipt_documents=((name + ".receipt.json", receipt),),
            archive_objects=(), receipt_object_names=(name + ".receipt.json",),
            keyring=keyring, trusted_key_ids=("receipt-v1",),
            expected_database="binance_publisher_production",
            expected_host="ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech",
            now=now, expected_retention_days=14,
        )
        self.assertEqual(report["orphaned_receipts"], [name])
