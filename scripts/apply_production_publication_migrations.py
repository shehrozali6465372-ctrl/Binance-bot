#!/usr/bin/env python3
"""Plan or explicitly apply the curated production publication migration profile."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from layer1.publication_postgres_production import (
    PRODUCTION_DATABASE,
    PRODUCTION_MIGRATOR_ROLE,
    apply_production_publication_migrations,
    production_migration_names,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply the curated production migration set")
    parser.add_argument("--change-reference", default="", help="approved change/maintenance-window reference")
    parser.add_argument("--backup-reference", default="", help="verified backup plus restore-drill evidence reference")
    args = parser.parse_args(argv)
    names = production_migration_names()
    if not args.apply:
        print("PLAN ONLY — no database connection or mutation")
        for name in names:
            print(name)
        return 0
    if not args.change_reference.strip() or not args.backup_reference.strip():
        print("blocked: --change-reference and --backup-reference are required", file=sys.stderr)
        return 2
    dsn = os.environ.get("POSTGRES_DSN", "")
    database = os.environ.get("POSTGRES_ALLOWED_DATABASE", "")
    host = os.environ.get("POSTGRES_ALLOWED_HOST", "")
    role = os.environ.get("POSTGRES_MIGRATION_ROLE", "")
    if not dsn.strip() or database != PRODUCTION_DATABASE or not host.strip() or role != PRODUCTION_MIGRATOR_ROLE:
        print("blocked: production DSN, exact database/host allowlists, and dedicated migrator role are required", file=sys.stderr)
        return 2
    try:
        applied = apply_production_publication_migrations(
            dsn, expected_database=database, allowed_host=host, migration_role=role,
        )
    except Exception as exc:
        print(f"production publication migrations failed closed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("applied: " + ", ".join(applied))
    print("change_reference: " + args.change_reference.strip())
    print("backup_reference: " + args.backup_reference.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
