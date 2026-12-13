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

    def test_probe_source_is_pinned_to_reviewed_pr96_commit(self):
        self.assertIn("4a349a8bf7fa1b9649b6952a240e8197c3995bd1", self.text)

    def test_secret_is_masked_and_passed_via_a_private_header_file(self):
        self.assertIn("openssl rand -hex 32", self.text)
        self.assertIn("::add-mask::", self.text)
        self.assertIn("wrangler secret put STAGING_PROBE_KEY", self.text)
        self.assertIn('--header "@$RUNNER_TEMP/staging-probe-header"', self.text)
        self.assertNotIn('echo "$probe_key"', self.text)

    def test_only_staging_worker_is_targeted_and_response_is_verified(self):
        self.assertIn("wrangler.staging.toml", self.text)
        self.assertIn("binance-backup-fallback-scheduler-staging.shehrozjavedjaved542.workers.dev/__staging/lock-contention", self.text)
        self.assertIn("(.claim_statuses | sort) == [204, 409]", self.text)
        self.assertIn("released", self.text)
        self.assertNotIn("binance-backup-fallback-scheduler.workers.dev", self.text)

    def test_cloudflare_credentials_are_scoped_to_the_manual_job(self):
        self.assertIn("CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_STAGING_WORKER_EDIT_TOKEN }}", self.text)
        self.assertIn("CLOUDFLARE_STAGING_WORKER_EDIT_TOKEN", self.text)
        self.assertNotIn("secrets.CLOUDFLARE_API_TOKEN", self.text)
        self.assertIn("vars.CLOUDFLARE_ACCOUNT_ID", self.text)
        self.assertIn("permissions:", self.text)
        self.assertIn("contents: read", self.text)


if __name__ == "__main__":
    unittest.main()
