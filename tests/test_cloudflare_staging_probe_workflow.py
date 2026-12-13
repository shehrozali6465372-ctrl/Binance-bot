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

    def test_workflow_does_not_check_out_code_or_mutate_worker(self):
        self.assertEqual(self.text.count("actions/checkout@"), 1)
        self.assertNotIn("actions/setup-node", self.text)
        self.assertNotIn("npm ci", self.text)
        self.assertNotIn("wrangler", self.text.lower())

    def test_existing_staging_secret_is_used_without_cloudflare_mutation(self):
        self.assertIn("secrets.STAGING_PROBE_KEY", self.text)
        self.assertIn('x-staging-probe-key: %s', self.text)
        self.assertIn('STAGING_PROBE_KEY', self.text)
        self.assertNotIn("openssl rand", self.text)
        self.assertNotIn("wrangler secret put", self.text)
        self.assertNotIn("wrangler deploy", self.text)
        self.assertNotIn("CLOUDFLARE_API_TOKEN", self.text)
        self.assertNotIn("CLOUDFLARE_ACCOUNT_ID", self.text)
        self.assertNotIn("echo \"$STAGING_PROBE_KEY\"", self.text)

    def test_only_staging_worker_is_targeted_and_response_is_verified(self):
        self.assertNotIn("wrangler.staging.toml", self.text)
        self.assertIn("binance-backup-fallback-scheduler-staging.shehrozjavedjaved542.workers.dev/__staging/lock-contention", self.text)
        self.assertIn("(.claim_statuses | sort) == [204, 409]", self.text)
        self.assertIn("released", self.text)
        self.assertNotIn("binance-backup-fallback-scheduler.workers.dev", self.text)

    def test_only_github_read_permission_is_granted(self):
        self.assertIn("permissions:", self.text)
        self.assertIn("contents: read", self.text)


if __name__ == "__main__":
    unittest.main()
