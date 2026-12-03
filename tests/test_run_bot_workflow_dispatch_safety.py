"""Static safety checks for the scheduled/manual Binance Square workflow."""
from pathlib import Path
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "run_bot.yml"


class RunBotWorkflowDispatchSafetyTests(unittest.TestCase):
    def test_manual_dispatch_rejects_non_default_branch_before_checkout_or_secrets(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        guard = source.index("name: Guard manual dispatch to default branch")
        checkout = source.index("name: Checkout repository")
        secret = source.index("DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}")
        block = source[guard:checkout]
        self.assertLess(guard, checkout)
        self.assertLess(checkout, secret)
        self.assertIn("GITHUB_EVENT_NAME", block)
        self.assertIn("GITHUB_REF", block)
        self.assertIn("DEFAULT_BRANCH", block)
        self.assertIn('"$GITHUB_EVENT_NAME" = "workflow_dispatch"', block)
        self.assertIn('"refs/heads/$DEFAULT_BRANCH"', block)
        self.assertIn("exit 2", block)


if __name__ == "__main__":
    unittest.main()
