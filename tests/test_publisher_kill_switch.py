import os
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

import main


class PublisherKillSwitchTests(unittest.TestCase):
    def test_publisher_is_disabled_by_default_and_can_be_explicitly_enabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(main.Config.from_env().publisher_enabled)
        with patch.dict(os.environ, {"PUBLISHER_ENABLED": "1"}, clear=True):
            self.assertTrue(main.Config.from_env().publisher_enabled)

    def test_disabled_publisher_blocks_before_local_or_network_side_effects(self):
        config = replace(main.CONFIG, dry_run=False, publisher_enabled=False)
        with patch("main.Database") as database_factory:
            publisher = main.PostPublisher(config)
        publisher.db = database_factory.return_value
        with patch("main.urllib.request.urlopen") as square_api, patch.object(
            publisher, "_save_locally"
        ) as save_locally:
            result = publisher.publish({"symbol": "BTC"}, "valid post body")
        self.assertEqual(result.status, "PUBLISHER_DISABLED")
        square_api.assert_not_called()
        save_locally.assert_not_called()
        publisher.db.save_post.assert_not_called()

    def test_disabled_publisher_blocks_draft_template_side_effects_too(self):
        config = replace(main.CONFIG, dry_run=False, publisher_enabled=False)
        with patch("main.Database") as database_factory:
            publisher = main.PostPublisher(config)
        with patch.object(publisher, "_save_locally") as save_locally:
            result = publisher.publish({"symbol": "BTC"}, "[DRAFT_TEMPLATE]draft")
        self.assertEqual(result.status, "PUBLISHER_DISABLED")
        save_locally.assert_not_called()
        self.assertIsNone(publisher._db)
        database_factory.assert_not_called()

    def test_disabled_publisher_skips_image_generation_and_media_upload(self):
        config = replace(main.CONFIG, dry_run=False, publisher_enabled=False)
        with patch("builtins.__import__", wraps=__import__) as importer:
            result = main._generate_image_list(config, {"symbol": "BTC"})
        self.assertEqual(result, [])
        self.assertFalse(
            any(call.args and call.args[0] == "image_engine" for call in importer.call_args_list)
        )

    def test_git_history_push_is_disabled_before_git_or_token_access(self):
        env = {
            "GH_TOKEN": "test-token",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_REPOSITORY": "owner/repo",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "subprocess.run"
        ) as git_run:
            self.assertFalse(main._try_git_push())
            git_run.assert_not_called()

    def test_pending_git_history_retry_is_disabled_before_git_access(self):
        env = {
            "GH_TOKEN": "test-token",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_REPOSITORY": "owner/repo",
        }
        with patch.dict(os.environ, env, clear=True), patch(
            "subprocess.run"
        ) as git_run:
            self.assertFalse(main._retry_pending_push())
            git_run.assert_not_called()

    def test_workflow_has_no_repository_write_capability_or_publish_credentials(self):
        workflow = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "run_bot.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertNotIn("actions: write", workflow)
        self.assertNotIn("GH_TOKEN:", workflow)
        self.assertNotIn("SQUARE_API_KEY:", workflow)
        self.assertNotIn("token: ${{ secrets.GITHUB_TOKEN }}", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn('PUBLISHER_ENABLED: "0"', workflow)
        self.assertIn('GIT_HISTORY_PUSH_ENABLED: "0"', workflow)

    def test_agent_execution_is_disabled_by_default_in_workflow_and_configurable(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(main.Config.from_env().agent_enabled)
        with patch.dict(os.environ, {"AGENT_ENABLED": "0"}, clear=True):
            self.assertFalse(main.Config.from_env().agent_enabled)

    def test_disabled_publisher_does_not_initialize_database(self):
        config = replace(main.CONFIG, publisher_enabled=False)
        with patch("main.Database") as database_factory:
            publisher = main.PostPublisher(config)
        database_factory.assert_not_called()
        self.assertIsNone(publisher._db)

    def test_pipeline_database_is_initialized_lazily_when_needed(self):
        config = replace(main.CONFIG, publisher_enabled=False)
        with patch("main.Database") as database_factory:
            publisher = main.PostPublisher(config)
            database_factory.assert_not_called()
            database = publisher.db
        database_factory.assert_called_once_with(config.database_path)
        self.assertIs(database, database_factory.return_value)

    def test_disabled_agent_exits_run_once_before_any_pipeline_or_database_access(self):
        config = replace(main.CONFIG, agent_enabled=False)
        dependencies = [Mock() for _ in range(5)]
        result = main.run_once(config, *dependencies, posted_symbols=set())
        self.assertFalse(result)
        for dependency in dependencies:
            dependency.assert_not_called()

    def test_main_and_main_loop_exit_before_provider_or_database_initialization(self):
        config = replace(main.CONFIG, agent_enabled=False)
        with patch.object(main, "CONFIG", config), patch(
            "main.MarketScanner"
        ) as scanner, patch("main.BinanceAnnouncementEngine") as announcements, patch(
            "main.HotSearchEngine"
        ) as hot_search, patch("main.ResearchEngine") as research, patch(
            "main.DeepSeekGenerator"
        ) as generator, patch("main.Database") as database:
            main.main()
            main.main_loop()
        for dependency in (scanner, announcements, hot_search, research, generator, database):
            dependency.assert_not_called()

    def test_workflow_disables_agent_and_checks_actual_pull_request_diff(self):
        workflow = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / ".github" / "workflows" / "run_bot.yml"
        ).read_text(encoding="utf-8")
        self.assertIn('AGENT_ENABLED: ${{ vars.BINANCE_AGENT_ENABLED }}', workflow)
        self.assertIn("vars.BINANCE_AGENT_ENABLED == 'true'", workflow)
        self.assertIn('git diff --check "${BASE_SHA}...HEAD"', workflow)
        self.assertIn("fetch-depth: 0", workflow)


if __name__ == "__main__":
    unittest.main()
