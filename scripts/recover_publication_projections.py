#!/usr/bin/env python3
"""Recover secondary publication projections from canonical posts rows.

Default is a no-write dry run. Apply requires --apply. PostgreSQL apply is
restricted to the guarded disposable binance_onchain_test database and requires
an explicit --postgres-dsn or TEST_POSTGRES_DSN. This command never contacts
Binance or retries a publication.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from layer1.publication_projection_recovery import (
    recover_postgres_publication_projections, recover_sqlite_publication_projections,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("sqlite", "postgresql"), required=True)
    parser.add_argument("--db-path", help="Explicit SQLite database path")
    parser.add_argument("--postgres-dsn", default="",
                        help="Explicit PostgreSQL DSN; dry-run may fall back to POSTGRES_DSN, apply to TEST_POSTGRES_DSN")
    parser.add_argument("--history-path", required=True, help="Explicit JSONL projection path")
    parser.add_argument("--apply", action="store_true", help="Apply missing projections; default is dry-run")
    args = parser.parse_args(argv)
    if args.backend == "sqlite":
        if not args.db_path:
            parser.error("--db-path is required for --backend sqlite")
        database_path = Path(args.db_path).expanduser().resolve()
        if not database_path.is_file():
            parser.error("--db-path must point to an existing database file")
        if args.apply:
            connection = sqlite3.connect(database_path)
        else:
            connection = sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            report = recover_sqlite_publication_projections(
                connection, history_path=args.history_path, apply=args.apply,
            )
            print(json.dumps(report, indent=2, sort_keys=True, default=str))
        finally:
            connection.close()
        return 0

    import psycopg
    from psycopg.rows import dict_row
    if args.apply:
        dsn = args.postgres_dsn.strip() or os.environ.get("TEST_POSTGRES_DSN", "").strip()
        if not dsn:
            parser.error("--postgres-dsn or TEST_POSTGRES_DSN is required for guarded PostgreSQL --apply")
        from tests.postgres_test_support import validate_postgres_test_target
        validate_postgres_test_target(
            dsn, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip(),
        )
        connection = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        try:
            report = recover_postgres_publication_projections(
                connection, history_path=args.history_path, apply=True,
            )
            print(json.dumps(report, indent=2, sort_keys=True, default=str))
        finally:
            connection.close()
        return 0

    dsn = args.postgres_dsn.strip() or os.environ.get("POSTGRES_DSN", "").strip()
    if not dsn:
        parser.error("--postgres-dsn or POSTGRES_DSN is required for --backend postgresql")
    connection = psycopg.connect(dsn, row_factory=dict_row)
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        report = recover_postgres_publication_projections(
            connection, history_path=args.history_path, apply=False,
        )
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    finally:
        connection.rollback()
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
