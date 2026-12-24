from pathlib import Path
import re
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "cloudflare-staging-do-contention-probe.yml"


class CloudflareStagingProbeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8") if WORKFLOW.exists() else ""

    def test_probe_is_manual_only_and_requires_main_branch_confirmation(self):
        self.assertIn("workflow_dispatch:", self.text)
        self.assertIn("confirm_staging_only:", self.text)
        self.assertIn("if: github.ref == 'refs/heads/main' && inputs.confirm_staging_only", self.text)
        self.assertNotRegex(self.text, re.compile(r"(?m)^\s+(pull_request|pull_request_target|push):"))

    def test_workflow_checks_out_code_and_installs_pinned_wrangler(self):
        self.assertEqual(self.text.count("actions/checkout@"), 1)
        self.assertIn("actions/setup-node@", self.text)
        self.assertIn('node-version: "22.19.0"', self.text)
        self.assertIn("npm ci", self.text)
        self.assertIn("persist-credentials: false", self.text)

    def test_existing_probe_key_is_synchronized_without_printing_or_generating_it(self):
        self.assertIn("secrets.STAGING_PROBE_KEY", self.text)
        self.assertIn("secrets.CLOUDFLARE_STAGING_WORKER_EDIT_TOKEN", self.text)
        self.assertIn('x-staging-probe-key: %s', self.text)
        self.assertIn("printf '%s' \"$STAGING_PROBE_KEY\" | npx wrangler secret put STAGING_PROBE_KEY", self.text)
        self.assertIn("set +x", self.text)
        self.assertIn("unset STAGING_PROBE_KEY CLOUDFLARE_API_TOKEN", self.text)
        self.assertNotIn("openssl rand", self.text)
        self.assertNotIn("echo \"$STAGING_PROBE_KEY\"", self.text)
        self.assertNotIn("CLOUDFLARE_ACCOUNT_ID", self.text)

    def test_secret_sync_and_probe_are_limited_to_staging_worker(self):
        self.assertIn("--name binance-backup-fallback-scheduler-staging", self.text)
        self.assertIn("--config wrangler.staging.toml", self.text)
        self.assertIn("binance-backup-fallback-scheduler-staging.shehrozjavedjaved542.workers.dev/__staging/lock-contention", self.text)
        self.assertIn("(.claim_statuses | sort) == [204, 409]", self.text)
        self.assertIn("released", self.text)
        self.assertNotIn("wrangler deploy", self.text)
        self.assertIn("for attempt in 1 2 3 4 5 6; do", self.text)
        self.assertIn('if [[ "$http_status" == "200" ]]; then break; fi', self.text)
        self.assertIn('if [[ "$http_status" != "404" ]]; then', self.text)
        self.assertIn('sleep 10', self.text)
        self.assertNotIn("binance-backup-fallback-scheduler.workers.dev", self.text)

    def test_only_github_read_permission_is_granted(self):
        self.assertIn("permissions:", self.text)
        self.assertIn("contents: read", self.text)


if __name__ == "__main__":
    unittest.main()
