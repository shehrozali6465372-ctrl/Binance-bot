#!/usr/bin/env python3
"""Read-only audit of confirmed publication projection completeness.

This command never repairs records, retries publication, or performs network I/O.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path


def _jsonl_counts(history_path: str | Path) -> tuple[Counter, int]:
    counts = Counter()
    malformed = 0
    path = Path(history_path)
    if not path.is_file():
        return counts, malformed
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
    return counts, malformed


def _classify(counts: Counter, remote_id: str, available: bool) -> str:
    if not available:
        return "UNAVAILABLE_SCHEMA"
    count = counts.get(remote_id, 0)
    return "MISSING" if count == 0 else "PRESENT" if count == 1 else "DUPLICATE"


def _summarize(attempts, post_counts, analytics_counts, jsonl_counts,
               posts_available, analytics_available, jsonl_malformed):
    rows = []
    for attempt in attempts:
        remote_id = attempt.get("remote_post_id")
        if not isinstance(remote_id, str) or not remote_id.strip():
            rows.append({
                "attempt_id": attempt.get("id"),
                "symbol": attempt.get("coin_symbol"),
                "remote_post_id": remote_id,
                "posts": "INVALID_ATTEMPT_ID",
                "analytics": "INVALID_ATTEMPT_ID",
                "jsonl": "INVALID_ATTEMPT_ID",
            })
            continue
        remote_id = remote_id.strip()
        rows.append({
            "attempt_id": attempt.get("id"),
            "symbol": attempt.get("coin_symbol"),
            "remote_post_id": remote_id,
            "posts": _classify(post_counts, remote_id, posts_available),
            "analytics": _classify(analytics_counts, remote_id, analytics_available),
            "jsonl": _classify(jsonl_counts, remote_id, True),
        })
    summary = {
        "confirmed_attempts": len(attempts),
        "invalid_confirmed_attempts": sum(row["posts"] == "INVALID_ATTEMPT_ID" for row in rows),
        "missing_posts": sum(row["posts"] == "MISSING" for row in rows),
        "duplicate_posts": sum(row["posts"] == "DUPLICATE" for row in rows),
        "missing_analytics": sum(row["analytics"] == "MISSING" for row in rows),
        "duplicate_analytics": sum(row["analytics"] == "DUPLICATE" for row in rows),
        "missing_jsonl": sum(row["jsonl"] == "MISSING" for row in rows),
        "duplicate_jsonl": sum(row["jsonl"] == "DUPLICATE" for row in rows),
        "malformed_jsonl_lines": jsonl_malformed,
    }
    return {
        "mode": "READ_ONLY_AUDIT",
        "attempts": rows,
        "summary": summary,
        "schema": {
            "posts": "AVAILABLE" if posts_available else "UNAVAILABLE",
            "post_analytics": "AVAILABLE" if analytics_available else "UNAVAILABLE",
            "jsonl": "AVAILABLE",
        },
    }


def audit_publication_projections(connection, *, backend: str, history_path: str | Path):
    """Audit confirmed-attempt projections using an already-open read-only connection."""
    jsonl_counts, malformed = _jsonl_counts(history_path)
    if backend == "sqlite":
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "publication_attempts" not in tables:
            raise ValueError("SQLite publication_attempts table is unavailable")
        attempt_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(publication_attempts)").fetchall()
        }
        required_attempt_columns = {"id", "coin_symbol", "status", "remote_post_id"}
        if not required_attempt_columns.issubset(attempt_columns):
            raise ValueError("SQLite publication_attempts schema is incomplete")
        attempts = [
            dict(row) for row in connection.execute(
                "SELECT id,coin_symbol,status,remote_post_id FROM publication_attempts "
                "WHERE status='PUBLISHED_CONFIRMED' ORDER BY id"
            ).fetchall()
        ]
        posts_available = "posts" in tables
        post_counts = Counter()
        if posts_available:
            post_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(posts)").fetchall()
            }
            posts_available = "metadata" in post_columns
            if posts_available:
                for row in connection.execute("SELECT metadata FROM posts").fetchall():
                    try:
                        metadata = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if isinstance(metadata, dict):
                        remote_id = metadata.get("remote_post_id")
                        if isinstance(remote_id, str) and remote_id.strip():
                            post_counts[remote_id.strip()] += 1
        analytics_available = "post_analytics" in tables
        analytics_counts = Counter()
        if analytics_available:
            analytics_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(post_analytics)").fetchall()
            }
            analytics_available = "remote_post_id" in analytics_columns
            if analytics_available:
                analytics_counts.update(
                    row[0] for row in connection.execute(
                        "SELECT remote_post_id FROM post_analytics WHERE remote_post_id IS NOT NULL"
                    ).fetchall() if isinstance(row[0], str) and row[0].strip()
                )
    elif backend == "postgresql":
        columns = connection.execute(
            "SELECT table_name,column_name FROM information_schema.columns "
            "WHERE table_schema=current_schema() AND table_name IN "
            "('publication_attempts','posts','post_analytics')"
        ).fetchall()
        schema = {}
        for row in columns:
            schema.setdefault(row["table_name"], set()).add(row["column_name"])
        required = {"id", "coin_symbol", "status", "remote_post_id"}
        if not required.issubset(schema.get("publication_attempts", set())):
            raise ValueError("PostgreSQL publication_attempts schema is incomplete")
        attempts = [
            dict(row) for row in connection.execute(
                "SELECT id,coin_symbol,status,remote_post_id FROM publication_attempts "
                "WHERE status='PUBLISHED_CONFIRMED' ORDER BY id"
            ).fetchall()
        ]
        posts_available = {"metadata"}.issubset(schema.get("posts", set()))
        post_counts = Counter()
        if posts_available:
            post_counts.update(
                row["remote_post_id"] for row in connection.execute(
                    "SELECT metadata->>'remote_post_id' AS remote_post_id FROM posts "
                    "WHERE metadata ? 'remote_post_id'"
                ).fetchall() if isinstance(row["remote_post_id"], str) and row["remote_post_id"].strip()
            )
        analytics_available = {"remote_post_id"}.issubset(schema.get("post_analytics", set()))
        analytics_counts = Counter()
        if analytics_available:
            analytics_counts.update(
                row["remote_post_id"] for row in connection.execute(
                    "SELECT remote_post_id FROM post_analytics WHERE remote_post_id IS NOT NULL"
                ).fetchall() if isinstance(row["remote_post_id"], str) and row["remote_post_id"].strip()
            )
    else:
        raise ValueError("backend must be sqlite or postgresql")
    return _summarize(
        attempts, post_counts, analytics_counts, jsonl_counts,
        posts_available, analytics_available, malformed,
    )


def open_sqlite_readonly(database_path: str | Path):
    uri = Path(database_path).expanduser().resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def open_postgres_readonly(dsn: str):
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("an explicit PostgreSQL DSN is required")
    import psycopg
    from psycopg.rows import dict_row
    connection = psycopg.connect(dsn.strip(), row_factory=dict_row)
    try:
        connection.execute("SET TRANSACTION READ ONLY")
    except Exception:
        connection.close()
        raise
    return connection


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("sqlite", "postgresql"), required=True)
    parser.add_argument("--db-path", help="SQLite database path; required for --backend sqlite")
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN", ""),
                        help="PostgreSQL DSN; required for --backend postgresql")
    parser.add_argument("--history-path", default="published_posts.jsonl")
    args = parser.parse_args(argv)
    if args.backend == "sqlite":
        if not args.db_path:
            parser.error("--db-path is required for --backend sqlite")
        connection = open_sqlite_readonly(args.db_path)
    else:
        connection = open_postgres_readonly(args.postgres_dsn)
    try:
        report = audit_publication_projections(
            connection, backend=args.backend, history_path=args.history_path,
        )
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    finally:
        if args.backend == "postgresql":
            connection.rollback()
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
