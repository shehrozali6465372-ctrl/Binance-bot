import base64
import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest import mock

from scripts import probe_b2_restore_key


class B2RestoreKeyProbeTests(unittest.TestCase):
    def setUp(self):
        self.source = {
            "PATH": "/usr/bin",
            "B2_BUCKET_NAME": "binance-w2e-db-backups-2026",
            "B2_RESTORE_APPLICATION_KEY_ID": "restore-key-id-test",
            "B2_RESTORE_APPLICATION_KEY": "restore-key-secret-test",
        }
        self.inventory = [
            {"Name": "binance_publisher_production-20261223T143145Z.dump.age", "Size": 1024, "IsDir": False},
            {"Name": "binance_publisher_production-20261223T143145Z.dump.age.receipt.json", "Size": 512, "IsDir": False},
            {"Name": "backup-rpo-manifest.json", "Size": 2048, "IsDir": False},
        ]

    def _authorization_payload(self, capabilities=None, bucket_name=None, name_prefix="postgres/daily/"):
        return {
            "apiInfo": {
                "storageApi": {
                    "allowed": {
                        "buckets": [{"id": "bucket-id", "name": bucket_name or self.source["B2_BUCKET_NAME"]}],
                        "capabilities": capabilities or ["listFiles", "readFiles"],
                        "namePrefix": name_prefix,
                    }
                }
            }
        }

    def _urlopen_context(self, payload):
        response = mock.MagicMock()
        response.read.return_value = json.dumps(payload).encode("utf-8")
        context = mock.MagicMock()
        context.__enter__.return_value = response
        context.__exit__.return_value = False
        return context

    def test_probe_exposes_safe_authorization_failure_code_and_http_status(self):
        error = HTTPError("https://api.backblazeb2.com", 401, "sensitive response body", {}, None)
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(probe_b2_restore_key.ProbeError) as caught:
                probe_b2_restore_key.probe_b2_readonly_key(self.source)
        self.assertEqual(caught.exception.code, "authorization_request_failed")
        self.assertEqual(caught.exception.http_status, 401)

    def test_main_reports_only_safe_error_metadata(self):
        output = io.StringIO()
        with mock.patch.dict(probe_b2_restore_key.os.environ, self.source, clear=True):
            with mock.patch.object(
                probe_b2_restore_key, "probe_b2_readonly_key",
                side_effect=probe_b2_restore_key.ProbeError(
                    "bucket_scope_mismatch", "B2 restore key is not restricted to the expected bucket",
                    error_type="ValueError",
                ),
            ):
                with contextlib.redirect_stdout(output):
                    result = probe_b2_restore_key.main()
        self.assertEqual(result, 1)
        self.assertIn("error_code=bucket_scope_mismatch", output.getvalue())
        self.assertNotIn(self.source["B2_RESTORE_APPLICATION_KEY_ID"], output.getvalue())
        self.assertNotIn(self.source["B2_RESTORE_APPLICATION_KEY"], output.getvalue())

    def test_probe_reports_allowlisted_rclone_error_class_without_stderr_or_credentials(self):
        payload = self._authorization_payload()
        failure = subprocess.CalledProcessError(
            23, ["rclone", "lsjson"],
            stderr="Failed to list: unauthorized: HTTP 401; secret=restore-key-secret-test",
        )
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run", side_effect=failure):
                with self.assertRaises(probe_b2_restore_key.ProbeError) as caught:
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
        self.assertEqual(caught.exception.code, "version_listing_failed")
        self.assertEqual(caught.exception.exit_code, 23)
        self.assertEqual(caught.exception.upstream_error_class, "unauthorized")
        self.assertEqual(caught.exception.upstream_http_status, 401)
        self.assertNotIn("restore-key-secret-test", str(caught.exception))
        self.assertNotIn("secret=", str(caught.exception))

    def test_workflow_is_manual_main_only_and_uses_only_restore_key(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/b2-readonly-key-probe.yml").read_text()
        self.assertIn("on:\n  workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertIn("if: github.ref == 'refs/heads/main'", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn('environment:\n      name: backup-restore', workflow)
        self.assertIn('github.triggering_actor', workflow)
        self.assertIn('Only the repository owner may dispatch the B2 verifier probe', workflow)
        self.assertIn("B2_RESTORE_APPLICATION_KEY_ID: ${{ secrets.B2_READONLY_VERIFIER_KEY_ID }}", workflow)
        self.assertIn("B2_RESTORE_APPLICATION_KEY: ${{ secrets.B2_READONLY_VERIFIER_KEY }}", workflow)
        self.assertNotIn("secrets.B2_APPLICATION_KEY", workflow)
        self.assertIn("python scripts/probe_b2_restore_key.py", workflow)
        self.assertIn('RCLONE_ARCHIVE="rclone-v${RCLONE_VERSION}-linux-amd64.zip"', workflow)
        self.assertIn('"https://downloads.rclone.org/v${RCLONE_VERSION}/SHA256SUMS"', workflow)
        self.assertIn("gpg --batch --verify SHA256SUMS", workflow)
        self.assertIn("sha256sum --check --status", workflow)
        self.assertIn("FBF737ECE9F8AB18604BD2AC93935E02FF3B54FA", workflow)
        self.assertIn("rclone version", workflow)
        self.assertNotIn("rclone selfupdate", workflow)

    def test_receipt_reconciliation_uses_dedicated_verifier_and_stays_disabled_by_default(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/reconcile-b2-backup-receipts.yml").read_text()
        self.assertIn("vars.BACKUP_RECEIPT_RECONCILIATION_ENABLED == 'true'", workflow)
        self.assertIn('environment:\n      name: backup-restore', workflow)
        self.assertIn('github.triggering_actor', workflow)
        self.assertIn("secrets.B2_READONLY_VERIFIER_KEY_ID", workflow)
        self.assertIn("secrets.B2_READONLY_VERIFIER_KEY", workflow)
        self.assertNotIn("secrets.B2_RESTORE_APPLICATION_KEY_ID", workflow)
        self.assertNotIn("secrets.B2_RESTORE_APPLICATION_KEY }}", workflow)

    def test_probe_validates_authorized_bucket_scope_before_listing_and_reading(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            if command[1] == "lsjson":
                return SimpleNamespace(stdout=json.dumps(self.inventory))
            return SimpleNamespace(stdout="")

        payload = self._authorization_payload(capabilities=["listFiles", "readFiles", "shareFiles"])
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)) as urlopen:
            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                result = probe_b2_restore_key.probe_b2_readonly_key(self.source)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, probe_b2_restore_key._AUTHORIZE_URL)
        encoded = request.get_header("Authorization").split(" ", 1)[1]
        self.assertEqual(base64.b64decode(encoded).decode(), "restore-key-id-test:restore-key-secret-test")
        self.assertEqual(result["bucket_name"], self.source["B2_BUCKET_NAME"])
        self.assertEqual(result["name_prefix"], "postgres/daily/")
        self.assertEqual(result["capabilities"], ("listFiles", "readFiles", "shareFiles"))
        self.assertEqual(result["archive"], self.inventory[0]["Name"])
        self.assertEqual(result["receipt"], self.inventory[1]["Name"])
        self.assertEqual(result["manifest"], self.inventory[2]["Name"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][0][1], "lsjson")
        self.assertIn("--b2-versions", calls[0][0])
        self.assertEqual([call[0][1] for call in calls[1:]], ["cat", "cat"])
        for _, kwargs in calls:
            self.assertEqual(kwargs["env"]["RCLONE_CONFIG_B2_ACCOUNT"], "restore-key-id-test")
            self.assertEqual(kwargs["env"]["RCLONE_CONFIG_B2_KEY"], "restore-key-secret-test")
            self.assertNotIn("B2_APPLICATION_KEY", kwargs["env"])
        self.assertTrue(all("copyto" not in call[0] and "delete" not in call[0] for call in calls))

    def test_probe_rejects_malformed_authorization_scope_without_traceback(self):
        payload = {"apiInfo": []}
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with self.assertRaises(probe_b2_restore_key.ProbeError) as caught:
                probe_b2_restore_key.probe_b2_readonly_key(self.source)
        self.assertEqual(caught.exception.code, "authorization_scope_missing")

    def test_probe_rejects_any_write_or_delete_capability_before_b2_listing(self):
        payload = self._authorization_payload(capabilities=["listFiles", "readFiles", "writeFiles"])
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "write/delete capabilities"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
                run.assert_not_called()

    def test_probe_reports_only_elevated_capability_names(self):
        payload = self._authorization_payload(capabilities=["listFiles", "readFiles", "writeFiles", "deleteFiles"])
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with self.assertRaises(probe_b2_restore_key.ProbeError) as caught:
                probe_b2_restore_key.probe_b2_readonly_key(self.source)
        self.assertEqual(caught.exception.code, "elevated_capabilities_present")
        self.assertEqual(caught.exception.unsafe_capabilities, ("deleteFiles", "writeFiles"))
        self.assertNotIn(self.source["B2_RESTORE_APPLICATION_KEY"], str(caught.exception))

    def test_probe_rejects_bucket_scope_without_bucket_id(self):
        payload = self._authorization_payload()
        payload["apiInfo"]["storageApi"]["allowed"]["buckets"][0]["id"] = ""
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "not restricted to the expected bucket"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
                run.assert_not_called()

    def test_probe_rejects_a_key_not_restricted_to_the_expected_bucket(self):
        payload = self._authorization_payload(bucket_name="another-bucket")
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "not restricted to the expected bucket"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
                run.assert_not_called()

    def test_probe_allows_share_files_only_as_a_scoped_readonly_exception(self):
        payload = self._authorization_payload(capabilities=["listFiles", "readFiles", "shareFiles"])
        allowed = payload["apiInfo"]["storageApi"]["allowed"]
        capabilities, prefix = probe_b2_restore_key._validate_allowed_scope(allowed, self.source["B2_BUCKET_NAME"])
        self.assertEqual(capabilities, ("listFiles", "readFiles", "shareFiles"))
        self.assertEqual(prefix, "postgres/daily/")

    def test_probe_still_rejects_other_extra_capabilities_when_share_files_is_present(self):
        for capability in ("readBucketEncryption", "readBucketRetentions", "listAllBucketNames", "bypassGovernance", "writeFiles", "deleteFiles"):
            payload = self._authorization_payload(capabilities=["listFiles", "readFiles", "shareFiles", capability])
            allowed = payload["apiInfo"]["storageApi"]["allowed"]
            with self.subTest(capability=capability):
                with self.assertRaises(probe_b2_restore_key.ProbeError):
                    probe_b2_restore_key._validate_allowed_scope(allowed, self.source["B2_BUCKET_NAME"])

    def test_probe_requires_exact_daily_prefix_and_exactly_two_capabilities(self):
        for prefix, capabilities in (
            (None, ["listFiles", "readFiles"]),
            ("postgres/", ["listFiles", "readFiles"]),
            ("postgres/daily/", ["listFiles", "readFiles", "readBucketEncryption"]),
        ):
            with self.subTest(prefix=prefix, capabilities=capabilities):
                payload = self._authorization_payload(name_prefix=prefix, capabilities=capabilities)
                allowed = payload["apiInfo"]["storageApi"]["allowed"]
                with self.assertRaises(probe_b2_restore_key.ProbeError):
                    probe_b2_restore_key._validate_allowed_scope(allowed, self.source["B2_BUCKET_NAME"])

    def test_probe_rejects_incompatible_file_name_prefix(self):
        payload = self._authorization_payload(name_prefix="other-prefix/")
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "exact postgres/daily/ prefix"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
                run.assert_not_called()

    def test_probe_rejects_missing_list_or_read_capabilities(self):
        payload = self._authorization_payload(capabilities=["readFiles"])
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "listFiles and readFiles"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)
                run.assert_not_called()

    def test_probe_fails_closed_when_latest_archive_has_no_receipt(self):
        inventory = [
            {"Name": "binance_publisher_production-20261223T143145Z.dump.age", "Size": 1024, "IsDir": False},
            {"Name": "backup-rpo-manifest.json", "Size": 2048, "IsDir": False},
        ]
        payload = self._authorization_payload()
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(inventory))):
                with self.assertRaisesRegex(ValueError, "latest backup receipt is missing"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)

    def test_probe_requires_restore_credentials_and_bucket(self):
        for key in ("B2_BUCKET_NAME", "B2_RESTORE_APPLICATION_KEY_ID", "B2_RESTORE_APPLICATION_KEY"):
            source = dict(self.source)
            source[key] = ""
            with self.subTest(key=key):
                with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen") as urlopen:
                    with self.assertRaisesRegex(ValueError, "dedicated read/list-only B2 restore credentials"):
                        probe_b2_restore_key.probe_b2_readonly_key(source)
                    urlopen.assert_not_called()

    def test_probe_rejects_invalid_inventory_json(self):
        payload = self._authorization_payload()
        with mock.patch.object(probe_b2_restore_key.urllib.request, "urlopen", return_value=self._urlopen_context(payload)):
            with mock.patch.object(subprocess, "run", return_value=SimpleNamespace(stdout="not-json")):
                with self.assertRaisesRegex(ValueError, "inventory is invalid JSON"):
                    probe_b2_restore_key.probe_b2_readonly_key(self.source)


if __name__ == "__main__":
    unittest.main()
