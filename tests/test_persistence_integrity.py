import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main


class PersistenceIntegrityFailClosedTests(unittest.TestCase):
    def test_existing_history_read_error_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text('{"symbol":"BTC"}\n', encoding="utf-8")
            original_read_text = Path.read_text

            def fail_history_read(path, *args, **kwargs):
                if path == history:
                    raise PermissionError("history unreadable")
                return original_read_text(path, *args, **kwargs)

            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch.object(
                Path, "read_text", new=fail_history_read
            ):
                self.assertFalse(main._verify_persistence_integrity())

    def test_empty_history_git_timeout_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text("", encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run", side_effect=subprocess.TimeoutExpired("git log", 10)
            ):
                self.assertFalse(main._verify_persistence_integrity())

    def test_missing_history_git_error_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run", side_effect=OSError("git unavailable")
            ):
                self.assertFalse(main._verify_persistence_integrity())

    def test_tracked_empty_history_with_failed_git_show_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text("", encoding="utf-8")
            git_log = subprocess.CompletedProcess(["git", "log"], 0, b"abc123 tracked\n", b"")
            git_show = subprocess.CompletedProcess(["git", "show"], 128, b"", b"bad revision")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run", side_effect=[git_log, git_show]
            ):
                self.assertFalse(main._verify_persistence_integrity())

    def test_missing_tracked_history_with_failed_git_show_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            git_log = subprocess.CompletedProcess(["git", "log"], 0, b"abc123 tracked\n", b"")
            git_show = subprocess.CompletedProcess(["git", "show"], 128, b"", b"bad revision")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run", side_effect=[git_log, git_show]
            ):
                self.assertFalse(main._verify_persistence_integrity())


    def test_missing_untracked_history_initializes_first_run_file(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git", "log"], 0, b"", b""),
            ):
                self.assertTrue(main._verify_persistence_integrity())
            self.assertTrue(history.exists())
            self.assertEqual(history.read_text(encoding="utf-8"), "")

    def test_empty_tracked_history_is_restored_from_git(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text("", encoding="utf-8")
            git_log = subprocess.CompletedProcess(["git", "log"], 0, b"abc123 tracked\n", b"")
            git_show = subprocess.CompletedProcess(["git", "show"], 0, b'{"symbol":"ETH","timestamp":"2026-11-29T00:00:00"}\n', b"")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run", side_effect=[git_log, git_show]
            ):
                self.assertTrue(main._verify_persistence_integrity())
            self.assertEqual(history.read_text(encoding="utf-8"), '{"symbol":"ETH","timestamp":"2026-11-29T00:00:00"}\n')

    def test_git_log_nonzero_exit_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git", "log"], 128, b"", b"fatal"),
            ):
                self.assertFalse(main._verify_persistence_integrity())


    def test_nonempty_history_with_malformed_jsonl_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text('{"symbol":"BTC"}\nnot-json\n', encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)):
                self.assertFalse(main._verify_persistence_integrity())

    def test_nonempty_history_with_invalid_record_fields_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text('{"symbol":"", "timestamp":"not-a-date"}\n', encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)):
                self.assertFalse(main._verify_persistence_integrity())

    def test_history_loader_rejects_corrupt_lines_without_rewriting_file(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            corrupt_content = '{"symbol":"BTC"}\nnot-json\n'
            history.write_text(corrupt_content, encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)):
                with self.assertRaises(ValueError):
                    main._load_post_history()
            self.assertEqual(history.read_text(encoding="utf-8"), corrupt_content)

    def test_history_loader_read_error_raises_without_recreating_file(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text('{"symbol":"BTC", "timestamp":"2026-11-29T00:00:00"}\n', encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)), patch.object(
                Path, "read_text", side_effect=PermissionError("denied")
            ):
                with self.assertRaises(PermissionError):
                    main._load_post_history()
            self.assertTrue(history.exists())
            self.assertGreater(history.stat().st_size, 0)


    def test_valid_history_loads_all_records(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text(
                '{"symbol":"BTC","timestamp":"2026-11-29T00:00:00"}\n'
                '{"symbol":"ETH","timestamp":"2026-11-29T01:00:00"}\n',
                encoding="utf-8",
            )
            with patch.object(main, "_POST_HISTORY_FILE", str(history)):
                loaded = main._load_post_history()
            self.assertEqual(set(loaded), {"BTC", "ETH"})


    def test_run_once_stops_before_scanning_when_history_cannot_be_loaded(self):
        config = main.CONFIG
        scanner = __import__("unittest").mock.Mock()
        announcement_engine = __import__("unittest").mock.Mock()
        research = __import__("unittest").mock.Mock()
        generator = __import__("unittest").mock.Mock()
        publisher = __import__("unittest").mock.Mock()
        with patch("main._get_today_post_count", return_value=0), patch(
            "main._verify_persistence_integrity", return_value=True
        ), patch("main._load_post_history", side_effect=PermissionError("history unreadable")), patch(
            "main._retry_pending_push"
        ) as retry_push:
            result = main.run_once(
                config, scanner, announcement_engine, research, generator,
                publisher, posted_symbols=set()
            )
        self.assertFalse(result)
        scanner.assert_not_called()
        announcement_engine.assert_not_called()
        retry_push.assert_not_called()


    def test_whitespace_only_nonempty_history_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "published_posts.jsonl"
            history.write_text("  \n\t\n", encoding="utf-8")
            with patch.object(main, "_POST_HISTORY_FILE", str(history)):
                self.assertFalse(main._verify_persistence_integrity())


if __name__ == "__main__":
    unittest.main()
