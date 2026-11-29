#!/usr/bin/env python3
"""Read-only acceptance audit for Module 9 association-table PostgreSQL roles.

Requires explicit migration-owner and application-role names. It never grants,
revokes, alters ownership, applies migrations, or mutates database state.
"""
from __future__ import annotations

import argparse
import json
import os

ASSOCIATION_TABLES = (
    "layer1_onchain_project_domain_associations",
    "layer1_onchain_project_domain_association_events",
)


def audit_association_role_boundary(connection, *, migration_role: str, application_role: str):
    if not isinstance(migration_role, str) or not migration_role.strip():
        raise ValueError("an explicit migration-owner role is required")
    if not isinstance(application_role, str) or not application_role.strip():
        raise ValueError("an explicit application role is required")
    migration_role = migration_role.strip()
    application_role = application_role.strip()
    if migration_role == application_role:
        raise ValueError("migration-owner and application roles must be distinct")

    roles = connection.execute(
        "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
        ([migration_role, application_role],),
    ).fetchall()
    existing = {row["rolname"] for row in roles}
    missing = sorted({migration_role, application_role} - existing)
    if missing:
        raise ValueError("required PostgreSQL role(s) do not exist: " + ", ".join(missing))

    can_assume_owner = connection.execute(
        "SELECT pg_has_role(%s, %s, 'MEMBER') AS is_member",
        (application_role, migration_role),
    ).fetchone()["is_member"]

    rows = connection.execute(
        """SELECT c.relname AS table_name,
                  pg_get_userbyid(c.relowner) AS owner,
                  has_table_privilege(%s, c.oid, 'UPDATE') AS can_update,
                  has_table_privilege(%s, c.oid, 'DELETE') AS can_delete,
                  has_table_privilege(%s, c.oid, 'TRUNCATE') AS can_truncate
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema()
             AND c.relkind IN ('r', 'p')
             AND c.relname = ANY(%s)
           ORDER BY c.relname""",
        (application_role, application_role, application_role, list(ASSOCIATION_TABLES)),
    ).fetchall()
    by_name = {row["table_name"]: dict(row) for row in rows}
    findings = []
    for table in ASSOCIATION_TABLES:
        row = by_name.get(table)
        if row is None:
            findings.append({"table": table, "status": "MISSING_TABLE"})
            continue
        violations = []
        if row["owner"] != migration_role:
            violations.append("OWNER_NOT_MIGRATION_ROLE")
        if row["can_update"]:
            violations.append("APPLICATION_ROLE_CAN_UPDATE")
        if row["can_delete"]:
            violations.append("APPLICATION_ROLE_CAN_DELETE")
        if row["can_truncate"]:
            violations.append("APPLICATION_ROLE_CAN_TRUNCATE")
        findings.append({
            "table": table,
            "owner": row["owner"],
            "application_can_update": bool(row["can_update"]),
            "application_can_delete": bool(row["can_delete"]),
            "application_can_truncate": bool(row["can_truncate"]),
            "violations": violations,
            "status": "PASS" if not violations else "FAIL",
        })
    if can_assume_owner:
        findings.append({"status": "FAIL", "violation": "APPLICATION_ROLE_IS_MEMBER_OF_MIGRATION_OWNER"})
    passed = len(findings) == len(ASSOCIATION_TABLES) and all(
        item.get("status") == "PASS" for item in findings
    ) and not can_assume_owner
    return {
        "mode": "READ_ONLY_ROLE_ACCEPTANCE_AUDIT",
        "migration_role": migration_role,
        "application_role": application_role,
        "application_is_member_of_migration_role": bool(can_assume_owner),
        "status": "PASS" if passed else "FAIL",
        "tables": findings,
    }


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
    parser.add_argument("--postgres-dsn", default=os.environ.get("POSTGRES_DSN", ""))
    parser.add_argument("--migration-role", required=True)
    parser.add_argument("--application-role", required=True)
    args = parser.parse_args(argv)
    connection = open_postgres_readonly(args.postgres_dsn)
    try:
        report = audit_association_role_boundary(
            connection, migration_role=args.migration_role,
            application_role=args.application_role,
        )
    finally:
        connection.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
