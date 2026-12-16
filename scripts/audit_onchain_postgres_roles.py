#!/usr/bin/env python3
"""Read-only acceptance audit for Layer 1 and publication PostgreSQL roles.

Requires explicit migration-owner and application-role names. It never grants,
revokes, alters ownership, applies migrations, or mutates database state.
"""
from __future__ import annotations

import argparse
import json
import os

ASSOCIATION_TABLES = ("layer1_onchain_project_domain_associations",)
UNUSED_TABLES = ()
IDENTITY_PROOF_TABLES = ("layer1_identity_proofs",)
ONCHAIN_APPEND_ONLY_TABLES = (
    "layer1_onchain_asset_mappings",
    "layer1_onchain_observations",
    "layer1_onchain_ingestion_page_acceptances",
    "layer1_onchain_ingestion_page_acceptance_lifecycle",
    "layer1_onchain_project_domain_association_events",
)
ONCHAIN_MUTABLE_TABLES = (
    "layer1_onchain_ingestion_checkpoints",
    "layer1_onchain_ingestion_pages",
    "layer1_onchain_transfer_events",
    "layer1_onchain_ingestion_blocks",
    "layer1_onchain_solana_slot_journal",
    "layer1_onchain_solana_quarantine",
    "layer1_onchain_provider_quota_buckets",
    "layer1_onchain_provider_request_buckets",
)
WORKER_LEASE_TABLES = ("layer1_onchain_worker_leases",)
PUBLICATION_TABLES = (
    "layer1_event_lifecycle",
    "layer1_event_revisions",
    "layer1_event_transitions",
    "layer1_research_package_versions",
    "editorial_brief_versions",
    "content_draft_versions",
    "content_draft_validation_results",
    "visual_validation_results",
    "image_generation_artifacts",
    "opportunity_decisions",
    "layer1_claim_verification_runs",
    "publication_attempts",
    "publication_authorizations",
    "publication_quota_reservations",
    "publication_reconciliation_events",
    "publication_media_upload_intents",
    "publication_media_upload_receipts",
    "publication_acceptance_receipts",
    "posts",
    "post_analytics",
    "metrics",
    "runs",
)
LEASE_TABLES = ("layer1_run_lease",)
DELETE_ALLOWED_TABLES = set(LEASE_TABLES) | set(IDENTITY_PROOF_TABLES)
AUDIT_TABLES = (
    ASSOCIATION_TABLES + ONCHAIN_APPEND_ONLY_TABLES + ONCHAIN_MUTABLE_TABLES
    + IDENTITY_PROOF_TABLES + PUBLICATION_TABLES + LEASE_TABLES + WORKER_LEASE_TABLES + UNUSED_TABLES
    + ("layer1_runs", "layer1_schema_migrations")
)
AUDIT_SEQUENCES = (
    "content_draft_validation_sequence_seq", "layer1_event_transitions_transition_id_seq",
    "layer1_onchain_project_domain_association_events_event_id_seq",
    "metrics_id_seq", "post_analytics_id_seq", "posts_id_seq",
    "publication_attempts_id_seq", "runs_id_seq", "visual_validation_sequence_seq",
)
REQUIRED_TABLE_PRIVILEGES = {
    **{name: {"SELECT", "INSERT"} for name in ASSOCIATION_TABLES},
    **{name: {"SELECT", "INSERT"} for name in ONCHAIN_APPEND_ONLY_TABLES},
    **{name: {"SELECT", "INSERT", "UPDATE"} for name in ONCHAIN_MUTABLE_TABLES},
    **{name: {"SELECT", "INSERT", "UPDATE", "DELETE"} for name in IDENTITY_PROOF_TABLES},
    **{name: {"SELECT", "INSERT", "UPDATE"} for name in WORKER_LEASE_TABLES},
    "layer1_event_lifecycle": {"SELECT", "INSERT", "UPDATE"},
    "layer1_event_revisions": {"SELECT", "INSERT"},
    "layer1_event_transitions": {"SELECT", "INSERT"},
    "layer1_research_package_versions": {"SELECT", "INSERT"},
    "editorial_brief_versions": {"SELECT", "INSERT"},
    "content_draft_versions": {"SELECT", "INSERT"},
    "content_draft_validation_results": {"SELECT", "INSERT"},
    "visual_validation_results": {"SELECT", "INSERT"},
    "image_generation_artifacts": {"SELECT", "INSERT"},
    "opportunity_decisions": {"SELECT", "INSERT"},
    "layer1_claim_verification_runs": {"SELECT", "INSERT"},
    "publication_attempts": {"SELECT", "INSERT", "UPDATE"},
    "publication_authorizations": {"SELECT", "INSERT"},
    "publication_quota_reservations": {"SELECT", "INSERT", "UPDATE"},
    "publication_reconciliation_events": {"INSERT"},
    "publication_media_upload_intents": {"SELECT", "INSERT", "UPDATE"},
    "publication_media_upload_receipts": {"SELECT", "INSERT"},
    "publication_acceptance_receipts": {"SELECT", "INSERT"},
    "posts": {"SELECT", "INSERT"},
    "post_analytics": {"SELECT", "INSERT", "UPDATE"},
    "metrics": {"INSERT"},
    "runs": {"INSERT"},
    "layer1_run_lease": {"SELECT", "INSERT", "DELETE"},
    "layer1_runs": {"SELECT", "INSERT", "UPDATE"},
    "layer1_schema_migrations": {"SELECT"},
}
UPDATE_ALLOWED_TABLES = {
    table for table, privileges in REQUIRED_TABLE_PRIVILEGES.items()
    if "UPDATE" in privileges
}



def audit_association_role_boundary(
    connection, *, migration_role: str, migration_login_role: str, application_role: str
):
    """Audit migration, application, and ownership role boundaries."""
    if not isinstance(migration_role, str) or not migration_role.strip():
        raise ValueError("an explicit migration-owner role is required")
    if not isinstance(migration_login_role, str) or not migration_login_role.strip():
        raise ValueError("an explicit migration-login role is required")
    if not isinstance(application_role, str) or not application_role.strip():
        raise ValueError("an explicit application role is required")
    migration_role = migration_role.strip()
    migration_login_role = migration_login_role.strip()
    application_role = application_role.strip()
    if len({migration_role, migration_login_role, application_role}) != 3:
        raise ValueError("migration-owner, migration-login, and application roles must be distinct")

    roles = connection.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(%s)",
        ([migration_role, migration_login_role, application_role],),
    ).fetchall()
    role_info = {row["rolname"]: dict(row) for row in roles}
    missing = sorted({migration_role, migration_login_role, application_role} - set(role_info))
    if missing:
        raise ValueError("required PostgreSQL role(s) do not exist: " + ", ".join(missing))

    can_assume_owner = connection.execute(
        "SELECT pg_has_role(%s, %s, 'MEMBER') AS is_member",
        (application_role, migration_role),
    ).fetchone()["is_member"]
    migration_login_can_set = connection.execute(
        "SELECT pg_has_role(%s, %s, 'SET') AS can_set",
        (migration_login_role, migration_role),
    ).fetchone()["can_set"]
    schema_privileges = connection.execute(
        "SELECT has_schema_privilege(%s, current_schema(), 'USAGE') AS can_usage, "
        "has_schema_privilege(%s, current_schema(), 'CREATE') AS can_create, "
        "has_schema_privilege(%s, current_schema(), 'CREATE') AS migration_role_schema_create, "
        "has_schema_privilege(%s, current_schema(), 'USAGE') AS migration_login_schema_usage, "
        "has_schema_privilege(%s, current_schema(), 'CREATE') AS migration_login_schema_create",
        (application_role, application_role, migration_role, migration_login_role, migration_login_role),
    ).fetchone()
    schema_usage = schema_privileges["can_usage"]
    schema_create = schema_privileges["can_create"]
    migration_role_schema_create = schema_privileges["migration_role_schema_create"]
    migration_login_schema_usage = schema_privileges["migration_login_schema_usage"]
    migration_login_schema_create = schema_privileges["migration_login_schema_create"]

    public_acl_rows = connection.execute(
        """SELECT 'schema' AS object_type, n.nspname AS object_name, a.privilege_type
           FROM pg_namespace n
           CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl, acldefault('n'::"char", n.nspowner))) a
           WHERE n.nspname = current_schema() AND a.grantee = 0
           UNION ALL
           SELECT CASE WHEN c.relkind = 'S' THEN 'sequence' ELSE 'table' END AS object_type,
                  c.relname AS object_name, a.privilege_type
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN LATERAL aclexplode(COALESCE(
               c.relacl, acldefault(CASE WHEN c.relkind = 'S' THEN 'S'::"char" ELSE 'r'::"char" END, c.relowner)
           )) a
           WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'S')
             AND a.grantee = 0
           ORDER BY object_type, object_name, privilege_type"""
    ).fetchall()
    public_acl_violations = [
        dict(row) for row in public_acl_rows
        if row["object_type"] != "schema" or row["privilege_type"] != "USAGE"
    ]
    default_public_rows = connection.execute(
        """SELECT pg_get_userbyid(d.defaclrole) AS owner_role,
                  d.defaclobjtype AS object_type, a.privilege_type
           FROM pg_default_acl d
           CROSS JOIN LATERAL aclexplode(d.defaclacl) a
           WHERE (d.defaclnamespace = 0 OR d.defaclnamespace = (
               SELECT oid FROM pg_namespace WHERE nspname = current_schema()
           ))
             AND d.defaclobjtype IN ('r', 'S') AND a.grantee = 0
           ORDER BY owner_role, object_type, privilege_type"""
    ).fetchall()
    default_public_violations = [dict(row) for row in default_public_rows]
    application_default_rows = connection.execute(
        """SELECT pg_get_userbyid(d.defaclrole) AS owner_role,
                  d.defaclobjtype AS object_type, a.privilege_type
           FROM pg_default_acl d
           CROSS JOIN LATERAL aclexplode(d.defaclacl) a
           WHERE (d.defaclnamespace = 0 OR d.defaclnamespace = (
               SELECT oid FROM pg_namespace WHERE nspname = current_schema()
           ))
             AND d.defaclobjtype IN ('r', 'S')
             AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %s)
           ORDER BY owner_role, object_type, privilege_type""",
        (application_role,),
    ).fetchall()
    application_default_violations = [
        dict(row) for row in application_default_rows
        if row["object_type"] == "r"
        or (row["object_type"] == "S" and row["privilege_type"] not in {"SELECT", "USAGE"})
    ]

    rows = connection.execute(
        """SELECT c.relname AS table_name,
                  pg_get_userbyid(c.relowner) AS owner,
                  has_table_privilege(%s, c.oid, 'SELECT') AS can_select,
                  has_table_privilege(%s, c.oid, 'INSERT') AS can_insert,
                  has_table_privilege(%s, c.oid, 'UPDATE') AS can_update,
                  has_table_privilege(%s, c.oid, 'DELETE') AS can_delete,
                  has_table_privilege(%s, c.oid, 'TRUNCATE') AS can_truncate,
                  has_table_privilege(%s, c.oid, 'REFERENCES') AS can_references,
                  has_table_privilege(%s, c.oid, 'TRIGGER') AS can_trigger
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema()
             AND c.relkind IN ('r', 'p')
             AND c.relname = ANY(%s)
           ORDER BY c.relname""",
        (application_role, application_role, application_role, application_role,
         application_role, application_role, application_role, list(AUDIT_TABLES)),
    ).fetchall()
    by_name = {row["table_name"]: dict(row) for row in rows}
    unclassified_rows = connection.execute(
        """SELECT c.relname AS table_name,
                  concat_ws(',',
                    CASE WHEN has_table_privilege(%s, c.oid, 'SELECT') THEN 'SELECT' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'INSERT') THEN 'INSERT' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'UPDATE') THEN 'UPDATE' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'DELETE') THEN 'DELETE' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'TRUNCATE') THEN 'TRUNCATE' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'REFERENCES') THEN 'REFERENCES' END,
                    CASE WHEN has_table_privilege(%s, c.oid, 'TRIGGER') THEN 'TRIGGER' END
                  ) AS privileges
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema()
             AND c.relkind IN ('r', 'p')
             AND c.relname <> ALL(%s)
             AND (
               has_table_privilege(%s, c.oid, 'SELECT')
               OR has_table_privilege(%s, c.oid, 'INSERT')
               OR has_table_privilege(%s, c.oid, 'UPDATE')
               OR has_table_privilege(%s, c.oid, 'DELETE')
               OR has_table_privilege(%s, c.oid, 'TRUNCATE')
               OR has_table_privilege(%s, c.oid, 'REFERENCES')
               OR has_table_privilege(%s, c.oid, 'TRIGGER')
             )
           ORDER BY c.relname""",
        (application_role, application_role, application_role, application_role,
         application_role, application_role, application_role, list(AUDIT_TABLES),
         application_role, application_role, application_role, application_role,
         application_role, application_role, application_role),
    ).fetchall()
    findings = [
        {
            "status": "FAIL",
            "violation": "UNCLASSIFIED_APPLICATION_TABLE_PRIVILEGE:"
                + row["table_name"] + ":" + row["privileges"],
        }
        for row in unclassified_rows
    ]
    for role_name in (migration_role, migration_login_role, application_role):
        role = role_info[role_name]
        elevated_flags = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls")
        for flag in elevated_flags:
            if role[flag]:
                findings.append({
                    "status": "FAIL",
                    "violation": f"ROLE_HAS_ELEVATED_PRIVILEGE:{role_name}:{flag}",
                })
                if role_name == migration_login_role:
                    findings.append({"status": "FAIL", "violation": "MIGRATION_LOGIN_ROLE_ELEVATED"})
        if role_name == migration_role and role["rolcanlogin"]:
            findings.append({"status": "FAIL", "violation": "MIGRATION_ROLE_MUST_NOT_LOGIN"})
        if role_name == migration_login_role and not role["rolcanlogin"]:
            findings.append({"status": "FAIL", "violation": "MIGRATION_LOGIN_ROLE_MUST_LOGIN"})
        if role_name == application_role and not role["rolcanlogin"]:
            findings.append({"status": "FAIL", "violation": "APPLICATION_ROLE_MUST_LOGIN"})
    for table in AUDIT_TABLES:
        row = by_name.get(table)
        if row is None:
            findings.append({"table": table, "status": "MISSING_TABLE"})
            continue
        violations = []
        if row["owner"] != migration_role:
            violations.append("OWNER_NOT_MIGRATION_ROLE")
        actual = {privilege for privilege, key in (
            ("SELECT", "can_select"), ("INSERT", "can_insert"),
            ("UPDATE", "can_update"), ("DELETE", "can_delete"),
        ) if row[key]}
        missing_privileges = sorted(REQUIRED_TABLE_PRIVILEGES[table] - actual)
        if missing_privileges:
            violations.append("MISSING_REQUIRED_PRIVILEGES:" + ",".join(missing_privileges))
        if row["can_delete"] and table not in DELETE_ALLOWED_TABLES:
            violations.append("APPLICATION_ROLE_CAN_DELETE")
        if row["can_truncate"]:
            violations.append("APPLICATION_ROLE_CAN_TRUNCATE")
        if row["can_references"]:
            violations.append("APPLICATION_ROLE_CAN_REFERENCES")
        if row["can_trigger"]:
            violations.append("APPLICATION_ROLE_CAN_CREATE_TRIGGER")
        if row["can_update"] and table not in UPDATE_ALLOWED_TABLES:
            violations.append("APPLICATION_ROLE_CAN_UPDATE_IMMUTABLE_TABLE")
        findings.append({
            "table": table,
            "owner": row["owner"],
            "required_privileges": sorted(REQUIRED_TABLE_PRIVILEGES[table]),
            "application_privileges": sorted(actual),
            "application_can_select": bool(row["can_select"]),
            "application_can_insert": bool(row["can_insert"]),
            "application_can_update": bool(row["can_update"]),
            "application_can_delete": bool(row["can_delete"]),
            "application_can_truncate": bool(row["can_truncate"]),
            "application_can_references": bool(row["can_references"]),
            "application_can_trigger": bool(row["can_trigger"]),
            "violations": violations,
            "status": "PASS" if not violations else "FAIL",
        })

    sequence_rows = connection.execute(
        """SELECT c.relname AS sequence_name,
                  pg_get_userbyid(c.relowner) AS owner,
                  has_sequence_privilege(%s, c.oid, 'USAGE') AS can_usage,
                  has_sequence_privilege(%s, c.oid, 'SELECT') AS can_select,
                  has_sequence_privilege(%s, c.oid, 'UPDATE') AS can_update
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = current_schema() AND c.relkind = 'S'
           ORDER BY c.relname""",
        (application_role, application_role, application_role),
    ).fetchall()
    sequence_by_name = {row["sequence_name"]: dict(row) for row in sequence_rows}
    sequences = []
    for sequence_name in AUDIT_SEQUENCES:
        row = sequence_by_name.get(sequence_name)
        if row is None:
            sequences.append({"sequence": sequence_name, "status": "MISSING_SEQUENCE"})
            continue
        violations = []
        if row["owner"] != migration_role:
            violations.append("OWNER_NOT_MIGRATION_ROLE")
        if not row["can_usage"]:
            violations.append("APPLICATION_ROLE_MISSING_SEQUENCE_USAGE")
        if not row["can_select"]:
            violations.append("APPLICATION_ROLE_MISSING_SEQUENCE_SELECT")
        if row["can_update"]:
            violations.append("APPLICATION_ROLE_CAN_SET_SEQUENCE_VALUE")
        sequences.append({
            "sequence": row["sequence_name"], "owner": row["owner"],
            "application_can_usage": bool(row["can_usage"]),
            "application_can_select": bool(row["can_select"]),
            "application_can_update": bool(row["can_update"]),
            "violations": violations, "status": "PASS" if not violations else "FAIL",
        })

    if can_assume_owner:
        findings.append({"status": "FAIL", "violation": "APPLICATION_ROLE_IS_MEMBER_OF_MIGRATION_OWNER"})
    if schema_create:
        findings.append({"status": "FAIL", "violation": "APPLICATION_ROLE_CAN_CREATE_IN_SCHEMA"})
    if not migration_role_schema_create:
        findings.append({"status": "FAIL", "violation": "MIGRATION_ROLE_MISSING_SCHEMA_CREATE"})
    if not migration_login_can_set:
        findings.append({"status": "FAIL", "violation": "MIGRATION_LOGIN_CANNOT_SET_MIGRATOR"})
    if not migration_login_schema_usage:
        findings.append({"status": "FAIL", "violation": "MIGRATION_LOGIN_MISSING_SCHEMA_USAGE"})
    if migration_login_schema_create:
        findings.append({"status": "FAIL", "violation": "MIGRATION_LOGIN_HAS_DIRECT_SCHEMA_CREATE"})
    for row in public_acl_violations:
        findings.append({
            "status": "FAIL",
            "violation": "PUBLIC_OBJECT_GRANT:" + ":".join(
                (row["object_type"], row["object_name"], row["privilege_type"])
            ),
        })
    for row in default_public_violations:
        findings.append({
            "status": "FAIL",
            "violation": "PUBLIC_DEFAULT_GRANT:" + ":".join(
                (row["owner_role"], row["object_type"], row["privilege_type"])
            ),
        })
    for row in application_default_violations:
        findings.append({
            "status": "FAIL",
            "violation": "APPLICATION_DEFAULT_GRANT:" + ":".join(
                (row["owner_role"], row["object_type"], row["privilege_type"])
            ),
        })
    passed = (
        len([item for item in findings if "table" in item]) == len(AUDIT_TABLES)
        and all(item.get("status") == "PASS" for item in findings)
        and all(item["status"] == "PASS" for item in sequences)
        and not can_assume_owner and schema_usage and not schema_create
    )
    return {
        "mode": "READ_ONLY_ROLE_ACCEPTANCE_AUDIT",
        "migration_role": migration_role,
        "migration_login_role": migration_login_role,
        "application_role": application_role,
        "role_attributes": {
            name: {
                "superuser": bool(role_info[name]["rolsuper"]),
                "createdb": bool(role_info[name]["rolcreatedb"]),
                "createrole": bool(role_info[name]["rolcreaterole"]),
                "replication": bool(role_info[name]["rolreplication"]),
                "bypassrls": bool(role_info[name]["rolbypassrls"]),
                "can_login": bool(role_info[name]["rolcanlogin"]),
            }
            for name in (migration_role, migration_login_role, application_role)
        },
        "application_is_member_of_migration_role": bool(can_assume_owner),
        "migration_login_can_set_migration_role": bool(migration_login_can_set),
        "migration_role_can_create_in_schema": bool(migration_role_schema_create),
        "migration_login_can_use_schema": bool(migration_login_schema_usage),
        "migration_login_can_create_in_schema": bool(migration_login_schema_create),
        "application_can_use_schema": bool(schema_usage),
        "application_can_create_in_schema": bool(schema_create),
        "public_acl": [dict(row) for row in public_acl_rows],
        "public_default_table_sequence_privileges": [dict(row) for row in default_public_rows],
        "application_default_table_sequence_privileges": [dict(row) for row in application_default_rows],
        "status": "PASS" if passed else "FAIL",
        "tables": findings,
        "sequences": sequences,
    }


def open_postgres_readonly(dsn: str):
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("an explicit PostgreSQL DSN is required")
    from pathlib import Path
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import dict_row
    options = conninfo_to_dict(dsn.strip())
    if options.get("sslmode") != "verify-full":
        raise ValueError("PostgreSQL audit connections require sslmode=verify-full")
    ca_bundle = options.get("sslrootcert") or os.environ.get("PGSSLROOTCERT")
    if not ca_bundle or not Path(ca_bundle).is_file():
        raise ValueError("PostgreSQL audit connections require an existing sslrootcert CA bundle file")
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
    parser.add_argument("--migration-login-role", default="binance_publisher_migration_login")
    parser.add_argument("--application-role", required=True)
    args = parser.parse_args(argv)
    connection = open_postgres_readonly(args.postgres_dsn)
    try:
        report = audit_association_role_boundary(
            connection, migration_role=args.migration_role,
            migration_login_role=args.migration_login_role,
            application_role=args.application_role,
        )
    finally:
        connection.close()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
