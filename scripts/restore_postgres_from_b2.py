"""Restore one encrypted B2 backup into a pinned, empty disposable PostgreSQL database."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


_FILENAME = re.compile(r"^binance_publisher_production-\d{8}T\d{6}Z\.dump\.age$")


@dataclass(frozen=True)
class RestoreConfig:
    dsn: str
    expected_database: str
    expected_host: str
    expected_role: str
    production_database: str
    production_host: str
    bucket: str
    filename: str
    b2_account: str
    b2_key: str
    age_identity: str
    age_recipient: str
    migration_role: str = "binance_publisher_migrator"


def config_from_env(env: dict[str, str] | None = None) -> RestoreConfig:
    source = os.environ if env is None else env
    return RestoreConfig(
        dsn=source.get("BACKUP_RESTORE_POSTGRES_DSN", ""),
        expected_database=source.get("BACKUP_RESTORE_EXPECTED_DATABASE", ""),
        expected_host=source.get("BACKUP_RESTORE_EXPECTED_HOST", ""),
        expected_role=source.get("BACKUP_RESTORE_EXPECTED_ROLE", ""),
        production_database=source.get("BACKUP_EXPECTED_DATABASE", ""),
        production_host=source.get("BACKUP_EXPECTED_HOST", ""),
        bucket=source.get("B2_BUCKET_NAME", ""),
        filename=source.get("BACKUP_RESTORE_FILENAME", ""),
        b2_account=source.get("B2_RESTORE_APPLICATION_KEY_ID", ""),
        b2_key=source.get("B2_RESTORE_APPLICATION_KEY", ""),
        age_identity=source.get("BACKUP_AGE_IDENTITY_PROTECTED", ""),
        age_recipient=source.get("BACKUP_AGE_RECIPIENT", ""),
        migration_role=source.get("BACKUP_RESTORE_MIGRATION_ROLE", "binance_publisher_migrator"),
    )


def validate_config(cfg: RestoreConfig) -> None:
    parsed = urlparse(cfg.dsn)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise ValueError("BACKUP_RESTORE_POSTGRES_DSN must be a PostgreSQL URI")
    if not parsed.username or parsed.password is None:
        raise ValueError("restore DSN must include disposable-target credentials")
    database = unquote(parsed.path.lstrip("/"))
    role = unquote(parsed.username)
    if not cfg.expected_host or parsed.hostname.lower() != cfg.expected_host.lower():
        raise ValueError("restore target host does not match the pinned expected host")
    if not cfg.expected_database or database != cfg.expected_database:
        raise ValueError("restore target database does not match the pinned expected database")
    if (not cfg.expected_role or role != cfg.expected_role
            or cfg.expected_role not in {"binance_backup_restore", "binance_publisher_migration_login"}):
        raise ValueError("restore target must use an explicitly approved dedicated restore role")
    if cfg.expected_role == "binance_publisher_migration_login" and cfg.migration_role != "binance_publisher_migrator":
        raise ValueError("migration-login restore mode must use the fixed binance_publisher_migrator role")
    if not cfg.production_host or parsed.hostname.lower() == cfg.production_host.lower():
        raise ValueError("production host is forbidden as a restore target")
    if not cfg.production_database or database == cfg.production_database:
        raise ValueError("production database is forbidden as a restore target")
    query = parse_qs(parsed.query, keep_blank_values=True)
    if query.get("sslmode", []) != ["verify-full"]:
        raise ValueError("restore DSN must specify sslmode=verify-full exactly once")
    if query.get("channel_binding", []) != ["require"]:
        raise ValueError("restore DSN must specify channel_binding=require exactly once")
    if not re.fullmatch(r"[a-z0-9-]{6,50}", cfg.bucket):
        raise ValueError("a valid fixed B2 bucket name is required")
    if not cfg.b2_account or not cfg.b2_key:
        raise ValueError("dedicated read-only B2 restore credentials are required")
    if not _FILENAME.fullmatch(cfg.filename):
        raise ValueError("backup filename must be an exact timestamped production AGE object basename")
    if not cfg.age_identity.strip():
        raise ValueError("protected AGE identity is required")
    if not cfg.age_recipient.startswith("age1") or len(cfg.age_recipient) < 20:
        raise ValueError("configured public AGE recipient is required")


def _pg_environment(cfg: RestoreConfig, pgpass: Path) -> dict[str, str]:
    parsed = urlparse(cfg.dsn)
    password = unquote(parsed.password or "")
    port = parsed.port or 5432
    def esc(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:").replace("*", "\\*")
    line = ":".join((esc(parsed.hostname or ""), str(port), esc(unquote(parsed.path.lstrip("/"))), esc(unquote(parsed.username or "")), esc(password))) + "\n"
    pgpass.write_text(line, encoding="utf-8")
    os.chmod(pgpass, 0o600)
    return {
        "PGHOST": parsed.hostname or "", "PGPORT": str(port),
        "PGDATABASE": unquote(parsed.path.lstrip("/")), "PGUSER": unquote(parsed.username or ""),
        "PGPASSFILE": str(pgpass), "PGSSLMODE": "verify-full",
        "PGCHANNELBINDING": "require",
        "PGSSLROOTCERT": parse_qs(parsed.query).get("sslrootcert", ["/etc/ssl/certs/ca-certificates.crt"])[0],
    }


def restore_target_check_sql(restore_role: str = "binance_backup_restore") -> str:
    """Require an empty target and either the legacy restore role or the audited migration-login boundary."""
    if restore_role not in {"binance_backup_restore", "binance_publisher_migration_login"}:
        raise ValueError("unsupported disposable restore role")
    query = (
        "SELECT current_database() || E'\\t' || current_user || E'\\t' || "
        "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') "
        "AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%') || E'\\t' || "
        "r.rolsuper::text || E'\\t' || r.rolcreatedb::text || E'\\t' || r.rolcreaterole::text || E'\\t' || "
        "r.rolreplication::text || E'\\t' || r.rolbypassrls::text || E'\\t' || "
        "(NOT EXISTS (SELECT 1 FROM pg_roles member_role "
        "WHERE member_role.rolname <> current_user "
        "AND member_role.rolname <> 'pg_database_owner' "
        "AND pg_has_role(current_user, member_role.rolname, 'MEMBER')))::text || E'\\t' || "
        "has_schema_privilege(current_user, 'public', 'CREATE')::text || E'\\t' || "
        "((NOT EXISTS (SELECT 1 FROM pg_namespace n "
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema','public') "
        "AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%')) "
        "AND NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace "
        "WHERE n.nspname='public' AND t.typtype <> 'p' AND t.typcategory <> 'A') "
        "AND NOT EXISTS (SELECT 1 FROM pg_collation c JOIN pg_namespace n ON n.oid=c.collnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_operator o JOIN pg_namespace n ON n.oid=o.oprnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_opclass c JOIN pg_namespace n ON n.oid=c.opcnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_opfamily f JOIN pg_namespace n ON n.oid=f.opfnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_conversion c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_ts_config c JOIN pg_namespace n ON n.oid=c.cfgnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_ts_dict d JOIN pg_namespace n ON n.oid=d.dictnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_ts_parser p JOIN pg_namespace n ON n.oid=p.prsnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_ts_template t JOIN pg_namespace n ON n.oid=t.tmplnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_statistic_ext x JOIN pg_namespace n ON n.oid=x.stxnamespace WHERE n.nspname='public') "
        "AND NOT EXISTS (SELECT 1 FROM pg_extension e WHERE e.extname <> 'plpgsql') "
        "AND NOT EXISTS (SELECT 1 FROM pg_event_trigger) "
        "AND NOT EXISTS (SELECT 1 FROM pg_publication) "
        "AND NOT EXISTS (SELECT 1 FROM pg_subscription s "
        "WHERE s.subdbid = (SELECT oid FROM pg_database WHERE datname=current_database())) "
        "AND NOT EXISTS (SELECT 1 FROM pg_foreign_server) "
        "AND NOT EXISTS (SELECT 1 FROM pg_largeobject_metadata) "
        "AND NOT EXISTS (SELECT 1 FROM pg_default_acl default_acl "
        "WHERE NOT ("
        "default_acl.defaclrole = (SELECT oid FROM pg_roles WHERE rolname='cloud_admin') "
        "AND default_acl.defaclnamespace = (SELECT oid FROM pg_namespace WHERE nspname='public') "
        "AND ((default_acl.defaclobjtype = 'S' "
        "AND COALESCE(default_acl.defaclacl::text, '') = '{neon_superuser=r*w*U*/cloud_admin}') "
        "OR (default_acl.defaclobjtype = 'r' "
        "AND COALESCE(default_acl.defaclacl::text, '') = '{neon_superuser=a*r*w*d*D*m*/cloud_admin}')))) "
        "AND NOT EXISTS (SELECT 1 FROM pg_db_role_setting s "
        "WHERE s.setdatabase = (SELECT oid FROM pg_database WHERE datname=current_database()) "
        "OR (s.setdatabase = 0 AND s.setrole IN (0, (SELECT oid FROM pg_roles WHERE rolname=current_user)))))::text "
        "FROM pg_roles r WHERE r.rolname=current_user;"
    )
    if restore_role == "binance_backup_restore":
        return query

    # Migration-login mode deliberately permits only its direct SET-only edge to
    # the NOLOGIN migrator. The owner retains only Neon's ADMIN-only bootstrap row.
    query = query.replace(
        "AND member_role.rolname <> 'pg_database_owner' ",
        "AND member_role.rolname NOT IN ('pg_database_owner', 'binance_publisher_migrator') ",
        1,
    )
    marker = "has_schema_privilege(current_user, 'public', 'CREATE')::text || E'\\t' || "
    replacement = (
        "r.rolcanlogin::text || E'\\t' || r.rolinherit::text || E'\\t' || "
        "has_schema_privilege(current_user, 'public', 'CREATE')::text || E'\\t' || "
        "has_schema_privilege(current_user, 'public', 'USAGE')::text || E'\\t' || "
        "has_schema_privilege('binance_publisher_migrator', 'public', 'CREATE')::text || E'\\t' || "
        "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()) || E'\\t' || "
        "EXISTS (SELECT 1 FROM pg_roles app WHERE app.rolname='binance_publisher_app' "
        "AND app.rolcanlogin AND NOT app.rolinherit AND NOT app.rolsuper AND NOT app.rolcreatedb AND NOT app.rolcreaterole "
        "AND NOT app.rolreplication AND NOT app.rolbypassrls)::text || E'\\t' || "
        "EXISTS (SELECT 1 FROM pg_roles migrator WHERE migrator.rolname='binance_publisher_migrator' "
        "AND NOT migrator.rolcanlogin AND NOT migrator.rolinherit AND NOT migrator.rolsuper AND NOT migrator.rolcreatedb "
        "AND NOT migrator.rolcreaterole AND NOT migrator.rolreplication AND NOT migrator.rolbypassrls)::text || E'\\t' || "
        "(SELECT count(*)=1 AND count(*) FILTER (WHERE grantor.rolname='binance_publisher_owner' "
        "AND membership.admin_option IS FALSE AND membership.inherit_option IS FALSE "
        "AND membership.set_option IS TRUE)=1 FROM pg_auth_members membership "
        "JOIN pg_roles grantor ON grantor.oid=membership.grantor "
        "WHERE membership.roleid='binance_publisher_migrator'::regrole "
        "AND membership.member=current_user::regrole)::text || E'\\t' || "
        "(SELECT count(*)=1 AND count(*) FILTER (WHERE grantor.rolname='cloud_admin' "
        "AND membership.admin_option IS TRUE AND membership.inherit_option IS FALSE "
        "AND membership.set_option IS FALSE)=1 FROM pg_auth_members membership "
        "JOIN pg_roles grantor ON grantor.oid=membership.grantor "
        "WHERE membership.roleid='binance_publisher_migrator'::regrole "
        "AND membership.member='binance_publisher_owner'::regrole)::text || E'\\t' || "
        "(NOT pg_has_role('binance_publisher_app', 'binance_publisher_migrator', 'MEMBER'))::text || E'\\t' || "
        "has_schema_privilege('binance_publisher_app', 'public', 'USAGE')::text || E'\\t' || "
        "has_schema_privilege('binance_publisher_app', 'public', 'CREATE')::text || E'\\t' || "
        "pg_has_role(current_user, 'binance_publisher_migrator', 'SET')::text || E'\\t' || "
    )
    if marker not in query:
        raise RuntimeError("migration-login preflight query template changed unexpectedly")
    return query.replace(marker, replacement, 1)


def validate_age_identity(identity: Path, env: dict[str, str]) -> str:
    """Return the AGE recipient or fail without exposing private identity material."""
    try:
        result = subprocess.run(
            ["age-keygen", "-y", str(identity)], check=True,
            env=env, capture_output=True, text=True,
        )
    except subprocess.CalledProcessError as exc:
        # age-keygen stderr is deliberately not propagated: keep the failure
        # actionable without risking private identity material in Actions logs.
        raise ValueError(
            "protected restore secret is not a valid complete AGE private identity; "
            "replace BACKUP_AGE_IDENTITY_PROTECTED with the full matching AGE-SECRET-KEY file contents"
        ) from None
    recipient = result.stdout.strip()
    if not recipient.startswith("age1"):
        raise ValueError("AGE private identity did not derive a valid public recipient")
    return recipient


def run_restore(cfg: RestoreConfig) -> str:
    validate_config(cfg)
    base_env = os.environ.copy()
    for key in (
        "BACKUP_AGE_IDENTITY_PROTECTED", "BACKUP_RESTORE_POSTGRES_DSN",
        "B2_RESTORE_APPLICATION_KEY_ID", "B2_RESTORE_APPLICATION_KEY",
    ):
        base_env.pop(key, None)
    rclone_env = base_env.copy()
    rclone_env.update({
        "RCLONE_CONFIG_B2_TYPE": "b2", "RCLONE_CONFIG_B2_ACCOUNT": cfg.b2_account,
        "RCLONE_CONFIG_B2_KEY": cfg.b2_key,
    })
    remote = f"b2:{cfg.bucket}/postgres/daily/{cfg.filename}"
    with tempfile.TemporaryDirectory(prefix="binance-disposable-restore-") as directory:
        tmp = Path(directory)
        encrypted = tmp / cfg.filename
        identity = tmp / "age-identity.txt"
        archive = tmp / "restore.dump"
        pgpass = tmp / "pgpass"
        identity.write_text(cfg.age_identity.rstrip() + "\n", encoding="utf-8")
        os.chmod(identity, 0o600)
        identity_recipient = validate_age_identity(identity, base_env)
        if identity_recipient != cfg.age_recipient:
            raise ValueError("protected AGE identity does not match the configured public recipient")
        # Validate the target before downloading or decrypting the backup archive.
        pg_env = base_env.copy()
        pg_env.update(_pg_environment(cfg, pgpass))
        migration_mode = cfg.expected_role == "binance_publisher_migration_login"
        check_sql = restore_target_check_sql(cfg.expected_role)
        try:
            probe = subprocess.run(
                ["psql", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", check_sql],
                check=True, env=pg_env, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "").strip()
            parsed_dsn = urlparse(cfg.dsn)
            for secret in (cfg.dsn, unquote(parsed_dsn.password or "")):
                if secret:
                    detail = detail.replace(secret, "[REDACTED]")
            detail = re.sub(r"postgres(?:ql)?://\S+", "[REDACTED-POSTGRES-DSN]", detail)
            detail = " ".join(detail.split())[:300] or "no PostgreSQL diagnostic was returned"
            raise ValueError(
                f"disposable restore target preflight query failed (psql exit {exc.returncode}): {detail}"
            ) from None
        fields = probe.stdout.strip().split("\t")
        if migration_mode:
            expected_tail = [
                "true", "true", "false", "false", "true", "true", "binance_publisher_owner",
                "true", "true", "true", "true", "true", "true", "false", "true", "true",
            ]
            if (len(fields) != 24 or fields[0] != cfg.expected_database or fields[1] != cfg.expected_role
                    or fields[2] != "0" or fields[3:8] != ["false"] * 5
                    or fields[8:24] != expected_tail):
                raise ValueError("migration-login restore target identity, memberships, owner, schema ACLs, or empty-database check failed; refusing restore")
        else:
            if (len(fields) != 11 or fields[0] != cfg.expected_database or fields[1] != cfg.expected_role
                    or fields[2] != "0" or fields[3:8] != ["false"] * 5 or fields[8] != "true"):
                raise ValueError("restore target identity, least-privilege role, or empty-database check failed; refusing restore")
            if fields[9] != "true":
                raise ValueError(
                    "restore role lacks CREATE privilege on schema public; provision the disposable target schema for binance_backup_restore before retrying"
                )
            if fields[10] != "true":
                raise ValueError("restore target contains non-relation user objects or database settings; refusing restore")

        subprocess.run(["rclone", "copyto", remote, str(encrypted)], check=True, env=rclone_env)
        subprocess.run(["age", "--decrypt", "--identity", str(identity), "--output", str(archive), str(encrypted)], check=True, env=base_env)
        identity.unlink(missing_ok=True)
        subprocess.run(["pg_restore", "--list", str(archive)], check=True, env=base_env, stdout=subprocess.DEVNULL)
        if migration_mode:
            restore_command = [
                "pg_restore", "--role=binance_publisher_migrator", "--dbname", cfg.expected_database,
                "--no-owner", "--no-acl", "--exit-on-error", "--single-transaction", str(archive),
            ]
        else:
            restore_command = [
                "pg_restore", "--dbname", cfg.expected_database, "--no-owner", "--no-acl",
                "--exit-on-error", "--single-transaction", str(archive),
            ]
        subprocess.run(restore_command, check=True, env=pg_env)
        if migration_mode:
            grants_file = Path(__file__).resolve().parents[1] / "scripts" / "production" / "fresh_migration_runtime_grants.sql"
            subprocess.run(
                ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", str(grants_file)],
                check=True, env=pg_env,
            )
            audit_env = base_env.copy()
            audit_env["POSTGRES_DSN"] = cfg.dsn
            audit_env["PGSSLROOTCERT"] = pg_env["PGSSLROOTCERT"]
            audit_script = Path(__file__).resolve().parents[1] / "scripts" / "audit_onchain_postgres_roles.py"
            audit = subprocess.run(
                [
                    "python", str(audit_script), "--migration-role", cfg.migration_role,
                    "--migration-login-role", cfg.expected_role, "--application-role", "binance_publisher_app",
                ],
                check=False, env=audit_env, capture_output=True, text=True,
            )
            try:
                report = json.loads(audit.stdout)
            except (TypeError, json.JSONDecodeError):
                raise ValueError("post-restore publisher role/ACL audit returned no valid report") from None
            if audit.returncode != 0 or report.get("status") != "PASS":
                findings = [
                    str(item.get("violation") or item.get("table") or item.get("sequence") or "unknown")
                    for collection in (report.get("tables", []), report.get("sequences", []))
                    for item in collection if item.get("status") != "PASS"
                ]
                raise ValueError(
                    f"post-restore publisher role/ACL audit failed (exit={audit.returncode}, findings={len(findings)})"
                )
        pgpass.unlink(missing_ok=True)
    return cfg.filename


def main() -> int:
    cfg = config_from_env()
    filename = run_restore(cfg)
    if getattr(cfg, "expected_role", "") == "binance_publisher_migration_login":
        print(f"Disposable PostgreSQL restore and publisher role/ACL audit passed: {filename}. Application login and CMS importer/worker acceptance are still required before production recovery.")
    else:
        print(f"Disposable PostgreSQL restore command completed: {filename}. Full application, ownership, and ACL verification is still required before production recovery.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
