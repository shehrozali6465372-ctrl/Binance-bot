#!/usr/bin/env python3
"""Read-only PostgreSQL schema postflight against checked-in migration DDL.

This is an object-presence/validity audit, not a semantic proof that every
column type, expression, predicate, FK target, or inline CHECK matches source.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_MIGRATION_DIRS = (
    ROOT / "layer1" / "migrations" / "postgresql",
    ROOT / "layer1" / "migrations" / "publication_postgresql_production",
)

_IDENT = r'(?:(?:public)\s*\.\s*)?["\']?([A-Za-z_][A-Za-z0-9_]*)["\']?'
_PATTERNS = {
    "tables": re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + _IDENT, re.I),
    "sequences": re.compile(r"\bCREATE\s+SEQUENCE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + _IDENT, re.I),
}
_INDEX_DDL = re.compile(
    r"\b(?P<action>CREATE\s+(?:UNIQUE\s+)?INDEX(?:\s+CONCURRENTLY)?(?:\s+IF\s+NOT\s+EXISTS)?"
    r"|DROP\s+INDEX(?:\s+CONCURRENTLY)?(?:\s+IF\s+EXISTS)?)\s+"
    r"(?:(?:public)\s*\.\s*)?[\"']?(?P<name>[A-Za-z_][A-Za-z0-9_]*)[\"']?",
    re.I,
)
_CREATE_TABLE_BODY = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + _IDENT + r"\s*\((.*?)\);",
    re.I | re.S,
)
_IDENTITY_COLUMN = re.compile(
    r'^[\s,]*["\']?([A-Za-z_][A-Za-z0-9_]*)["\']?\s+[^,\n]+?\s+GENERATED\s+(?:ALWAYS|BY\s+DEFAULT)\s+AS\s+IDENTITY\b',
    re.I | re.M,
)
_ALTER_TABLE = re.compile(r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?" + _IDENT + r"(.*?);", re.I | re.S)
_ADD_COLUMN = re.compile(r"\bADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"']?([A-Za-z_][A-Za-z0-9_]*)", re.I)
_ADD_CONSTRAINT = re.compile(r"\bADD\s+CONSTRAINT\s+[\"']?([A-Za-z_][A-Za-z0-9_]*)", re.I)


def collect_schema_contract(migration_dirs=PRODUCTION_MIGRATION_DIRS):
    """Extract required object names from the exact checked-in migration files."""
    contract = {"tables": set(), "indexes": set(), "sequences": set(),
                "columns": set(), "constraints": set(), "migration_count": 0}
    for directory_value in migration_dirs:
        directory = Path(directory_value)
        files = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        if not files:
            raise RuntimeError(f"no PostgreSQL migrations found in {directory}")
        for path in files:
            sql = path.read_text(encoding="utf-8")
            contract["migration_count"] += 1
            for key, pattern in _PATTERNS.items():
                contract[key].update(match.group(1) for match in pattern.finditer(sql))
            for match in _INDEX_DDL.finditer(sql):
                action = match.group("action").lstrip().upper()
                index_name = match.group("name")
                if action.startswith("CREATE"):
                    contract["indexes"].add(index_name)
                else:
                    contract["indexes"].discard(index_name)
            for match in _CREATE_TABLE_BODY.finditer(sql):
                table_name, body = match.groups()
                for identity in _IDENTITY_COLUMN.finditer(body):
                    contract["sequences"].add(f"{table_name}_{identity.group(1)}_seq")
            for match in _ALTER_TABLE.finditer(sql):
                table_name, body = match.groups()
                contract["columns"].update(
                    (table_name, column.group(1)) for column in _ADD_COLUMN.finditer(body)
                )
                contract["constraints"].update(
                    (table_name, constraint.group(1))
                    for constraint in _ADD_CONSTRAINT.finditer(body)
                )
    if not contract["tables"]:
        raise RuntimeError("migration contract contains no CREATE TABLE statements")
    return contract


def assert_production_connection_identity(connection, metadata):
    """Require the connected session to match the exact production DSN identity."""
    row = connection.execute(
        "SELECT current_database() AS database, current_user AS role, "
        "current_schema() AS schema, current_setting('transaction_read_only') AS read_only"
    ).fetchone()
    if (row["database"] != metadata["database"] or row["role"] != metadata["role"]
            or row["schema"] != "public" or row["read_only"] != "on"):
        raise ValueError("connected PostgreSQL database, role, schema, or read-only state does not match the approved production target")
    pgconn = getattr(connection, "pgconn", None)
    if pgconn is None or not bool(getattr(pgconn, "ssl_in_use", False)):
        raise ValueError("production PostgreSQL audit connection does not have active client TLS")


def audit_postgres_schema(connection, contract):
    """Compare migration-derived object names with PostgreSQL catalogs."""
    tables = {row["table_name"] for row in connection.execute(
        "SELECT c.relname AS table_name FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
    ).fetchall()}
    indexes = {row["indexname"] for row in connection.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
    ).fetchall()}
    columns = {(row["table_name"], row["column_name"]) for row in connection.execute(
        "SELECT t.relname AS table_name, a.attname AS column_name "
        "FROM pg_attribute a JOIN pg_class t ON t.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = t.relnamespace "
        "WHERE n.nspname = 'public' AND t.relkind IN ('r', 'p') "
        "AND a.attnum > 0 AND NOT a.attisdropped"
    ).fetchall()}
    sequences = {row["sequence_name"] for row in connection.execute(
        "SELECT c.relname AS sequence_name FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'S'"
    ).fetchall()}
    missing_constraints = []
    if contract["constraints"]:
        found_constraints = {
            (row["table_name"], row["constraint_name"])
            for row in connection.execute(
                "SELECT t.relname AS table_name, c.conname AS constraint_name "
                "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE n.nspname = 'public' AND c.conname = ANY(%s)",
                (sorted(name for _table, name in contract["constraints"]),),
            ).fetchall()
        }
        missing_constraints = [
            f"{table}.{name}"
            for table, name in sorted(contract["constraints"] - found_constraints)
        ]
    invalid_indexes = sorted(row["index_name"] for row in connection.execute(
        "SELECT i.indexrelid::regclass::text AS index_name "
        "FROM pg_index i JOIN pg_class t ON t.oid = i.indrelid "
        "JOIN pg_namespace n ON n.oid = t.relnamespace "
        "WHERE n.nspname = 'public' AND (NOT i.indisvalid OR NOT i.indisready)"
    ).fetchall())
    unvalidated_constraints = sorted(row["constraint_name"] for row in connection.execute(
        "SELECT c.conname AS constraint_name FROM pg_constraint c "
        "JOIN pg_class t ON t.oid = c.conrelid "
        "JOIN pg_namespace n ON n.oid = t.relnamespace "
        "WHERE n.nspname = 'public' AND NOT c.convalidated"
    ).fetchall())
    missing = {
        "tables": sorted(contract["tables"] - tables),
        "indexes": sorted(contract["indexes"] - indexes),
        "sequences": sorted(contract["sequences"] - sequences),
        "columns": [f"{table}.{column}" for table, column in sorted(contract["columns"] - columns)],
        "constraints": missing_constraints,
    }
    passed = not any(missing.values()) and not invalid_indexes and not unvalidated_constraints
    return {
        "mode": "READ_ONLY_SCHEMA_POSTFLIGHT_OBJECT_PRESENCE",
        "status": "PASS" if passed else "FAIL",
        "scope": "public schema; migration-derived object names, added columns, named ALTER constraints, and catalog validity",
        "migration_count": contract["migration_count"],
        "expected_object_counts": {
            "tables": len(contract["tables"]), "indexes": len(contract["indexes"]),
            "sequences": len(contract["sequences"]), "added_columns": len(contract["columns"]),
            "named_constraints": len(contract["constraints"]),
        },
        "missing_tables": missing["tables"],
        "missing_indexes": missing["indexes"],
        "missing_sequences": missing["sequences"],
        "missing_columns": missing["columns"],
        "missing_constraints": missing["constraints"],
        "invalid_indexes": invalid_indexes,
        "unvalidated_constraints": unvalidated_constraints,
        "limitations": [
            "does not compare column types, nullability, defaults, or generated expressions",
            "does not compare index definitions, predicates, uniqueness, or included columns",
            "does not compare inline constraints, foreign-key targets, triggers, functions, ownership, or ACLs",
            "extra objects are reported by separate inventory/role audits and are not rejected here",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN", ""))
    args = parser.parse_args(argv)
    try:
        from scripts.audit_onchain_postgres_roles import open_postgres_readonly
        from scripts.production_db_connection_acceptance import validate_dsn_metadata
    except ModuleNotFoundError as exc:
        if exc.name != "scripts":
            raise
        from audit_onchain_postgres_roles import open_postgres_readonly
        from production_db_connection_acceptance import validate_dsn_metadata
    metadata = validate_dsn_metadata("POSTGRES_DSN", args.postgres_dsn)
    contract = collect_schema_contract()
    connection = open_postgres_readonly(args.postgres_dsn)
    try:
        assert_production_connection_identity(connection, metadata)
        report = audit_postgres_schema(connection, contract)
    finally:
        connection.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
