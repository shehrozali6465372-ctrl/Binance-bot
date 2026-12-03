"""Plan secondary projection recovery from canonical posts rows.

SQLite apply is available behind an explicit caller opt-in. PostgreSQL recovery is
read-only until guarded disposable-database acceptance is complete. This module
never republishes to Binance.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def _read_jsonl(path: Path) -> tuple[Counter, int, Counter, int]:
    counts = Counter()
    legacy_link_counts = Counter()
    malformed = 0
    legacy_without_remote_id = 0
    if not path.is_file():
        return counts, malformed, legacy_link_counts, legacy_without_remote_id
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                malformed += 1
                continue
            if not isinstance(row, dict):
                malformed += 1
                continue
            remote_id = row.get("remote_post_id")
            if isinstance(remote_id, str) and remote_id.strip():
                counts[remote_id.strip()] += 1
                continue
            # Legacy history predates remote_post_id. An exact persisted share
            # link is a strong duplicate signal; never append a second row for it.
            legacy_without_remote_id += 1
            link = row.get("link")
            if isinstance(link, str) and link.strip():
                legacy_link_counts[link.strip()] += 1
    return counts, malformed, legacy_link_counts, legacy_without_remote_id


def _canonical_posts(connection: sqlite3.Connection) -> list[dict]:
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if not {"posts", "post_analytics"}.issubset(tables):
        raise ValueError("canonical posts and post_analytics tables are required")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(posts)").fetchall()}
    if not {"id", "created_at", "coin_symbol", "content", "metadata"}.issubset(columns):
        raise ValueError("canonical posts schema is incomplete")
    analytics_columns = {row[1] for row in connection.execute(
        "PRAGMA table_info(post_analytics)"
    ).fetchall()}
    if not {"post_id", "coin_symbol", "created_at", "remote_post_id"}.issubset(analytics_columns):
        raise ValueError("post_analytics schema is incomplete")
    posts = []
    for row in connection.execute(
        "SELECT id,created_at,coin_symbol,content,metadata FROM posts ORDER BY id"
    ).fetchall():
        try:
            metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else row["metadata"]
        except (json.JSONDecodeError, TypeError):
            metadata = None
        remote_id = metadata.get("remote_post_id") if isinstance(metadata, dict) else None
        if (not isinstance(remote_id, str) or not remote_id.strip()
                or metadata.get("publication_status") != "PUBLISHED_CONFIRMED"
                or not isinstance(row["coin_symbol"], str) or not row["coin_symbol"].strip()
                or not isinstance(row["content"], str)):
            continue
        posts.append({
            "id": row["id"], "created_at": row["created_at"],
            "coin_symbol": row["coin_symbol"].strip().upper(),
            "content": row["content"], "metadata": metadata,
            "remote_post_id": remote_id.strip(),
        })
    return posts


def recover_sqlite_publication_projections(connection: sqlite3.Connection, *,
                                             history_path: str | Path, apply: bool = False) -> dict:
    """Plan or apply missing analytics/JSONL projections; canonical posts are immutable.

    Duplicate secondary records and duplicate canonical remote IDs are reported as
    conflicts and are never deleted, overwritten, or guessed at.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("SQLite recovery requires a sqlite3 connection")
    path = Path(history_path).expanduser()
    database_rows = connection.execute("PRAGMA database_list").fetchall()
    main_database = next((row[2] for row in database_rows if row[1] == "main"), "")
    if main_database and Path(main_database).resolve() == path.resolve():
        raise ValueError("history projection path must not be the SQLite database file")
    if apply and path.is_symlink():
        raise ValueError("refusing to write a JSONL projection through a symbolic link")
    if path.exists() and not path.is_file():
        raise ValueError("history projection path must be a regular file")
    posts = _canonical_posts(connection)
    canonical_counts = Counter(post["remote_post_id"] for post in posts)
    analytics_counts = Counter(
        row[0] for row in connection.execute(
            "SELECT remote_post_id FROM post_analytics WHERE remote_post_id IS NOT NULL"
        ).fetchall() if isinstance(row[0], str) and row[0].strip()
    )
    jsonl_counts, malformed, legacy_link_counts, legacy_without_remote_id = _read_jsonl(path)
    from main import PerformanceAnalyzer

    actions = []
    for post in posts:
        remote_id = post["remote_post_id"]
        canonical_duplicate = canonical_counts[remote_id] != 1
        analytics_count = analytics_counts.get(remote_id, 0)
        jsonl_count = jsonl_counts.get(remote_id, 0)
        share_link = post["metadata"].get("share_link")
        legacy_link_count = legacy_link_counts.get(share_link.strip(), 0) if isinstance(share_link, str) and share_link.strip() else 0
        actions.append({
            "post_id": post["id"], "remote_post_id": remote_id,
            "analytics": "CONFLICT" if canonical_duplicate or analytics_count > 1
                         else "PRESENT" if analytics_count == 1 else "REBUILD",
            "jsonl": "CONFLICT" if canonical_duplicate or jsonl_count > 1 or legacy_link_count > 0
                     else "PRESENT" if jsonl_count == 1 else "APPEND",
        })

    summary = {
        "canonical_posts": len(posts), "noncanonical_posts_excluded": 0,
        "analytics_pending": sum(a["analytics"] == "REBUILD" for a in actions),
        "jsonl_pending": sum(a["jsonl"] == "APPEND" for a in actions),
        "analytics_conflicts": sum(a["analytics"] == "CONFLICT" for a in actions),
        "jsonl_conflicts": sum(a["jsonl"] == "CONFLICT" for a in actions),
        "analytics_rebuilt": 0, "jsonl_appended": 0,
        "malformed_jsonl_lines": malformed,
        "legacy_jsonl_rows_without_remote_id": legacy_without_remote_id,
    }
    # Count post rows that resemble confirmed publications but cannot safely be
    # treated as canonical due to missing/malformed identity or status metadata.
    all_posts = connection.execute("SELECT metadata FROM posts").fetchall()
    summary["noncanonical_posts_excluded"] = max(0, len(all_posts) - len(posts))

    if apply:
        if connection.in_transaction:
            raise ValueError("projection recovery requires a connection with no active transaction")
        # Serialize concurrent SQLite recovery runs and recheck each projection
        # while holding the write transaction before inserting analytics rows.
        connection.execute("BEGIN IMMEDIATE")
        try:
            for action, post in zip(actions, posts):
                if action["analytics"] != "REBUILD":
                    continue
                exists = connection.execute(
                    "SELECT COUNT(*) FROM post_analytics WHERE remote_post_id=?",
                    (post["remote_post_id"],),
                ).fetchone()[0]
                if exists:
                    continue
                content = post["content"]
                metadata = post["metadata"]
                catalyst = metadata.get("catalyst") or metadata.get("announcement_type") or "market_move"
                narrative = metadata.get("narrative") or ""
                if not narrative:
                    narrative = {"new_listing": "listing", "launchpool": "listing",
                                 "megadrop": "listing", "airdrop": "airdrop",
                                 "delisting": "delisting"}.get(catalyst, "")
                connection.execute(
                    "INSERT INTO post_analytics "
                    "(post_id,coin_symbol,created_at,catalyst_type,narrative,hook_style,"
                    "trade_setup_style,decision_reason,word_count,hashtags,square_post_link,remote_post_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (post["id"], post["coin_symbol"], post["created_at"] or datetime.now(timezone.utc).isoformat(),
                     catalyst, narrative, PerformanceAnalyzer._detect_hook_style(content),
                     PerformanceAnalyzer._detect_trade_setup_style(content), "",
                     len(content.split()), ",".join(PerformanceAnalyzer._extract_hashtags(content)),
                     metadata.get("share_link") or "", post["remote_post_id"]),
                )
                summary["analytics_rebuilt"] += 1
            connection.commit()
        except Exception:
            connection.rollback()
            raise

        # JSONL is a rebuildable projection. Use the same cross-process lock
        # as the live publisher and re-read identity only after acquiring it.
        pending = [post for action, post in zip(actions, posts) if action["jsonl"] == "APPEND"]
        if pending:
            from layer1.jsonl_file_lock import exclusive_jsonl_lock

            with exclusive_jsonl_lock(path):
                if path.is_symlink():
                    raise ValueError("refusing to append JSONL projection through a symbolic link")
                latest_jsonl_counts, latest_malformed, latest_legacy_link_counts, latest_legacy_count = _read_jsonl(path)
                summary["malformed_jsonl_lines"] = latest_malformed
                summary["legacy_jsonl_rows_without_remote_id"] = latest_legacy_count
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    for post in pending:
                        current_count = latest_jsonl_counts.get(post["remote_post_id"], 0)
                        metadata = post["metadata"]
                        share_link = metadata.get("share_link")
                        legacy_link_count = (
                            latest_legacy_link_counts.get(share_link.strip(), 0)
                            if isinstance(share_link, str) and share_link.strip() else 0
                        )
                        if current_count != 0 or legacy_link_count > 0:
                            if current_count > 1 or legacy_link_count > 0:
                                summary["jsonl_conflicts"] += 1
                            continue
                        record = {
                            "symbol": post["coin_symbol"],
                            "timestamp": post["created_at"] or datetime.now(timezone.utc).isoformat(),
                            "catalyst": metadata.get("catalyst") or metadata.get("announcement_type") or "market_move",
                            "link": metadata.get("share_link") or "",
                            "image_url": metadata.get("image_url") or "",
                            "media_id": "",
                            "remote_post_id": post["remote_post_id"],
                        }
                        handle.write(json.dumps(record, sort_keys=True) + "\n")
                        latest_jsonl_counts[post["remote_post_id"]] += 1
                        summary["jsonl_appended"] += 1
                    handle.flush()
                    os.fsync(handle.fileno())

    return {
        "mode": "APPLIED" if apply else "DRY_RUN",
        "authority": "posts",
        "secondary_projections": ["post_analytics", "published_posts.jsonl"],
        "actions": actions,
        "summary": summary,
    }


def recover_postgres_publication_projections(connection, *, history_path: str | Path,
                                              apply: bool = False) -> dict:
    """Plan or apply missing PostgreSQL analytics/JSONL projections from canonical posts.

    The caller owns DSN selection and connection lifecycle. This function never
    opens a database, loads environment files, or contacts publication providers.
    Apply locks canonical posts and analytics while it rechecks and rebuilds the
    analytics projection, then appends JSONL under the same cross-process lock as
    the live publisher. A JSONL failure is retryable because the canonical posts
    row remains authoritative and analytics repair is idempotent.
    """
    if not callable(getattr(connection, "execute", None)) or not callable(getattr(connection, "transaction", None)):
        raise TypeError("PostgreSQL recovery requires a psycopg connection")
    if not isinstance(apply, bool):
        raise ValueError("apply must be boolean")
    path = Path(history_path).expanduser()
    if path.exists() and not path.is_file():
        raise ValueError("history projection path must be a regular file")
    if apply:
        if path.is_symlink():
            raise ValueError("refusing to write a JSONL projection through a symbolic link")
        from psycopg.pq import TransactionStatus
        transaction_status = getattr(getattr(connection, "info", None), "transaction_status", None)
        if transaction_status != TransactionStatus.IDLE:
            raise ValueError("PostgreSQL projection recovery requires a connection with no active transaction")

    columns = connection.execute(
        "SELECT table_name,column_name FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name IN ('posts','post_analytics')"
    ).fetchall()
    schema = {}
    for row in columns:
        schema.setdefault(row["table_name"], set()).add(row["column_name"])
    required_posts = {"id", "created_at", "coin_symbol", "content", "metadata"}
    required_analytics = {
        "post_id", "coin_symbol", "created_at", "remote_post_id", "catalyst_type",
        "narrative", "hook_style", "trade_setup_style", "decision_reason", "word_count",
        "hashtags", "square_post_link",
    }
    if not required_posts.issubset(schema.get("posts", set())):
        raise ValueError("PostgreSQL canonical posts schema is incomplete")
    if not required_analytics.issubset(schema.get("post_analytics", set())):
        raise ValueError("PostgreSQL post_analytics schema is incomplete")

    def load_canonical_posts():
        posts = []
        for row in connection.execute(
            "SELECT id,created_at,coin_symbol,content,metadata FROM posts ORDER BY id"
        ).fetchall():
            metadata = row["metadata"]
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except json.JSONDecodeError:
                    metadata = None
            remote_id = metadata.get("remote_post_id") if isinstance(metadata, dict) else None
            if (not isinstance(remote_id, str) or not remote_id.strip()
                    or metadata.get("publication_status") != "PUBLISHED_CONFIRMED"
                    or not isinstance(row["coin_symbol"], str) or not row["coin_symbol"].strip()
                    or not isinstance(row["content"], str)):
                continue
            created_at = row["created_at"]
            if hasattr(created_at, "isoformat"):
                created_at = created_at.isoformat()
            posts.append({
                "id": row["id"], "created_at": created_at,
                "coin_symbol": row["coin_symbol"].strip().upper(),
                "content": row["content"], "metadata": metadata,
                "remote_post_id": remote_id.strip(),
            })
        return posts

    def build_plan(posts):
        canonical_counts = Counter(post["remote_post_id"] for post in posts)
        analytics_counts = Counter()
        for row in connection.execute(
            "SELECT remote_post_id,COUNT(*) AS count FROM post_analytics "
            "WHERE remote_post_id IS NOT NULL GROUP BY remote_post_id"
        ).fetchall():
            if isinstance(row["remote_post_id"], str) and row["remote_post_id"].strip():
                analytics_counts[row["remote_post_id"].strip()] = int(row["count"])
        jsonl_counts, malformed, legacy_link_counts, legacy_without_remote_id = _read_jsonl(path)
        actions = []
        for post in posts:
            remote_id = post["remote_post_id"]
            duplicate_canonical = canonical_counts[remote_id] != 1
            analytics_count = analytics_counts.get(remote_id, 0)
            jsonl_count = jsonl_counts.get(remote_id, 0)
            share_link = post["metadata"].get("share_link")
            legacy_link_count = legacy_link_counts.get(share_link.strip(), 0) if isinstance(share_link, str) and share_link.strip() else 0
            actions.append({
                "post_id": post["id"], "remote_post_id": remote_id,
                "analytics": "CONFLICT" if duplicate_canonical or analytics_count > 1
                             else "PRESENT" if analytics_count == 1 else "REBUILD",
                "jsonl": "CONFLICT" if duplicate_canonical or jsonl_count > 1 or legacy_link_count > 0
                         else "PRESENT" if jsonl_count == 1 else "APPEND",
            })
        all_posts = connection.execute("SELECT COUNT(*) AS count FROM posts").fetchone()
        summary = {
            "canonical_posts": len(posts),
            "noncanonical_posts_excluded": max(0, int(all_posts["count"]) - len(posts)),
            "analytics_pending": sum(a["analytics"] == "REBUILD" for a in actions),
            "jsonl_pending": sum(a["jsonl"] == "APPEND" for a in actions),
            "analytics_conflicts": sum(a["analytics"] == "CONFLICT" for a in actions),
            "jsonl_conflicts": sum(a["jsonl"] == "CONFLICT" for a in actions),
            "analytics_rebuilt": 0, "jsonl_appended": 0,
            "malformed_jsonl_lines": malformed,
            "legacy_jsonl_rows_without_remote_id": legacy_without_remote_id,
        }
        return actions, summary

    def append_jsonl(posts, actions, summary):
        pending = [post for action, post in zip(actions, posts) if action["jsonl"] == "APPEND"]
        if not pending:
            return
        from layer1.jsonl_file_lock import exclusive_jsonl_lock
        with exclusive_jsonl_lock(path):
            if path.is_symlink():
                raise ValueError("refusing to append JSONL projection through a symbolic link")
            latest_counts, latest_malformed, latest_legacy_links, latest_legacy_count = _read_jsonl(path)
            summary["malformed_jsonl_lines"] = latest_malformed
            summary["legacy_jsonl_rows_without_remote_id"] = latest_legacy_count
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                for post in pending:
                    remote_id = post["remote_post_id"]
                    current_count = latest_counts.get(remote_id, 0)
                    share_link = post["metadata"].get("share_link")
                    legacy_link_count = (
                        latest_legacy_links.get(share_link.strip(), 0)
                        if isinstance(share_link, str) and share_link.strip() else 0
                    )
                    if current_count != 0 or legacy_link_count > 0:
                        if current_count > 1 or legacy_link_count > 0:
                            summary["jsonl_conflicts"] += 1
                        continue
                    metadata = post["metadata"]
                    record = {
                        "symbol": post["coin_symbol"],
                        "timestamp": post["created_at"] or datetime.now(timezone.utc).isoformat(),
                        "catalyst": metadata.get("catalyst") or metadata.get("announcement_type") or "market_move",
                        "link": metadata.get("share_link") or "",
                        "image_url": metadata.get("image_url") or "",
                        "media_id": "",
                        "remote_post_id": remote_id,
                    }
                    handle.write(json.dumps(record, sort_keys=True) + "\n")
                    latest_counts[remote_id] += 1
                    summary["jsonl_appended"] += 1
                handle.flush()
                os.fsync(handle.fileno())

    if apply:
        from main import PerformanceAnalyzer
        with connection.transaction():
            # The table locks serialize recovery against live canonical-post and
            # analytics writers. Re-read the source and projections only after
            # both locks are held; do not apply a stale dry-run plan.
            connection.execute("LOCK TABLE posts IN SHARE MODE")
            connection.execute("LOCK TABLE post_analytics IN SHARE ROW EXCLUSIVE MODE")
            posts = load_canonical_posts()
            actions, summary = build_plan(posts)
            for action, post in zip(actions, posts):
                if action["analytics"] != "REBUILD":
                    continue
                content = post["content"]
                metadata = post["metadata"]
                catalyst = metadata.get("catalyst") or metadata.get("announcement_type") or "market_move"
                narrative = metadata.get("narrative") or ""
                if not narrative:
                    narrative = {"new_listing": "listing", "launchpool": "listing",
                                 "megadrop": "listing", "airdrop": "airdrop",
                                 "delisting": "delisting"}.get(catalyst, "")
                connection.execute(
                    "INSERT INTO post_analytics "
                    "(post_id,coin_symbol,created_at,catalyst_type,narrative,hook_style,"
                    "trade_setup_style,decision_reason,word_count,hashtags,square_post_link,remote_post_id) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (post["id"], post["coin_symbol"], post["created_at"] or datetime.now(timezone.utc),
                     catalyst, narrative, PerformanceAnalyzer._detect_hook_style(content),
                     PerformanceAnalyzer._detect_trade_setup_style(content), "",
                     len(content.split()), ",".join(PerformanceAnalyzer._extract_hashtags(content)),
                     metadata.get("share_link") or "", post["remote_post_id"]),
                )
                summary["analytics_rebuilt"] += 1
        append_jsonl(posts, actions, summary)
    else:
        posts = load_canonical_posts()
        actions, summary = build_plan(posts)

    return {
        "mode": "APPLIED" if apply else "DRY_RUN",
        "authority": "posts",
        "secondary_projections": ["post_analytics", "published_posts.jsonl"],
        "actions": actions, "summary": summary,
    }
