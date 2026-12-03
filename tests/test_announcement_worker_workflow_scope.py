"""Safety checks for the optional CMS worker workflow on integration branches."""
from pathlib import Path
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "announcement-worker-tests.yml"


class AnnouncementWorkerWorkflowScopeTests(unittest.TestCase):
    def test_worker_job_only_runs_when_worker_package_is_present(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("name: Verify announcement worker package exists", source)
        self.assertIn("id: worker_package", source)
        self.assertIn("if: steps.worker_package.outputs.present == 'true'", source)
        self.assertIn("[ -f announcement-worker/package-lock.json ]", source)
        self.assertIn("[ -f announcement-worker/package.json ]", source)

    def test_worker_job_uses_lockfile_install_and_isolated_tests(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("npm ci", source)
        self.assertIn("npm test", source)
        self.assertNotIn("npm install", source)

    def test_workflow_remains_triggered_by_worker_changes_and_manual_dispatch(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("announcement-worker/**", source)
        self.assertIn("workflow_dispatch:", source)
        self.assertIn("pull_request:", source)
        self.assertIn("push:", source)


if __name__ == "__main__":
    unittest.main()
