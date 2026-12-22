"""Owner-only manual backup restore gates must not depend on Codex or a second reviewer."""

import json
import os
from pathlib import Path
import subprocess
import unittest


WORKFLOWS = (
    ".github/workflows/manual-disposable-database-restore.yml",
    ".github/workflows/manual-verify-age-identity.yml",
    ".github/workflows/disposable-db-connection-acceptance.yml",
)


class BackupRestoreOwnerGateTests(unittest.TestCase):
    def test_manual_backup_workflows_use_owner_only_dispatch_and_no_required_reviewer(self):
        for path in WORKFLOWS:
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                self.assertIn("workflow_dispatch:", workflow)
                self.assertIn('if [[ "$GITHUB_EVENT_NAME" != "workflow_dispatch" ]]; then', workflow)
                self.assertIn("REPOSITORY_OWNER: ${{ github.repository_owner }}", workflow)
                self.assertIn('"${GITHUB_ACTOR,,}" != "${REPOSITORY_OWNER,,}"', workflow)
                self.assertIn('"${TRIGGERING_ACTOR,,}" != "${REPOSITORY_OWNER,,}"', workflow)
                self.assertNotIn("BACKUP_RESTORE_EXPECTED_REVIEWER", workflow)
                self.assertNotIn("prevent_self_review", workflow)
                self.assertIn("can_admins_bypass == false", workflow)
                self.assertIn('.branch_policies[0].name == "main"', workflow)
                self.assertIn('select(.type == "required_reviewers")', workflow)

    def test_owner_dispatch_guard_accepts_only_repository_owner_case_insensitively(self):
        for path in WORKFLOWS:
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                guard_start = workflow.index('if [[ -z "${REPOSITORY_OWNER//[[:space:]]/}" || "${GITHUB_ACTOR,,}" != "${REPOSITORY_OWNER,,}" || "${TRIGGERING_ACTOR,,}" != "${REPOSITORY_OWNER,,}" ]]; then')
                guard_end = workflow.index("fi", guard_start) + 2
                guard = "set -euo pipefail\n" + workflow[guard_start:guard_end]

                def run(actor, owner):
                    env = os.environ.copy()
                    env["GITHUB_ACTOR"] = actor
                    env["REPOSITORY_OWNER"] = owner
                    env["TRIGGERING_ACTOR"] = actor
                    return subprocess.run(["bash", "-c", guard], env=env, text=True, capture_output=True)

                self.assertEqual(run("ShehrozAli6465372-ctrl", "shehrozali6465372-ctrl").returncode, 0)
                self.assertNotEqual(run("another-user", "shehrozali6465372-ctrl").returncode, 0)
                self.assertNotEqual(run("", "shehrozali6465372-ctrl").returncode, 0)
                env = os.environ.copy()
                env.update({"GITHUB_ACTOR": "shehrozali6465372-ctrl", "REPOSITORY_OWNER": "shehrozali6465372-ctrl", "TRIGGERING_ACTOR": "another-user"})
                self.assertNotEqual(subprocess.run(["bash", "-c", guard], env=env, text=True, capture_output=True).returncode, 0)

    def test_environment_predicate_rejects_any_required_reviewer_and_admin_bypass(self):
        for path in WORKFLOWS:
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                command_start = workflow.index("jq -e")
                predicate_start = workflow.index("'", command_start) + 1
                predicate_end = workflow.index("' <<< \"$environment_json\"", predicate_start)
                predicate = workflow[predicate_start:predicate_end]

                def evaluate(payload):
                    return subprocess.run(
                        ["jq", "-e", predicate], input=json.dumps(payload), text=True, capture_output=True
                    )

                valid = {
                    "can_admins_bypass": False,
                    "protection_rules": [{"type": "branch_policy"}],
                    "deployment_branch_policy": {"custom_branch_policies": True, "protected_branches": False},
                }
                self.assertEqual(evaluate(valid).returncode, 0)
                with_reviewer = json.loads(json.dumps(valid))
                with_reviewer["protection_rules"].append({"type": "required_reviewers"})
                self.assertNotEqual(evaluate(with_reviewer).returncode, 0)
                bypass = json.loads(json.dumps(valid))
                bypass["can_admins_bypass"] = True
                self.assertNotEqual(evaluate(bypass).returncode, 0)
                unrestricted = json.loads(json.dumps(valid))
                unrestricted["deployment_branch_policy"]["custom_branch_policies"] = False
                self.assertNotEqual(evaluate(unrestricted).returncode, 0)

    def test_environment_branch_policy_remains_exactly_main_only(self):
        for path in WORKFLOWS:
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                commands = workflow.split("jq -e '")
                self.assertEqual(len(commands), 3)
                predicate = commands[2].split("' <<< \"$policies\"", 1)[0]

                def evaluate(payload):
                    return subprocess.run(
                        ["jq", "-e", predicate], input=json.dumps(payload), text=True, capture_output=True
                    )

                valid = {"total_count": 1, "branch_policies": [{"name": "main", "type": "branch"}]}
                self.assertEqual(evaluate(valid).returncode, 0)
                extra = json.loads(json.dumps(valid))
                extra["branch_policies"].append({"name": "release/*", "type": "branch"})
                self.assertNotEqual(evaluate(extra).returncode, 0)
                self.assertNotEqual(evaluate({"total_count": 0, "branch_policies": []}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
