#!/usr/bin/env python3
"""Read-only comparison of checked-in PostgreSQL migrations and applied ledger rows."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MIGRATION_DIRS = (
    ROOT / "layer1" / "migrations" / "postgresql",
    ROOT / "layer1" / "migrations" / "publication_postgresql",
)
PRODUCTION_MIGRATION_DIRS = (
    ROOT / "layer1" / "migrations" / "postgresql",
    ROOT / "layer1" / "migrations" / "publication_postgresql_production",
)


def collect_source_migrations(migration_dirs):
    """Return filename -> SHA-256 for all checked-in migrations; reject collisions."""
    source = {}
    for directory_value in migration_dirs:
        directory = Path(directory_value)
        files = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        if not files:
            raise RuntimeError(f"no PostgreSQL migrations found in {directory}")
        for path in files:
            if path.name in source:
                raise ValueError(f"duplicate migration filename across directories: {path.name}")
            content = path.read_bytes()
            source[path.name] = hashlib.sha256(content).hexdigest()
    return source


def audit_migration_ledger(connection, migration_dirs=DEFAULT_MIGRATION_DIRS):
    """Compare both checked-in migration directories with the shared DB ledger."""
    source = collect_source_migrations(migration_dirs)
    rows = connection.execute(
        "SELECT version, checksum FROM layer1_schema_migrations ORDER BY version"
    ).fetchall()
    ledger = {row["version"]: row["checksum"] for row in rows}
    duplicate_ledger_versions = len(ledger) != len(rows)
    missing_applied = sorted(set(source) - set(ledger))
    orphaned = sorted(set(ledger) - set(source))
    mismatches = sorted(
        version for version in set(source) & set(ledger)
        if source[version] != ledger[version]
    )
    passed = not (duplicate_ledger_versions or missing_applied or orphaned or mismatches)
    return {
        "mode": "READ_ONLY_MIGRATION_LEDGER_AUDIT",
        "status": "PASS" if passed else "FAIL",
        "source_migration_count": len(source),
        "ledger_migration_count": len(rows),
        "verified_migrations": sorted(set(source) & set(ledger) - set(mismatches)),
        "missing_applied": missing_applied,
        "orphaned_ledger_entries": orphaned,
        "checksum_mismatches": mismatches,
        "duplicate_ledger_versions": duplicate_ledger_versions,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN", ""))
    parser.add_argument("--profile", choices=("disposable", "production"), default="disposable")
    args = parser.parse_args(argv)
    try:
        from scripts.audit_onchain_postgres_roles import open_postgres_readonly
    except ModuleNotFoundError:
        from audit_onchain_postgres_roles import open_postgres_readonly
    connection = open_postgres_readonly(args.postgres_dsn)
    try:
        report = audit_migration_ledger(connection, PRODUCTION_MIGRATION_DIRS if args.profile == "production" else DEFAULT_MIGRATION_DIRS)
    finally:
        connection.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
