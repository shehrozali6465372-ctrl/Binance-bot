import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from layer1.publication_projection_recovery import (
    recover_postgres_publication_projections, recover_sqlite_publication_projections,
)


class PublicationProjectionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY, created_at TEXT, coin_symbol TEXT,
                content TEXT NOT NULL, metadata TEXT
            );
            CREATE TABLE post_analytics (
                id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER,
                coin_symbol TEXT NOT NULL, created_at TEXT NOT NULL,
                catalyst_type TEXT, narrative TEXT, hook_style TEXT,
                trade_setup_style TEXT, decision_reason TEXT, word_count INTEGER,
                hashtags TEXT, square_post_link TEXT, remote_post_id TEXT
            );
        """)
        self.connection.execute(
            "INSERT INTO posts VALUES (1,?,?,?,?,?)".replace(",?,?,?,?,?", ",?,?,?,?"),
            ("2026-11-28T10:00:00+00:00", "BTC", "BTC market outlook #BTC",
             json.dumps({"remote_post_id": "remote-btc", "share_link": "https://square.example/p/remote-btc",
                         "publication_status": "PUBLISHED_CONFIRMED", "catalyst": "market_move"})),
        )
        self.connection.commit()
        self.tmp = tempfile.TemporaryDirectory()
        self.history = Path(self.tmp.name) / "published_posts.jsonl"

    def tearDown(self):
        self.connection.close()
        self.tmp.cleanup()

    def test_postgres_recovery_dry_run_reports_legacy_link_conflict_without_writes(self):
        class Cursor(list):
            def fetchall(self): return list(self)
            def fetchone(self): return self[0] if self else None

        class Transaction:
            def __enter__(self): return self
            def __exit__(self, exc_type, exc, tb): return False

        class FakePostgres:
            def __init__(self):
                self.analytics = []
                self.queries = []
            def transaction(self): return Transaction()
            def execute(self, query, params=None):
                self.queries.append((query, params))
                if "information_schema.columns" in query:
                    columns = {
                        "posts": ("id", "created_at", "coin_symbol", "content", "metadata"),
                        "post_analytics": ("id", "post_id", "coin_symbol", "created_at", "remote_post_id",
                            "catalyst_type", "narrative", "hook_style", "trade_setup_style", "decision_reason",
                            "word_count", "hashtags", "square_post_link"),
                    }
                    return Cursor([{"table_name": table, "column_name": column}
                        for table, values in columns.items() for column in values])
                if "FROM posts ORDER BY id" in query:
                    return Cursor([{"id": 11, "created_at": "2026-11-28T10:00:00+00:00", "coin_symbol": "ETH",
                        "content": "ETH outlook #ETH", "metadata": {"remote_post_id": "pg-eth",
                        "publication_status": "PUBLISHED_CONFIRMED", "share_link": "https://square.example/pg-eth"}}])
                if "GROUP BY remote_post_id" in query:
                    return Cursor([])
                if "COUNT(*) AS count" in query:
                    if params:
                        return Cursor([{"count": sum(row["remote_post_id"] == params[0] for row in self.analytics)}])
                    return Cursor([{"count": 1}])
                if "INSERT INTO post_analytics" in query:
                    self.analytics.append({"remote_post_id": params[-1], "post_id": params[0]})
                    return Cursor([])
                if "LOCK TABLE post_analytics" in query:
                    return Cursor([])
                raise AssertionError("unexpected PostgreSQL recovery query: " + query)

        connection = FakePostgres()
        legacy = {"symbol": "ETH", "timestamp": "2026-11-28T10:00:00+00:00",
                  "link": "https://square.example/pg-eth"}
        self.history.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        original_history = self.history.read_bytes()
        report = recover_postgres_publication_projections(
            connection, history_path=self.history, apply=False,
        )
        self.assertEqual(report["mode"], "DRY_RUN")
        self.assertEqual(report["summary"]["analytics_pending"], 1)
        self.assertEqual(report["summary"]["jsonl_pending"], 0)
        self.assertEqual(report["summary"]["jsonl_conflicts"], 1)
        self.assertEqual(report["summary"]["legacy_jsonl_rows_without_remote_id"], 1)
        self.assertEqual(report["summary"]["analytics_rebuilt"], 0)
        self.assertEqual(report["summary"]["jsonl_appended"], 0)
        self.assertEqual(connection.analytics, [])
        self.assertEqual(self.history.read_bytes(), original_history)
        self.assertFalse(any("LOCK TABLE post_analytics" in query for query, _ in connection.queries))

    def test_postgres_apply_rebuilds_missing_projections_and_is_idempotent(self):
        from types import SimpleNamespace
        from psycopg.pq import TransactionStatus

        class Cursor(list):
            def fetchall(self): return list(self)
            def fetchone(self): return self[0] if self else None

        class Transaction:
            def __init__(self, connection): self.connection = connection
            def __enter__(self):
                self.connection.info.transaction_status = TransactionStatus.INTRANS
                return self
            def __exit__(self, exc_type, exc, tb):
                self.connection.info.transaction_status = TransactionStatus.IDLE
                return False

        class FakePostgres:
            def __init__(self):
                self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
                self.posts = [{
                    "id": 11, "created_at": "2026-11-28T10:00:00+00:00",
                    "coin_symbol": "ETH", "content": "ETH outlook #ETH",
                    "metadata": {"remote_post_id": "pg-eth", "publication_status": "PUBLISHED_CONFIRMED",
                                 "share_link": "https://square.example/pg-eth", "catalyst": "market_move"},
                }]
                self.analytics = []
                self.queries = []
            def transaction(self): return Transaction(self)
            def execute(self, query, params=None):
                self.queries.append((query, params))
                if "information_schema.columns" in query:
                    columns = {
                        "posts": ("id", "created_at", "coin_symbol", "content", "metadata"),
                        "post_analytics": ("id", "post_id", "coin_symbol", "created_at", "remote_post_id",
                            "catalyst_type", "narrative", "hook_style", "trade_setup_style", "decision_reason",
                            "word_count", "hashtags", "square_post_link"),
                    }
                    return Cursor([{"table_name": table, "column_name": column}
                        for table, values in columns.items() for column in values])
                if "LOCK TABLE posts IN SHARE MODE" in query or "LOCK TABLE post_analytics IN SHARE ROW EXCLUSIVE MODE" in query:
                    return Cursor([])
                if "FROM posts ORDER BY id" in query:
                    return Cursor(self.posts)
                if "GROUP BY remote_post_id" in query:
                    counts = {}
                    for row in self.analytics:
                        counts[row["remote_post_id"]] = counts.get(row["remote_post_id"], 0) + 1
                    return Cursor([{"remote_post_id": key, "count": value} for key, value in counts.items()])
                if "COUNT(*) AS count FROM posts" in query:
                    return Cursor([{"count": len(self.posts)}])
                if "INSERT INTO post_analytics" in query:
                    self.analytics.append({"post_id": params[0], "remote_post_id": params[-1],
                                           "coin_symbol": params[1], "square_post_link": params[-2]})
                    return Cursor([])
                raise AssertionError("unexpected PostgreSQL recovery query: " + query)

        connection = FakePostgres()
        first = recover_postgres_publication_projections(
            connection, history_path=self.history, apply=True,
        )
        self.assertEqual(first["mode"], "APPLIED")
        self.assertEqual(first["summary"]["analytics_rebuilt"], 1)
        self.assertEqual(first["summary"]["jsonl_appended"], 1)
        self.assertEqual(len(connection.analytics), 1)
        self.assertTrue(any("LOCK TABLE posts IN SHARE MODE" in query for query, _ in connection.queries))
        self.assertTrue(any("LOCK TABLE post_analytics IN SHARE ROW EXCLUSIVE MODE" in query for query, _ in connection.queries))
        record = json.loads(self.history.read_text(encoding="utf-8").strip())
        self.assertEqual(record["remote_post_id"], "pg-eth")

        second = recover_postgres_publication_projections(
            connection, history_path=self.history, apply=True,
        )
        self.assertEqual(second["summary"]["analytics_rebuilt"], 0)
        self.assertEqual(second["summary"]["jsonl_appended"], 0)
        self.assertEqual(len(connection.analytics), 1)
        self.assertEqual(len(self.history.read_text(encoding="utf-8").splitlines()), 1)

    def test_postgres_apply_refuses_connection_with_active_transaction(self):
        from types import SimpleNamespace
        from psycopg.pq import TransactionStatus

        class NoQueryConnection:
            info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS)
            def __init__(self): self.queries = 0
            def execute(self, query, params=None):
                self.queries += 1
                raise AssertionError("active transaction must be rejected before SQL")
            def transaction(self):
                raise AssertionError("active transaction must be rejected before nested transaction")

        connection = NoQueryConnection()
        with self.assertRaisesRegex(ValueError, "no active transaction"):
            recover_postgres_publication_projections(
                connection, history_path=self.history, apply=True,
            )
        self.assertEqual(connection.queries, 0)
        self.assertFalse(self.history.exists())

    def test_recovery_rebuilds_only_missing_secondary_projections_from_posts(self):
        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )
        self.assertEqual(report["summary"]["analytics_rebuilt"], 1)
        self.assertEqual(report["summary"]["jsonl_appended"], 1)
        analytics = self.connection.execute(
            "SELECT post_id,coin_symbol,remote_post_id,square_post_link FROM post_analytics"
        ).fetchone()
        self.assertEqual(tuple(analytics), (1, "BTC", "remote-btc", "https://square.example/p/remote-btc"))
        record = json.loads(self.history.read_text(encoding="utf-8").strip())
        self.assertEqual(record["remote_post_id"], "remote-btc")
        self.assertEqual(record["symbol"], "BTC")

    def test_recovery_is_idempotent_and_does_not_duplicate_existing_projections(self):
        recover_sqlite_publication_projections(self.connection, history_path=self.history, apply=True)
        second = recover_sqlite_publication_projections(self.connection, history_path=self.history, apply=True)
        self.assertEqual(second["summary"]["analytics_rebuilt"], 0)
        self.assertEqual(second["summary"]["jsonl_appended"], 0)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM post_analytics").fetchone()[0], 1)
        self.assertEqual(len(self.history.read_text(encoding="utf-8").splitlines()), 1)

    def test_duplicate_secondary_projections_are_reported_and_never_rewritten(self):
        self.connection.executemany(
            "INSERT INTO post_analytics(post_id,coin_symbol,created_at,remote_post_id) VALUES (?,?,?,?)",
            [(1, "BTC", "2026-11-28T10:00:00+00:00", "remote-btc"),
             (1, "BTC", "2026-11-28T10:00:01+00:00", "remote-btc")],
        )
        self.history.write_text(
            json.dumps({"remote_post_id": "remote-btc"}) + "\n"
            + json.dumps({"remote_post_id": "remote-btc"}) + "\n",
            encoding="utf-8",
        )
        self.connection.commit()
        before = self.connection.total_changes
        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )
        self.assertEqual(report["summary"]["analytics_conflicts"], 1)
        self.assertEqual(report["summary"]["jsonl_conflicts"], 1)
        self.assertEqual(self.connection.total_changes, before)
        self.assertEqual(len(self.history.read_text(encoding="utf-8").splitlines()), 2)

    def test_legacy_jsonl_record_with_same_share_link_blocks_duplicate_append(self):
        legacy = {
            "symbol": "BTC", "timestamp": "2026-11-28T10:00:00+00:00",
            "catalyst": "market_move", "link": "https://square.example/p/remote-btc",
        }
        self.history.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        before = self.history.read_bytes()

        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )

        self.assertEqual(report["summary"]["jsonl_conflicts"], 1)
        self.assertEqual(report["summary"]["jsonl_appended"], 0)
        self.assertEqual(self.history.read_bytes(), before)

    def test_dry_run_never_changes_database_or_history(self):
        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=False,
        )
        self.assertEqual(report["summary"]["analytics_pending"], 1)
        self.assertEqual(report["summary"]["jsonl_pending"], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM post_analytics").fetchone()[0], 0)
        self.assertFalse(self.history.exists())

    def test_duplicate_canonical_remote_identity_blocks_all_repair_for_that_id(self):
        self.connection.execute(
            "INSERT INTO posts VALUES (2,?,?,?,?,?)".replace(",?,?,?,?,?", ",?,?,?,?"),
            ("2026-11-28T11:00:00+00:00", "BTC", "Duplicate BTC record",
             json.dumps({"remote_post_id": "remote-btc", "publication_status": "PUBLISHED_CONFIRMED"})),
        )
        self.connection.commit()
        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )
        self.assertEqual(report["summary"]["analytics_conflicts"], 2)
        self.assertEqual(report["summary"]["jsonl_conflicts"], 2)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM post_analytics").fetchone()[0], 0)
        self.assertFalse(self.history.exists())

    def test_recovery_refuses_to_append_history_to_the_database_file(self):
        database_path = Path(self.tmp.name) / "posts.db"
        disk = sqlite3.connect(database_path)
        disk.row_factory = sqlite3.Row
        disk.executescript("""
            CREATE TABLE posts(id INTEGER PRIMARY KEY, created_at TEXT, coin_symbol TEXT, content TEXT, metadata TEXT);
            CREATE TABLE post_analytics(id INTEGER PRIMARY KEY, post_id INTEGER, coin_symbol TEXT, created_at TEXT,
                catalyst_type TEXT, narrative TEXT, hook_style TEXT, trade_setup_style TEXT, decision_reason TEXT,
                word_count INTEGER, hashtags TEXT, square_post_link TEXT, remote_post_id TEXT);
            INSERT INTO posts VALUES (1,'2026-11-28T10:00:00+00:00','BTC','content',
                '{"remote_post_id":"remote-btc","publication_status":"PUBLISHED_CONFIRMED"}');
        """)
        disk.commit()
        original_size = database_path.stat().st_size
        try:
            with self.assertRaisesRegex(ValueError, "must not be the SQLite database"):
                recover_sqlite_publication_projections(disk, history_path=database_path, apply=True)
            self.assertEqual(database_path.stat().st_size, original_size)
        finally:
            disk.close()

    def test_active_database_transaction_is_rejected_before_any_projection_write(self):
        self.connection.execute("INSERT INTO posts(id,coin_symbol,content,metadata) VALUES (3,'SOL','x','{}')")
        with self.assertRaisesRegex(ValueError, "no active transaction"):
            recover_sqlite_publication_projections(
                self.connection, history_path=self.history, apply=True,
            )
        self.connection.rollback()
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM post_analytics").fetchone()[0], 0)
        self.assertFalse(self.history.exists())

    def test_posts_without_valid_remote_identity_are_not_projected(self):
        self.connection.execute(
            "INSERT INTO posts VALUES (2,?,?,?,?,?)".replace(",?,?,?,?,?", ",?,?,?,?"),
            ("2026-11-28T11:00:00+00:00", "ETH", "ETH outlook", json.dumps({"publication_status": "PUBLISHED_CONFIRMED"})),
        )
        self.connection.commit()
        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )
        self.assertEqual(report["summary"]["noncanonical_posts_excluded"], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM post_analytics").fetchone()[0], 1)


    def test_concurrent_recovery_processes_append_one_jsonl_projection(self):
        import os
        import subprocess
        import sys

        database_path = Path(self.tmp.name) / "concurrent-posts.db"
        history_path = Path(self.tmp.name) / "concurrent-published_posts.jsonl"
        disk = sqlite3.connect(database_path)
        disk.executescript("""
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY, created_at TEXT, coin_symbol TEXT,
                content TEXT NOT NULL, metadata TEXT
            );
            CREATE TABLE post_analytics (
                id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER,
                coin_symbol TEXT NOT NULL, created_at TEXT NOT NULL,
                catalyst_type TEXT, narrative TEXT, hook_style TEXT,
                trade_setup_style TEXT, decision_reason TEXT, word_count INTEGER,
                hashtags TEXT, square_post_link TEXT, remote_post_id TEXT
            );
            INSERT INTO posts VALUES (
                1, '2026-11-28T10:00:00+00:00', 'BTC',
                'BTC outlook #BTC',
                '{"remote_post_id":"remote-concurrent","share_link":"https://square.example/remote-concurrent","publication_status":"PUBLISHED_CONFIRMED"}'
            );
        """)
        disk.commit()
        disk.close()

        child = """
import json, sqlite3, sys
from layer1.publication_projection_recovery import recover_sqlite_publication_projections
connection = sqlite3.connect(sys.argv[1], timeout=20)
connection.row_factory = sqlite3.Row
try:
    report = recover_sqlite_publication_projections(
        connection, history_path=sys.argv[2], apply=True,
    )
    print(json.dumps(report["summary"], sort_keys=True))
finally:
    connection.close()
"""
        repo = str(Path(__file__).resolve().parents[1])
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", child, str(database_path), str(history_path)],
                cwd=repo, env=os.environ.copy(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for _ in range(2)
        ]
        outputs = [worker.communicate(timeout=30) for worker in workers]
        self.assertEqual(
            [worker.returncode for worker in workers], [0, 0],
            [output for output in outputs],
        )

        verify = sqlite3.connect(database_path)
        try:
            self.assertEqual(
                verify.execute("SELECT COUNT(*) FROM post_analytics WHERE remote_post_id='remote-concurrent'").fetchone()[0],
                1,
            )
        finally:
            verify.close()
        rows = [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(
            sum(row.get("remote_post_id") == "remote-concurrent" for row in rows),
            1,
        )



    def test_live_writer_and_projection_recovery_share_one_cross_process_lock(self):
        import os
        import subprocess
        import sys

        database_path = Path(self.tmp.name) / "mixed-writers.db"
        history_path = Path(self.tmp.name) / "mixed-writers.jsonl"
        disk = sqlite3.connect(database_path)
        disk.executescript("""
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY, created_at TEXT, coin_symbol TEXT,
                content TEXT NOT NULL, metadata TEXT
            );
            CREATE TABLE post_analytics (
                id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER,
                coin_symbol TEXT NOT NULL, created_at TEXT NOT NULL,
                catalyst_type TEXT, narrative TEXT, hook_style TEXT,
                trade_setup_style TEXT, decision_reason TEXT, word_count INTEGER,
                hashtags TEXT, square_post_link TEXT, remote_post_id TEXT
            );
            INSERT INTO posts VALUES (
                1, '2026-11-28T10:00:00+00:00', 'BTC',
                'BTC mixed writer outlook #BTC',
                '{"remote_post_id":"remote-mixed-writer","share_link":"https://square.example/remote-mixed-writer","publication_status":"PUBLISHED_CONFIRMED","catalyst":"market_move"}'
            );
        """)
        disk.commit()
        disk.close()

        recovery_child = """
import sqlite3, sys
from layer1.publication_projection_recovery import recover_sqlite_publication_projections
connection = sqlite3.connect(sys.argv[1], timeout=20)
connection.row_factory = sqlite3.Row
try:
    recover_sqlite_publication_projections(
        connection, history_path=sys.argv[2], apply=True,
    )
finally:
    connection.close()
"""
        writer_child = """
import sys, main
main._POST_HISTORY_FILE = sys.argv[1]
ok = main._append_post_record(
    "BTC", "market_move", "https://square.example/remote-mixed-writer",
    remote_post_id="remote-mixed-writer",
)
raise SystemExit(0 if ok else 2)
"""
        repo = str(Path(__file__).resolve().parents[1])
        recovery = subprocess.Popen(
            [sys.executable, "-c", recovery_child, str(database_path), str(history_path)],
            cwd=repo, env=os.environ.copy(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        writer = subprocess.Popen(
            [sys.executable, "-c", writer_child, str(history_path)],
            cwd=repo, env=os.environ.copy(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        outputs = [recovery.communicate(timeout=30), writer.communicate(timeout=30)]
        self.assertEqual(
            [recovery.returncode, writer.returncode], [0, 0], outputs,
        )
        verify = sqlite3.connect(database_path)
        try:
            self.assertEqual(
                verify.execute(
                    "SELECT COUNT(*) FROM post_analytics WHERE remote_post_id='remote-mixed-writer'"
                ).fetchone()[0],
                1,
            )
        finally:
            verify.close()
        rows = [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(
            sum(row.get("remote_post_id") == "remote-mixed-writer" for row in rows),
            1,
        )



    def test_recovery_repairs_jsonl_after_analytics_commit_boundary(self):
        self.connection.execute(
            "INSERT INTO post_analytics "
            "(post_id,coin_symbol,created_at,remote_post_id) VALUES (?,?,?,?)",
            (1, "BTC", "2026-11-28T10:00:00+00:00", "remote-btc"),
        )
        self.connection.commit()

        report = recover_sqlite_publication_projections(
            self.connection, history_path=self.history, apply=True,
        )

        self.assertEqual(report["summary"]["analytics_rebuilt"], 0)
        self.assertEqual(report["summary"]["jsonl_appended"], 1)
        self.assertEqual(
            self.connection.execute(
                "SELECT COUNT(*) FROM post_analytics WHERE remote_post_id='remote-btc'"
            ).fetchone()[0],
            1,
        )
        rows = [json.loads(line) for line in self.history.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["remote_post_id"], "remote-btc")



    def test_process_exit_after_analytics_commit_is_recovered_on_next_run(self):
        import os
        import subprocess
        import sys

        database_path = Path(self.tmp.name) / "crash-boundary.db"
        history_path = Path(self.tmp.name) / "crash-boundary.jsonl"
        disk = sqlite3.connect(database_path)
        disk.executescript("""
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY, created_at TEXT, coin_symbol TEXT,
                content TEXT NOT NULL, metadata TEXT
            );
            CREATE TABLE post_analytics (
                id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER,
                coin_symbol TEXT NOT NULL, created_at TEXT NOT NULL,
                catalyst_type TEXT, narrative TEXT, hook_style TEXT,
                trade_setup_style TEXT, decision_reason TEXT, word_count INTEGER,
                hashtags TEXT, square_post_link TEXT, remote_post_id TEXT
            );
            INSERT INTO posts VALUES (
                1, '2026-11-28T10:00:00+00:00', 'BTC',
                'BTC crash boundary outlook #BTC',
                '{"remote_post_id":"remote-crash-boundary","share_link":"https://square.example/remote-crash-boundary","publication_status":"PUBLISHED_CONFIRMED","catalyst":"market_move"}'
            );
        """)
        disk.commit()
        disk.close()

        child = """
import os, sqlite3, sys
import layer1.jsonl_file_lock as lock_module
from layer1.publication_projection_recovery import recover_sqlite_publication_projections
from contextlib import contextmanager

@contextmanager
def terminate_before_jsonl(path):
    os._exit(86)
    yield

lock_module.exclusive_jsonl_lock = terminate_before_jsonl
connection = sqlite3.connect(sys.argv[1], timeout=20)
connection.row_factory = sqlite3.Row
recover_sqlite_publication_projections(
    connection, history_path=sys.argv[2], apply=True,
)
"""
        repo = str(Path(__file__).resolve().parents[1])
        crashed = subprocess.run(
            [sys.executable, "-c", child, str(database_path), str(history_path)],
            cwd=repo, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(crashed.returncode, 86, crashed.stderr)

        verify = sqlite3.connect(database_path)
        try:
            self.assertEqual(
                verify.execute(
                    "SELECT COUNT(*) FROM post_analytics WHERE remote_post_id='remote-crash-boundary'"
                ).fetchone()[0],
                1,
            )
        finally:
            verify.close()
        self.assertFalse(history_path.exists())

        recovery_connection = sqlite3.connect(database_path)
        recovery_connection.row_factory = sqlite3.Row
        try:
            report = recover_sqlite_publication_projections(
                recovery_connection, history_path=history_path, apply=True,
            )
            self.assertEqual(report["summary"]["analytics_rebuilt"], 0)
            self.assertEqual(report["summary"]["jsonl_appended"], 1)
            rows = [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["remote_post_id"], "remote-crash-boundary")
        finally:
            recovery_connection.close()



    def test_jsonl_sidecar_lock_is_released_after_abrupt_process_exit(self):
        import os
        import subprocess
        import sys

        from layer1.jsonl_file_lock import exclusive_jsonl_lock

        child = """
import os, sys
from layer1.jsonl_file_lock import exclusive_jsonl_lock
with exclusive_jsonl_lock(sys.argv[1]):
    os._exit(87)
"""
        repo = str(Path(__file__).resolve().parents[1])
        crashed = subprocess.run(
            [sys.executable, "-c", child, str(self.history)],
            cwd=repo, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(crashed.returncode, 87, crashed.stderr)
        with exclusive_jsonl_lock(self.history):
            self.history.write_text("lock-recovered\n", encoding="utf-8")
        self.assertEqual(self.history.read_text(encoding="utf-8"), "lock-recovered\n")



    def test_jsonl_sidecar_lock_refuses_symbolic_link(self):
        from layer1.jsonl_file_lock import exclusive_jsonl_lock

        target = Path(self.tmp.name) / "lock-target"
        target.write_text("do not mutate", encoding="utf-8")
        lock_path = Path(str(self.history) + ".lock")
        try:
            lock_path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic-link creation is unavailable on this platform")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            with exclusive_jsonl_lock(self.history):
                self.fail("lock acquisition must reject a symlink")
        self.assertEqual(target.read_text(encoding="utf-8"), "do not mutate")



if __name__ == "__main__":
    unittest.main()

class PublicationProjectionRecoveryCliTests(unittest.TestCase):
    def test_postgres_apply_does_not_fall_back_to_generic_postgres_dsn(self):
        import os
        import sys
        from unittest.mock import patch
        from scripts import recover_publication_projections as cli

        with patch.dict(os.environ, {"POSTGRES_DSN": "postgresql://production.invalid/db"}, clear=True):
            with patch.object(sys, "argv", ["recover_publication_projections.py"]):
                with self.assertRaises(SystemExit) as error:
                    cli.main([
                        "--backend", "postgresql", "--history-path", "/tmp/test-history.jsonl",
                        "--apply",
                    ])
        self.assertEqual(error.exception.code, 2)

    def test_postgres_apply_routes_through_disposable_database_guard(self):
        import sys
        from contextlib import redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import patch
        from scripts import recover_publication_projections as cli

        class FakeConnection:
            info = SimpleNamespace(transaction_status=0)
            def __init__(self): self.closed=False
            def close(self): self.closed=True

        connection=FakeConnection()
        report={"mode":"APPLIED","authority":"posts","secondary_projections":[],"actions":[],"summary":{}}
        with patch.dict("os.environ", {"TEST_POSTGRES_ALLOWED_HOST":"db.example"}, clear=True):
            with patch("tests.postgres_test_support.validate_postgres_test_target") as guard, \
                 patch("psycopg.connect", return_value=connection) as connect, \
                 patch.object(cli, "recover_postgres_publication_projections", return_value=report) as recover, \
                 patch.object(sys, "argv", ["recover_publication_projections.py"]), \
                 redirect_stdout(StringIO()):
                result=cli.main([
                    "--backend", "postgresql", "--postgres-dsn", "disposable-test-dsn",
                    "--history-path", "/tmp/test-history.jsonl", "--apply",
                ])
        self.assertEqual(result, 0)
        guard.assert_called_once_with("disposable-test-dsn", "db.example")
        self.assertTrue(connect.call_args.kwargs["autocommit"])
        recover.assert_called_once_with(connection, history_path="/tmp/test-history.jsonl", apply=True)
        self.assertTrue(connection.closed)
