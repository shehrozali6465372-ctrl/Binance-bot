#!/usr/bin/env python3
"""Read-only external-runner acceptance for production Neon runtime and backup DSNs."""
from __future__ import annotations

import errno
import json
import os
import re
import socket
import sys
from urllib.parse import parse_qs, unquote, urlsplit

EXPECTED_DATABASE = "binance_publisher_production"
EXPECTED_HOST = "ep-aged-breeze-bi2hrvmm.c-5.ap-southeast-1.aws.neon.tech"
# Only database-owner identities explicitly used by the checked-in Neon
# bootstrap and production role-handoff paths are trusted. Never trust the
# database owner merely because pg_database reports it as owner.
APPROVED_DATABASE_OWNER_ROLES = frozenset({"neondb_owner", "binance_publisher_owner"})
EXPECTED_ROLE_BY_SECRET = {
    "POSTGRES_DSN": "binance_publisher_app",
    "ANNOUNCEMENT_DATABASE_URL": "binance_announcement_importer_prod",
    "BINANCE_ANNOUNCEMENT_DATABASE_URL": "binance_announcement_worker",
    "BACKUP_POSTGRES_DSN": "binance_backup_reader",
}
# Explicit per-secret targets prevent an implicit assumption that all runtime
# roles share one endpoint. The 2026-12-11 production bootstrap consolidated
# the publisher and CMS ledgers into this production-only database.
EXPECTED_TARGET_BY_SECRET = {
    "POSTGRES_DSN": {"database": EXPECTED_DATABASE, "host": EXPECTED_HOST},
    "ANNOUNCEMENT_DATABASE_URL": {"database": EXPECTED_DATABASE, "host": EXPECTED_HOST},
    "BINANCE_ANNOUNCEMENT_DATABASE_URL": {"database": EXPECTED_DATABASE, "host": EXPECTED_HOST},
    "BACKUP_POSTGRES_DSN": {"database": EXPECTED_DATABASE, "host": EXPECTED_HOST},
}
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
SEQUENCE_PRIVILEGES = ("USAGE", "SELECT", "UPDATE")
CMS_EVENTS = "binance_announcement_events"
CMS_RECEIPTS = "binance_announcement_receipt_observations"
CMS_WORKER_STATE = "binance_announcement_worker_state"
CMS_EVENT_SEQUENCE = "binance_announcement_events_id_seq"
EXPECTED_RELATION_OWNER = "binance_publisher_migrator"
SAFE_ERROR_TERMS = frozenset({
    "address", "authentication", "binding", "certificate", "channel", "client",
    "closed", "conf", "connect", "connecting", "connection", "could", "database", "denied",
    "does", "eof", "error", "exist", "failed", "failure", "family", "host",
    "hostaddr", "invalid", "many", "name", "network", "no", "not", "option",
    "operation", "password", "permitted", "pg_hba", "policy", "port", "protocol",
    "refused", "resolution", "reset", "role", "route", "server", "service",
    "socket", "ssl", "supported", "temporary", "the", "timed", "timeout",
    "tls", "to", "too", "translate", "unavailable", "unreachable", "unsupported",
    "verify", "verification",
    "assign", "requested", "resource", "exhausted", "buffer", "permitted",
})


def safe_exception_diagnostics(exc: Exception) -> list[dict[str, object]]:
    """Return exception-chain types, numeric codes, and boolean message flags only."""
    diagnostics: list[dict[str, object]] = []
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen and len(diagnostics) < 4:
        seen.add(id(current))
        messages = [str(current).lower()]
        diag = getattr(current, "diag", None)
        if diag is not None:
            for attribute in ("message_primary", "message_detail", "message_hint", "context"):
                value = getattr(diag, attribute, None)
                if isinstance(value, str):
                    messages.append(value.lower())
        message = " ".join(messages)
        errno_value = getattr(current, "errno", None)
        if not isinstance(errno_value, int):
            errno_value = None
        sqlstate = getattr(current, "sqlstate", None)
        if not (isinstance(sqlstate, str) and len(sqlstate) == 5 and sqlstate.isalnum()):
            sqlstate = None
        message_terms = sorted(set(re.findall(r"[a-z0-9_]+", message)) & SAFE_ERROR_TERMS)
        candidate_count = getattr(current, "ipv4_candidate_count", None)
        attempted_count = getattr(current, "ipv4_attempted_count", None)
        missing_module = getattr(current, "name", None)
        if not (isinstance(missing_module, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,63}", missing_module)):
            missing_module = None
        diagnostics.append({
            "exception_type": type(current).__name__,
            "missing_module": missing_module,
            "errno": errno_value,
            "sqlstate": sqlstate,
            "ipv4_candidate_count": candidate_count if isinstance(candidate_count, int) else None,
            "ipv4_attempted_count": attempted_count if isinstance(attempted_count, int) else None,
            "message_terms": message_terms,
            "flags": {
                "connection": "connection" in message or "connect" in message,
                "network_unreachable": any(token in message for token in ("network is unreachable", "network unreachable", "no route to host")),
                "timeout": any(token in message for token in ("timed out", "timeout expired", "operation timed out")),
                "connection_refused": "connection refused" in message,
                "tls": any(token in message for token in ("ssl", "tls", "certificate")),
                "authentication": any(token in message for token in ("authentication", "password")),
                "channel_binding": "channel binding" in message,
                "dns": any(token in message for token in ("could not translate host name", "name or service not known", "name resolution")),
                "server_policy": any(token in message for token in ("pg_hba.conf", "not allowed to connect")),
                "permission": any(token in message for token in ("permission denied", "insufficient privilege")),
                "operation_not_permitted": "operation not permitted" in message,
                "connection_reset": any(token in message for token in ("connection reset", "server closed the connection", "eof detected")),
                "invalid_option": any(token in message for token in ("invalid connection option", "unknown connection option")),
            },
        })
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    return diagnostics


def classify_failure(exc: Exception) -> str:
    """Return a safe failure category; never return driver/server text or DSN data."""
    sqlstate = getattr(exc, "sqlstate", None)
    if isinstance(sqlstate, str) and len(sqlstate) == 5 and sqlstate.isalnum():
        code = sqlstate.upper()
        if code == "28P01":
            return "AUTHENTICATION_FAILED"
        if code == "3D000":
            return "DATABASE_NOT_FOUND"
        if code == "42501":
            return "INSUFFICIENT_PRIVILEGE"
        if code == "28000":
            return "AUTHORIZATION_OR_ROLE_REJECTED"
        if code.startswith("08"):
            return "CONNECTION_FAILURE"
        if code.startswith("42"):
            return "ACCEPTANCE_QUERY_OR_SCHEMA_FAILURE"
        if code.startswith("28"):
            return "AUTHENTICATION_OR_ROLE_FAILURE"

    for item in safe_exception_diagnostics(exc):
        code = item["errno"]
        if code in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            return "NETWORK_UNREACHABLE"
        if code == errno.ETIMEDOUT:
            return "NETWORK_TIMEOUT"
        if code == errno.ECONNREFUSED:
            return "TCP_CONNECTION_REFUSED"
        if code == errno.ECONNRESET:
            return "CONNECTION_RESET"
        if code in (errno.EACCES, errno.EPERM):
            return "NETWORK_POLICY_BLOCKED"
        if code == errno.EADDRNOTAVAIL:
            return "NETWORK_SOURCE_ADDRESS_UNAVAILABLE"
        if code == errno.EAFNOSUPPORT:
            return "ADDRESS_FAMILY_UNSUPPORTED"
        if code == errno.ENOBUFS:
            return "NETWORK_RESOURCE_EXHAUSTED"
        flags = item["flags"]
        if flags["network_unreachable"]:
            return "NETWORK_UNREACHABLE"
        if flags["timeout"]:
            return "NETWORK_TIMEOUT"
        if flags["connection_refused"]:
            return "TCP_CONNECTION_REFUSED"
        if flags["connection_reset"]:
            return "CONNECTION_RESET"
        if flags["tls"] and any(term in item["message_terms"] for term in ("certificate", "verify", "verification")):
            return "TLS_CERTIFICATE_VERIFICATION_FAILED"
        if flags["tls"]:
            return "TLS_HANDSHAKE_FAILED"
        if flags["authentication"]:
            return "AUTHENTICATION_FAILED"
        if flags["channel_binding"]:
            return "CHANNEL_BINDING_FAILED"
        if flags["dns"]:
            return "DNS_RESOLUTION_FAILED"
        if flags["server_policy"]:
            return "SERVER_ACCESS_POLICY_REJECTED"
        if flags["permission"]:
            return "INSUFFICIENT_PRIVILEGE"
        if flags["operation_not_permitted"]:
            return "NETWORK_POLICY_BLOCKED"
        if flags["invalid_option"]:
            return "CLIENT_CONNECTION_OPTION_REJECTED"

    message = str(exc).lower()
    safe_patterns = (
        ("password authentication failed", "AUTHENTICATION_FAILED"),
        ("certificate verify failed", "TLS_CERTIFICATE_VERIFICATION_FAILED"),
        ("certificate verification failed", "TLS_CERTIFICATE_VERIFICATION_FAILED"),
        ("channel binding", "CHANNEL_BINDING_FAILED"),
        ("could not translate host name", "DNS_RESOLUTION_FAILED"),
        ("name or service not known", "DNS_RESOLUTION_FAILED"),
        ("temporary failure in name resolution", "DNS_RESOLUTION_FAILED"),
        ("connection timed out", "NETWORK_TIMEOUT"),
        ("timeout expired", "NETWORK_TIMEOUT"),
        ("operation timed out", "NETWORK_TIMEOUT"),
        ("connection refused", "TCP_CONNECTION_REFUSED"),
        ("no route to host", "NETWORK_UNREACHABLE"),
        ("network is unreachable", "NETWORK_UNREACHABLE"),
        ("no ipv4 address", "DNS_RESOLUTION_FAILED"),
        ("no pg_hba.conf entry", "SERVER_ACCESS_POLICY_REJECTED"),
        ("not allowed to connect", "SERVER_ACCESS_POLICY_REJECTED"),
        ("database does not exist", "DATABASE_NOT_FOUND"),
        ("role does not exist", "ROLE_NOT_FOUND"),
        ("ssl error", "TLS_HANDSHAKE_FAILED"),
        ("ssl syscall", "TLS_HANDSHAKE_FAILED"),
        ("tls handshake", "TLS_HANDSHAKE_FAILED"),
    )
    for needle, category in safe_patterns:
        if needle in message:
            return category
    return "OPERATIONAL_ERROR_UNCLASSIFIED"


def system_ca_bundle_path() -> str:
    """Find the runner's OS-managed CA bundle for the bundled libpq client."""
    for candidate in (
        "/etc/ssl/certs/ca-certificates.crt",
        "/usr/lib/ssl/cert.pem",
    ):
        if os.path.isfile(candidate):
            return candidate
    raise RuntimeError("system CA certificate bundle is unavailable")


def resolve_ipv4_addresses(host: str) -> list[str]:
    """Resolve the approved host to IPv4 only; the DSN hostname remains for TLS verification."""
    entries = socket.getaddrinfo(
        host, 5432, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    return sorted({entry[4][0] for entry in entries})


def connect_with_ipv4_fallback(connect, dsn: str, addresses: list[str], **kwargs):
    """Use hostaddr for routing while retaining the DSN host for verify-full TLS identity.

    When libpq receives both host and hostaddr, hostaddr selects the network address
    while host remains available for verify-full certificate hostname verification.
    """
    if not addresses:
        raise OSError("approved production endpoint has no IPv4 address")
    retryable = {
        "NETWORK_UNREACHABLE", "NETWORK_TIMEOUT", "TCP_CONNECTION_REFUSED",
        "CONNECTION_FAILURE",
    }
    last_error = None
    attempted_count = 0
    for address in addresses:
        attempted_count += 1
        try:
            # libpq defaults to ~/.postgresql/root.crt, which is not provisioned
            # on ephemeral GitHub runners. Use the OS trust store without weakening
            # sslmode=verify-full or changing the DSN hostname used for TLS identity.
            return connect(dsn, hostaddr=address, sslrootcert=system_ca_bundle_path(), **kwargs), address
        except Exception as exc:
            try:
                exc.ipv4_candidate_count = len(addresses)
                exc.ipv4_attempted_count = attempted_count
            except Exception:
                pass
            if classify_failure(exc) not in retryable:
                raise
            last_error = exc
    assert last_error is not None
    raise last_error


def validate_dsn_metadata(secret_name: str, dsn: str) -> dict[str, str]:
    """Validate only non-secret DSN metadata; never include credentials in errors/results."""
    expected_role = EXPECTED_ROLE_BY_SECRET.get(secret_name)
    expected_target = EXPECTED_TARGET_BY_SECRET.get(secret_name)
    if expected_role is None or expected_target is None or not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("required production PostgreSQL DSN is missing")
    try:
        parsed = urlsplit(dsn.strip())
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
        username = unquote(parsed.username or "")
        database = unquote(parsed.path.lstrip("/"))
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except Exception:
        raise ValueError("production PostgreSQL DSN metadata is malformed") from None
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.fragment:
        raise ValueError("production DSN must be a PostgreSQL URL without fragments")
    if (username != expected_role or database != expected_target["database"]
            or host != expected_target["host"]):
        raise ValueError("production DSN role, database, or direct host does not match its approved target")
    if port not in {None, 5432}:
        raise ValueError("production DSN must use the standard PostgreSQL port")
    # libpq URI query parameters override authority components. Reject all
    # identity/routing aliases so the validated authority is the one used.
    routing_or_identity_keys = {"host", "port", "hostaddr", "service", "user", "dbname"}
    query_keys = {name.lower() for name in query}
    allowed_query_keys = {"sslmode", "channel_binding"}
    if ("-pooler" in host
            or routing_or_identity_keys.intersection(query_keys)
            or query_keys - allowed_query_keys):
        raise ValueError("production DSN contains an unapproved routing, identity, or connection override")
    if query.get("sslmode") != ["verify-full"]:
        raise ValueError("production DSN must require sslmode=verify-full")
    if query.get("channel_binding") != ["require"]:
        raise ValueError("production DSN must require channel_binding=require")
    return {
        "secret_name": secret_name,
        "role": expected_role,
        "database": database,
        "host": host,
        "sslmode": "verify-full",
        "channel_binding": "require",
    }


def role_security_violations(snapshot: dict) -> list[str]:
    violations = []
    if not snapshot.get("can_login"):
        violations.append("runtime role cannot LOGIN")
    for field in ("superuser", "createdb", "createrole", "replication", "bypassrls"):
        if snapshot.get(field):
            violations.append(f"runtime role has elevated attribute: {field}")
    if not snapshot.get("schema_usage"):
        violations.append("runtime role lacks public schema USAGE")
    if snapshot.get("schema_create"):
        violations.append("runtime role has public schema CREATE")
    for membership in snapshot.get("role_memberships", []):
        role_name = membership.get("role", "unknown") if isinstance(membership, dict) else str(membership)
        violations.append(f"runtime role has unexpected role membership: {role_name}")
    if snapshot.get("owns_relations"):
        violations.append("runtime role ownership of public tables or sequences is forbidden")
    return violations


def cms_privilege_violations(role: str, snapshot: dict) -> list[str]:
    if role == "binance_announcement_importer_prod":
        expected_tables = {
            CMS_EVENTS: {"SELECT"},
            CMS_RECEIPTS: {"SELECT"},
        }
        # Importer receives table-level SELECT on the complete two CMS ledgers;
        # column grants are therefore not a separate boundary for this role.
        expected_columns = None
        expected_sequences = {}
    elif role == "binance_announcement_worker":
        expected_tables = {
            CMS_EVENTS: {"INSERT"},
            CMS_RECEIPTS: {"INSERT"},
            CMS_WORKER_STATE: {"SELECT", "INSERT", "UPDATE"},
        }
        expected_columns = {
            CMS_EVENTS: {"id", "content_hash", "source_id", "observed_at"},
            CMS_RECEIPTS: {"content_hash", "observation_id"},
        }
        expected_sequences = {CMS_EVENT_SEQUENCE: {"USAGE"}}
    else:
        return ["CMS privilege policy does not recognize this runtime role"]

    violations = []
    actual_tables = snapshot.get("tables", {})
    for name in set(expected_tables) | set(actual_tables):
        actual = set(actual_tables.get(name, set()))
        expected = set(expected_tables.get(name, set()))
        if actual != expected:
            violations.append(f"CMS table privilege mismatch: {name}")
    actual_columns = snapshot.get("columns", {})
    if expected_columns is not None:
        for name in set(expected_columns) | set(actual_columns):
            actual = set(actual_columns.get(name, set()))
            expected = set(expected_columns.get(name, set()))
            if actual != expected:
                violations.append(f"CMS column SELECT mismatch: {name}")
    actual_sequences = snapshot.get("sequences", {})
    for name in set(expected_sequences) | set(actual_sequences):
        actual = set(actual_sequences.get(name, set()))
        expected = set(expected_sequences.get(name, set()))
        if actual != expected:
            violations.append(f"CMS sequence privilege mismatch: {name}")
    return violations


def cms_receipt_verification_errors(keyring: dict, trusted_ids: set, active_id: str) -> list[str]:
    """Check Node signer and importer verifier share a provisioned active key, without exposing it."""
    errors = []
    if not keyring:
        errors.append("CMS receipt keyring is empty")
    if not active_id or active_id not in keyring:
        errors.append("CMS active receipt key is absent from the keyring")
    if active_id not in trusted_ids:
        errors.append("CMS active receipt key is not trusted by the importer")
    if not trusted_ids.issubset(keyring):
        errors.append("CMS trusted receipt IDs include unprovisioned keys")
    for key_id, key in keyring.items():
        if not isinstance(key_id, str) or not key_id or not isinstance(key, bytes) or len(key) < 32:
            errors.append("CMS receipt keyring contains an invalid key entry")
            break
    return errors


def publisher_privilege_violations(snapshot: dict) -> list[str]:
    """Compare the publisher role to the repository's checked-in exact ACL contract."""
    if __package__:
        from scripts.audit_onchain_postgres_roles import AUDIT_SEQUENCES, AUDIT_TABLES, REQUIRED_TABLE_PRIVILEGES
    else:
        from audit_onchain_postgres_roles import AUDIT_SEQUENCES, AUDIT_TABLES, REQUIRED_TABLE_PRIVILEGES

    violations = []
    actual_tables = snapshot.get("tables", {})
    for name in set(AUDIT_TABLES) | set(actual_tables):
        actual = set(actual_tables.get(name, set()))
        expected = set(REQUIRED_TABLE_PRIVILEGES.get(name, set()))
        if actual != expected:
            violations.append(f"publisher table privilege mismatch: {name}")
    actual_sequences = snapshot.get("sequences", {})
    expected_sequences = {name: {"SELECT", "USAGE"} for name in AUDIT_SEQUENCES}
    for name in set(expected_sequences) | set(actual_sequences):
        actual = set(actual_sequences.get(name, set()))
        expected = set(expected_sequences.get(name, set()))
        if actual != expected:
            violations.append(f"publisher sequence privilege mismatch: {name}")
    return violations


def backup_reader_privilege_violations(snapshot: dict) -> list[str]:
    """Require the backup reader to have SELECT only across every public relation."""
    table_names = set(snapshot.get("table_names", set()))
    sequence_names = set(snapshot.get("sequence_names", set()))
    if not table_names:
        return ["backup-reader public table inventory is empty"]

    violations = []
    actual_tables = snapshot.get("tables", {})
    for name in sorted(table_names | set(actual_tables)):
        actual = set(actual_tables.get(name, set()))
        expected = {"SELECT"} if name in table_names else set()
        if actual != expected:
            violations.append(f"backup-reader table privilege mismatch: {name}")

    actual_sequences = snapshot.get("sequences", {})
    for name in sorted(sequence_names | set(actual_sequences)):
        actual = set(actual_sequences.get(name, set()))
        expected = {"SELECT"} if name in sequence_names else set()
        if actual != expected:
            violations.append(f"backup-reader sequence privilege mismatch: {name}")
    return violations


def column_privilege_violations(role: str, actual: dict[str, dict[str, set[str]]]) -> list[str]:
    """Require an exact column ACL allowlist across every public relation."""
    if role == "binance_announcement_worker":
        expected = {
            CMS_EVENTS: {
                "id": {"SELECT"}, "content_hash": {"SELECT"},
                "source_id": {"SELECT"}, "observed_at": {"SELECT"},
            },
            CMS_RECEIPTS: {
                "content_hash": {"SELECT"}, "observation_id": {"SELECT"},
            },
        }
    elif role in {"binance_publisher_app", "binance_announcement_importer_prod", "binance_backup_reader"}:
        expected = {}
    else:
        return ["column privilege policy does not recognize this runtime role"]

    violations = []
    for relation in set(expected) | set(actual):
        actual_columns = actual.get(relation, {})
        expected_columns = expected.get(relation, {})
        for column in set(expected_columns) | set(actual_columns):
            actual_privileges = set(actual_columns.get(column, set()))
            expected_privileges = set(expected_columns.get(column, set()))
            if actual_privileges != expected_privileges:
                violations.append(f"column privilege mismatch: {relation}.{column}")
    return violations


def relation_ownership_violations(snapshot: dict) -> list[str]:
    """Require every public table and sequence to remain owned by the migrator role."""
    owners = snapshot.get("owners", {})
    if not owners:
        return ["public relation ownership inventory is empty"]
    return [
        f"public relation owner mismatch: {name}"
        for name, owner in sorted(owners.items())
        if owner != EXPECTED_RELATION_OWNER
    ]


def runtime_membership_query() -> str:
    """Inventory every direct/indirect membership, including SET-only groups."""
    return """SELECT r.rolname,
              pg_has_role(current_user, r.oid, 'USAGE') AS privileges_inherited,
              pg_has_role(current_user, r.oid, 'SET') AS can_set_role
       FROM pg_roles r
       WHERE r.rolname <> current_user
         AND pg_has_role(current_user, r.oid, 'MEMBER')
       ORDER BY r.rolname"""


def migration_membership_query() -> str:
    """Read direct migrator memberships and their grantor/options (PostgreSQL 16+)."""
    return """SELECT granted.rolname AS role_name,
              member.rolname AS member_name,
              grantor.rolname AS grantor_name,
              membership.admin_option,
              membership.inherit_option,
              membership.set_option
       FROM pg_auth_members AS membership
       JOIN pg_roles AS granted ON granted.oid = membership.roleid
       JOIN pg_roles AS member ON member.oid = membership.member
       JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
       WHERE granted.rolname = 'binance_publisher_migrator'
       ORDER BY member.rolname, grantor.rolname"""


def database_owner_query() -> str:
    """Resolve the owner of the database being audited instead of assuming Neon’s default role name."""
    return "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"


def migration_membership_violations(
    rows: list[dict], *, database_owner: str = "neondb_owner"
) -> list[str]:
    """Require a set-only migration login; allow only the actual database owner's bootstrap ADMIN-only edge.

    PostgreSQL 16+ automatically grants a role created by a non-superuser CREATEROLE
    role back to its creator with ADMIN=true, INHERIT=false, SET=false. Neon records
    the bootstrap grantor as cloud_admin. This ADMIN option lets the trusted database
    owner administer membership (including granting SET/INHERIT to another role),
    so it is accepted only for the actual database owner and never for runtime roles.
    """
    if not isinstance(database_owner, str) or not database_owner.strip():
        return ["database owner identity is missing"]
    violations = []
    if database_owner not in APPROVED_DATABASE_OWNER_ROLES:
        violations.append("database owner is not approved by the production role allowlist")
    login_rows = []
    owner_rows = []
    for row in rows:
        member = row.get("member")
        grantor = row.get("grantor")
        if member == database_owner:
            owner_rows.append(row)
            if grantor != "cloud_admin":
                violations.append("database owner migrator membership has unexpected grantor")
            if row.get("admin_option") is not True:
                violations.append("database owner migrator membership lacks expected bootstrap admin option")
            if row.get("inherit_option") is not False:
                violations.append("database owner migrator membership unexpectedly inherits privileges")
            if row.get("set_option") is not False:
                violations.append("database owner can SET ROLE to the migrator")
        elif member == "binance_publisher_migration_login":
            login_rows.append(row)
            if grantor != database_owner:
                violations.append("migration login migrator membership has unexpected grantor")
            if row.get("admin_option") is not False:
                violations.append("migration login migrator membership has admin option")
            if row.get("inherit_option") is not False:
                violations.append("migration login migrator membership unexpectedly inherits privileges")
            if row.get("set_option") is not True:
                violations.append("migration login cannot SET ROLE to the migrator")
        else:
            violations.append("unexpected direct migrator membership: " + str(member or "unknown"))
    if len(owner_rows) > 1:
        violations.append("database owner has duplicate direct migrator memberships")
    if not login_rows:
        violations.append("dedicated migration login lacks direct migrator membership")
    if len(login_rows) > 1:
        violations.append("dedicated migration login has duplicate direct migrator memberships")
    return violations


def migration_role_attribute_query() -> str:
    """Read the dedicated migrator and login role flags without reading secrets."""
    return """SELECT rolname, rolcanlogin, rolsuper, rolcreatedb,
              rolcreaterole, rolreplication, rolbypassrls
       FROM pg_roles
       WHERE rolname IN ('binance_publisher_migrator', 'binance_publisher_migration_login')
       ORDER BY rolname"""


def migration_role_attribute_violations(rows: list[dict]) -> list[str]:
    """Require a NOLOGIN migrator and a non-elevated dedicated LOGIN role."""
    expected = {
        "binance_publisher_migrator": {
            "can_login": False,
            "superuser": False,
            "createdb": False,
            "createrole": False,
            "replication": False,
            "bypassrls": False,
        },
        "binance_publisher_migration_login": {
            "can_login": True,
            "superuser": False,
            "createdb": False,
            "createrole": False,
            "replication": False,
            "bypassrls": False,
        },
    }
    violations = []
    by_name = {}
    for row in rows:
        role = row.get("role")
        if role not in expected:
            violations.append("unexpected migration role attribute row: " + str(role or "unknown"))
            continue
        if role in by_name:
            violations.append("duplicate migration role attribute row: " + role)
            continue
        by_name[role] = row

    for role, expected_flags in expected.items():
        actual = by_name.get(role)
        if actual is None:
            violations.append("required migration role is missing: " + role)
            continue
        if actual.get("can_login") is not expected_flags["can_login"]:
            expected_login = "LOGIN" if expected_flags["can_login"] else "NOLOGIN"
            violations.append(role + " must be " + expected_login)
        for field in ("superuser", "createdb", "createrole", "replication", "bypassrls"):
            if actual.get(field) is not False:
                violations.append(role + " has unexpected elevated attribute: " + field)
    return violations


def _collect_relation_privileges(connection, role: str) -> dict:
    table_rows = connection.execute(
        """SELECT c.relname, p.privilege_type
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege_type)
           WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f')
             AND has_table_privilege(%s, c.oid, p.privilege_type)
           ORDER BY c.relname, p.privilege_type""",
        (role,),
    ).fetchall()
    sequence_rows = connection.execute(
        """SELECT c.relname, p.privilege_type
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) AS p(privilege_type)
           WHERE n.nspname = 'public' AND c.relkind = 'S'
             AND has_sequence_privilege(%s, c.oid, p.privilege_type)
           ORDER BY c.relname, p.privilege_type""",
        (role,),
    ).fetchall()
    tables: dict[str, set[str]] = {}
    sequences: dict[str, set[str]] = {}
    for name, privilege in table_rows:
        tables.setdefault(name, set()).add(privilege)
    for name, privilege in sequence_rows:
        sequences.setdefault(name, set()).add(privilege)
    return {"tables": tables, "sequences": sequences}


def _collect_relation_owners(connection) -> dict[str, str]:
    rows = connection.execute(
        """SELECT c.relname, pg_get_userbyid(c.relowner)
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f','S')
           ORDER BY c.relname"""
    ).fetchall()
    return {name: owner for name, owner in rows}


def _collect_public_relation_kinds(connection) -> dict[str, set[str]]:
    """Inventory every public table-like relation and sequence, including ungranted ones."""
    rows = connection.execute(
        """SELECT c.relname, c.relkind
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f','S')
           ORDER BY c.relname"""
    ).fetchall()
    return {
        "table_names": {name for name, kind in rows if kind != "S"},
        "sequence_names": {name for name, kind in rows if kind == "S"},
    }


def _collect_column_privileges(connection, role: str) -> dict[str, dict[str, set[str]]]:
    """Collect explicit column ACLs, including PUBLIC and inherited role grants."""
    rows = connection.execute(
        """SELECT c.relname, a.attname, acl.privilege_type, acl.is_grantable
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_attribute a ON a.attrelid = c.oid
           CROSS JOIN LATERAL aclexplode(a.attacl) AS acl
           WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','f')
             AND a.attnum > 0 AND NOT a.attisdropped
             AND CASE WHEN acl.grantee = 0 THEN true
                      ELSE pg_has_role(%s, acl.grantee, 'USAGE') END
           ORDER BY c.relname, a.attnum, acl.privilege_type""",
        (role,),
    ).fetchall()
    privileges: dict[str, dict[str, set[str]]] = {}
    for relation, column, privilege, is_grantable in rows:
        recorded_privilege = f"{privilege}:GRANT_OPTION" if is_grantable else privilege
        privileges.setdefault(relation, {}).setdefault(column, set()).add(recorded_privilege)
    return privileges


def _collect_cms_column_privileges(connection, role: str) -> dict[str, set[str]]:
    rows = connection.execute(
        """SELECT c.relname, a.attname
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_attribute a ON a.attrelid = c.oid
           WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
             AND c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
             AND has_column_privilege(%s, c.oid, a.attnum, 'SELECT')
           ORDER BY c.relname, a.attnum""",
        ([CMS_EVENTS, CMS_RECEIPTS], role),
    ).fetchall()
    columns: dict[str, set[str]] = {}
    for name, column in rows:
        columns.setdefault(name, set()).add(column)
    return columns


def audit_connection(secret_name: str, dsn: str) -> dict:
    metadata = validate_dsn_metadata(secret_name, dsn)
    import psycopg

    ipv4_addresses = resolve_ipv4_addresses(metadata["host"])
    connection, _selected_ipv4 = connect_with_ipv4_fallback(
        psycopg.connect,
        dsn,
        ipv4_addresses,
        connect_timeout=15,
        options="-c default_transaction_read_only=on",
        application_name="binance_production_db_connection_acceptance",
    )
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        identity = connection.execute(
            """SELECT current_database(), current_user, current_schema(),
                      current_setting('transaction_read_only')"""
        ).fetchone()
        database, role, schema, read_only = identity
        client_tls_active = bool(connection.pgconn.ssl_in_use)
        client_tls_verified = (
            client_tls_active
            and metadata["sslmode"] == "verify-full"
            and metadata["channel_binding"] == "require"
        )
        role_row = connection.execute(
            """SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                      rolreplication, rolbypassrls
               FROM pg_roles WHERE rolname = current_user"""
        ).fetchone()
        schema_row = connection.execute(
            """SELECT has_schema_privilege(current_user, 'public', 'USAGE'),
                      has_schema_privilege(current_user, 'public', 'CREATE')"""
        ).fetchone()
        memberships = connection.execute(runtime_membership_query()).fetchall()
        migration_memberships = connection.execute(migration_membership_query()).fetchall()
        migration_role_attributes = connection.execute(migration_role_attribute_query()).fetchall()
        relation_owners = _collect_relation_owners(connection)
        owns_relations = role in relation_owners.values()
        if role_row is None:
            raise RuntimeError("connected runtime role is absent from pg_roles")
        role_snapshot = {
            "can_login": bool(role_row[0]), "superuser": bool(role_row[1]),
            "createdb": bool(role_row[2]), "createrole": bool(role_row[3]),
            "replication": bool(role_row[4]), "bypassrls": bool(role_row[5]),
            "schema_usage": bool(schema_row[0]), "schema_create": bool(schema_row[1]),
            "role_memberships": [
                {"role": row[0], "usage": bool(row[1]), "set": bool(row[2])}
                for row in memberships
            ],
            "owns_relations": bool(owns_relations),
        }
        violations = []
        if database != metadata["database"] or role != metadata["role"] or schema != "public":
            violations.append("connected database, role, or schema identity mismatch")
        if read_only != "on":
            violations.append("connection transaction is not read-only")
        if not client_tls_verified:
            violations.append("verified client TLS with required channel binding is not active")
        violations.extend(role_security_violations(role_snapshot))
        database_owner_row = connection.execute(database_owner_query()).fetchone()
        if (
            database_owner_row is None
            or not isinstance(database_owner_row[0], str)
            or not database_owner_row[0].strip()
        ):
            raise RuntimeError("database owner identity query returned no role")
        database_owner = database_owner_row[0]
        migration_membership_rows = [
            {
                "role": row[0], "member": row[1], "grantor": row[2],
                "admin_option": bool(row[3]), "inherit_option": bool(row[4]),
                "set_option": bool(row[5]),
            }
            for row in migration_memberships
        ]
        violations.extend(
            migration_membership_violations(
                migration_membership_rows, database_owner=database_owner
            )
        )
        migration_role_attribute_rows = [
            {
                "role": row[0], "can_login": bool(row[1]),
                "superuser": bool(row[2]), "createdb": bool(row[3]),
                "createrole": bool(row[4]), "replication": bool(row[5]),
                "bypassrls": bool(row[6]),
            }
            for row in migration_role_attributes
        ]
        violations.extend(migration_role_attribute_violations(migration_role_attribute_rows))

        relation_snapshot = _collect_relation_privileges(connection, role)
        relation_snapshot.update(_collect_public_relation_kinds(connection))
        relation_snapshot["column_privileges"] = _collect_column_privileges(connection, role)
        violations.extend(column_privilege_violations(
            role, relation_snapshot["column_privileges"]
        ))
        violations.extend(relation_ownership_violations({"owners": relation_owners}))
        if role == "binance_publisher_app":
            violations.extend(publisher_privilege_violations(relation_snapshot))
        elif role == "binance_backup_reader":
            violations.extend(backup_reader_privilege_violations(relation_snapshot))
        else:
            if role == "binance_announcement_worker":
                relation_snapshot["columns"] = _collect_cms_column_privileges(connection, role)
            violations.extend(cms_privilege_violations(role, relation_snapshot))

        return {
            **metadata,
            "status": "PASS" if not violations else "FAIL",
            "client_tls_active": client_tls_active,
            "client_tls_verified": client_tls_verified,
            "tls_termination_point": "NEON_PROXY",
            "backend_tls_observation": "NOT_APPLICABLE_PROXY_TERMINATES_TLS",
            "backend_transport_protection": "NEON_DOCUMENTED_CLOUD_NETWORK_ENCRYPTION",
            "read_only_transaction": read_only == "on",
            "connection_address_family": "IPv4",
            "ipv4_candidate_count": len(ipv4_addresses),
            "role_security": role_snapshot,
            "database_owner": database_owner,
            "migration_role_memberships": migration_membership_rows,
            "migration_role_attributes": migration_role_attribute_rows,
            "table_count_with_grants": len(relation_snapshot.get("tables", {})),
            "sequence_count_with_grants": len(relation_snapshot.get("sequences", {})),
            "public_relation_count": len(relation_owners),
            "public_table_count": len(relation_snapshot.get("table_names", set())),
            "public_sequence_count": len(relation_snapshot.get("sequence_names", set())),
            "public_relation_owner": EXPECTED_RELATION_OWNER,
            "violations": violations,
        }
    finally:
        connection.close()


def main() -> int:
    reports = []
    for secret_name in EXPECTED_ROLE_BY_SECRET:
        dsn = os.environ.get(secret_name, "")
        if not dsn.strip():
            reports.append({"secret_name": secret_name, "status": "FAIL", "error": "required secret is missing"})
            continue
        try:
            report = audit_connection(secret_name, dsn)
        except Exception as exc:
            # Driver exceptions can include DSN/connection details; emit only safe categories.
            sqlstate = getattr(exc, "sqlstate", None)
            report = {"secret_name": secret_name, "status": "FAIL", "error_type": type(exc).__name__,
                      "failure_class": classify_failure(exc),
                      "sqlstate": sqlstate if isinstance(sqlstate, str) and len(sqlstate) == 5 and sqlstate.isalnum() else None,
                      "failure_diagnostics": safe_exception_diagnostics(exc),
                      "error": "connection or acceptance check failed; details redacted"}
        reports.append(report)
    print(json.dumps({"mode": "READ_ONLY_PRODUCTION_DB_ACCEPTANCE", "results": reports}, indent=2, sort_keys=True))
    return 0 if all(item["status"] == "PASS" for item in reports) else 2


if __name__ == "__main__":
    raise SystemExit(main())
