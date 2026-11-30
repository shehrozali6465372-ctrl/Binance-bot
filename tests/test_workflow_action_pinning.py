"""Require third-party GitHub Actions to use reviewed immutable commit SHAs."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
EXPECTED_ACTIONS = {
    "actions/checkout": {
        "v4": "11d5960a326750d5838078e36cf38b85af677262",
    },
    "actions/setup-python": {
        "v5": "a26af69be951a213d495a4c3e4e4022e16d87065",
    },
    "actions/setup-node": {
        "v4": "49933ea5288caeca8642d1e84afbd3f7d6820020",
    },
}


class WorkflowActionPinningTests(unittest.TestCase):
    def test_all_external_actions_are_pinned_to_verified_full_commit_shas(self):
        references = []
        for workflow in sorted(WORKFLOWS.glob("*.yml")):
            text = workflow.read_text(encoding="utf-8")
            for line_number, line in enumerate(text.splitlines(), 1):
                match = re.search(r"^\s*uses:\s*([^\s#]+)", line)
                if match:
                    references.append((workflow.name, line_number, match.group(1)))

        self.assertTrue(references, "expected workflows to contain external action references")
        problems = []
        for filename, line_number, reference in references:
            action, separator, revision = reference.partition("@")
            if not separator:
                problems.append(f"{filename}:{line_number}: missing immutable revision: {reference}")
                continue
            expected = EXPECTED_ACTIONS.get(action, {})
            if not re.fullmatch(r"[0-9a-f]{40}", revision):
                problems.append(f"{filename}:{line_number}: revision is not a full lowercase SHA: {reference}")
            elif revision not in expected.values():
                problems.append(f"{filename}:{line_number}: SHA is not in the reviewed allowlist: {reference}")
            if expected and revision not in expected.values():
                problems.append(f"{filename}:{line_number}: unreviewed {action} revision")

        self.assertEqual(problems, [], "\n".join(problems))

    def test_action_pins_keep_human_readable_upstream_version_comments(self):
        for workflow in sorted(WORKFLOWS.glob("*.yml")):
            for line_number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"^\s*uses:\s*actions/(checkout|setup-python|setup-node)@", line):
                    self.assertRegex(
                        line,
                        r"\s+#\s+v[0-9]+(?:\.[0-9]+(?:\.[0-9]+)?)?\s*$",
                        f"{workflow.name}:{line_number} should document its upstream version",
                    )


if __name__ == "__main__":
    unittest.main()
