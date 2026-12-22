import json
import unittest
from datetime import datetime, timedelta, timezone

from scripts.backup_manifest import (
    append_backup_manifest_index,
    create_backup_manifest_index,
    extract_b2_archive_sha1,
    verify_backup_manifest_index,
    verify_backup_record_against_b2,
)


class BackupManifestIndexTests(unittest.TestCase):
    def setUp(self):
        self.key = "ab" * 32
        self.database = "binance_publisher_production"
        self.host = "ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech"
        self.now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        self.record = {
            "archive_name": "binance_publisher_production-20261221T120000Z.dump.age",
            "snapshot_at": "2026-12-21T12:00:00Z",
            "archive_sha1": "0123456789abcdef0123456789abcdef01234567",
            "archive_size_bytes": 123456,
            "archive_file_id": "4_zb2f6f21365e1d29f6c580f18_f10904e5ca06493a1_d20180914_m223119_c002_v0001094_t0002",
        }

    def create(self, records=None):
        return create_backup_manifest_index(
            backups=[self.record] if records is None else records,
            updated_at=self.now,
            database=self.database,
            host=self.host,
            hmac_key=self.key,
        )

    def verify(self, manifest=None, **overrides):
        args = {
            "manifest_json": self.create() if manifest is None else manifest,
            "hmac_key": self.key,
            "expected_database": self.database,
            "expected_host": self.host,
        }
        args.update(overrides)
        return verify_backup_manifest_index(**args)

    def test_signed_index_verifies_and_contains_snapshot_record(self):
        payload = self.verify()
        self.assertEqual(payload["backups"], [self.record])
        self.assertEqual(payload["database"], self.database)
        self.assertEqual(payload["schema_version"], 2)

    def test_rejects_wrong_hmac_key_and_tampered_timestamp(self):
        with self.assertRaisesRegex(ValueError, "HMAC verification failed"):
            self.verify(hmac_key="cd" * 32)
        envelope = json.loads(self.create())
        envelope["payload"]["backups"][0]["snapshot_at"] = "2026-12-21T11:59:00Z"
        with self.assertRaisesRegex(ValueError, "HMAC verification failed"):
            self.verify(manifest=json.dumps(envelope))

    def test_rejects_wrong_database_or_host(self):
        with self.assertRaisesRegex(ValueError, "database does not match"):
            self.verify(expected_database="other_database")
        with self.assertRaisesRegex(ValueError, "host does not match"):
            self.verify(expected_host="other.example")

    def test_rejects_duplicate_archive_names_or_snapshot_timestamps(self):
        with self.assertRaisesRegex(ValueError, "duplicate backup"):
            self.create([self.record, dict(self.record)])
        second = dict(self.record, archive_name="binance_publisher_production-20261221T120001Z.dump.age")
        with self.assertRaisesRegex(ValueError, "snapshot timestamp does not match archive name"):
            self.create([self.record, second])

    def test_rejects_renamed_archive_record(self):
        with self.assertRaisesRegex(ValueError, "archive name does not match authenticated backup index"):
            verify_backup_record_against_b2(
                record=self.record,
                archive_name="binance_publisher_production-20261221T120100Z.dump.age",
                archive_sha1=self.record["archive_sha1"],
                archive_size_bytes=self.record["archive_size_bytes"],
                archive_file_id="4_zb2f6f21365e1d29f6c580f18_f10904e5ca06493a1_d20180914_m223119_c002_v0001094_t0002",
            )

    def test_rejects_changed_b2_object_hash_or_size(self):
        with self.assertRaisesRegex(ValueError, "archive SHA-1 does not match"):
            verify_backup_record_against_b2(
                record=self.record, archive_name=self.record["archive_name"],
                archive_sha1="f" * 40, archive_size_bytes=self.record["archive_size_bytes"],
                archive_file_id=self.record["archive_file_id"],
            )
        with self.assertRaisesRegex(ValueError, "archive size does not match"):
            verify_backup_record_against_b2(
                record=self.record, archive_name=self.record["archive_name"],
                archive_sha1=self.record["archive_sha1"], archive_size_bytes=1,
                archive_file_id=self.record["archive_file_id"],
            )

    def test_rejects_manifest_record_without_b2_immutable_file_id(self):
        invalid = dict(self.record)
        invalid.pop("archive_file_id")
        with self.assertRaisesRegex(ValueError, "invalid shape"):
            self.create([invalid])

    def test_rejects_reuploaded_large_file_with_forged_matching_sha1_metadata(self):
        with self.assertRaisesRegex(ValueError, "B2 file ID does not match"):
            verify_backup_record_against_b2(
                record=self.record, archive_name=self.record["archive_name"],
                archive_sha1=self.record["archive_sha1"],
                archive_size_bytes=self.record["archive_size_bytes"],
                archive_file_id="4_attacker_uploaded_new_version_with_same_name_and_size",
            )

    def test_accepts_missing_b2_sha1_metadata_when_signed_record_binds_immutable_file_version(self):
        snapshot = verify_backup_record_against_b2(
            record=self.record,
            archive_name=self.record["archive_name"],
            archive_sha1=None,
            archive_size_bytes=self.record["archive_size_bytes"],
            archive_file_id=self.record["archive_file_id"],
        )
        self.assertEqual(snapshot, datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))

    def test_b2_hash_metadata_distinguishes_omitted_sha1_from_malformed_values(self):
        self.assertIsNone(extract_b2_archive_sha1({"Hashes": {}}))
        digest = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(
            extract_b2_archive_sha1({"Hashes": {"SHA-1": digest}}),
            digest,
        )
        for item in (
            {},
            {"Hashes": None},
            {"Hashes": "not-an-object"},
            {"Hashes": {"SHA-1": None}},
            {"Hashes": {"SHA-1": "not-a-sha1"}},
        ):
            with self.subTest(item=item), self.assertRaisesRegex(
                ValueError, "B2 hash metadata is invalid"
            ):
                extract_b2_archive_sha1(item)


    def test_append_verifies_old_index_and_prunes_expired_history(self):
        expired = dict(
            self.record,
            archive_name="binance_publisher_production-20261201T120000Z.dump.age",
            snapshot_at="2026-12-01T12:00:00Z",
        )
        retained = dict(
            self.record,
            archive_name="binance_publisher_production-20261210T120000Z.dump.age",
            snapshot_at="2026-12-10T12:00:00Z",
        )
        existing = self.create([expired, retained])
        appended = append_backup_manifest_index(
            existing_manifest_json=existing,
            new_record=self.record,
            updated_at=self.now,
            database=self.database,
            host=self.host,
            hmac_key=self.key,
            retention_days=15,
        )
        payload = self.verify(manifest=appended)
        self.assertEqual([item["archive_name"] for item in payload["backups"]], [retained["archive_name"], self.record["archive_name"]])

    def test_append_rejects_invalid_existing_index_instead_of_resetting_it(self):
        invalid = self.create().replace('"hmac_sha256":"', '"hmac_sha256":"0')
        with self.assertRaisesRegex(ValueError, "HMAC signature is invalid"):
            append_backup_manifest_index(
                existing_manifest_json=invalid, new_record=self.record,
                updated_at=self.now, database=self.database, host=self.host,
                hmac_key=self.key,
            )

    def test_rejects_malformed_or_weak_hmac_key(self):
        for key in ("", "short", "zz" * 32, "ab" * 31):
            with self.subTest(key=key[:8]), self.assertRaisesRegex(ValueError, "HMAC key"):
                self.verify(hmac_key=key)

    def test_refuses_snapshot_timestamp_not_bound_to_archive_name(self):
        record = dict(self.record, snapshot_at="2026-12-21T11:59:00Z")
        with self.assertRaisesRegex(ValueError, "snapshot timestamp does not match archive name"):
            self.create([record])


if __name__ == "__main__":
    unittest.main()
