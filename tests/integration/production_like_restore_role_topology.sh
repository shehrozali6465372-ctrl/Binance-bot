#!/usr/bin/env bash
# Disposable PostgreSQL 16/18 integration proof for production-like restore ownership.
# Runs only inside the ephemeral CI PostgreSQL container; never accepts a DSN.
set -euo pipefail

container_id="${1:-}"
if [[ ! "$container_id" =~ ^[a-f0-9]{12,64}$ ]]; then
  echo "expected an isolated PostgreSQL container ID" >&2
  exit 2
fi

pg_admin() {
  docker exec -i -e PGPASSWORD=postgres "$container_id" psql \
    --host=127.0.0.1 --username=postgres --no-psqlrc \
    --set=ON_ERROR_STOP=1 "$@"
}

cleanup() {
  pg_admin --dbname=postgres --command='DROP DATABASE IF EXISTS dr_restore_target WITH (FORCE);' >/dev/null 2>&1 || true
  pg_admin --dbname=postgres --command='DROP DATABASE IF EXISTS dr_restore_source WITH (FORCE);' >/dev/null 2>&1 || true
  pg_admin --dbname=postgres --command='REVOKE dr_restore_migrator FROM dr_restore_migration_login;' >/dev/null 2>&1 || true
  pg_admin --dbname=postgres --command='DROP ROLE IF EXISTS dr_restore_app, dr_restore_backup_reader, dr_restore_migration_login, dr_restore_migrator;' >/dev/null 2>&1 || true
  docker exec "$container_id" rm -f /tmp/dr-restore-topology.dump >/dev/null 2>&1 || true
}
trap cleanup EXIT

# The database roles are intentionally separate: the backup principal can read,
# the migration login can SET the NOLOGIN migrator, and the app has no restore rights.
pg_admin --dbname=postgres <<'SQL'
CREATE ROLE dr_restore_migrator
  NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE dr_restore_migration_login
  LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD 'ci-dr-migration-password';
GRANT dr_restore_migrator TO dr_restore_migration_login
  WITH INHERIT FALSE, SET TRUE;
CREATE ROLE dr_restore_backup_reader
  LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD 'ci-dr-backup-password';
CREATE ROLE dr_restore_app
  NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE DATABASE dr_restore_source;
CREATE DATABASE dr_restore_target;
SQL
pg_admin --dbname=dr_restore_source --command='GRANT USAGE, CREATE ON SCHEMA public TO dr_restore_migrator;'
pg_admin --dbname=dr_restore_target --command='GRANT USAGE, CREATE ON SCHEMA public TO dr_restore_migrator;'

# Create source objects as the migrator and grant the backup principal SELECT only.
pg_admin --dbname=dr_restore_source <<'SQL'
BEGIN;
SET LOCAL ROLE dr_restore_migrator;
CREATE SEQUENCE public.dr_restore_probe_seq START WITH 41;
CREATE TABLE public.dr_restore_probe (
  id bigint NOT NULL DEFAULT nextval('public.dr_restore_probe_seq'),
  payload text NOT NULL
);
ALTER SEQUENCE public.dr_restore_probe_seq OWNED BY public.dr_restore_probe.id;
INSERT INTO public.dr_restore_probe(payload) VALUES ('first'), ('second');
GRANT SELECT ON TABLE public.dr_restore_probe TO dr_restore_backup_reader;
GRANT SELECT ON SEQUENCE public.dr_restore_probe_seq TO dr_restore_backup_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT ON TABLES TO dr_restore_backup_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO dr_restore_backup_reader;
COMMIT;
SQL

# Match the repository backup contract: custom archive, no owner or ACL metadata.
docker exec -e PGPASSWORD=ci-dr-backup-password "$container_id" pg_dump \
  --host=127.0.0.1 --username=dr_restore_backup_reader \
  --dbname=dr_restore_source --format=custom --no-owner --no-acl \
  --file=/tmp/dr-restore-topology.dump

# Match the production-like recovery design: connect with the SET-only login,
# then restore all objects as the NOLOGIN migrator in one transaction.
docker exec -e PGPASSWORD=ci-dr-migration-password "$container_id" pg_restore \
  --host=127.0.0.1 --username=dr_restore_migration_login \
  --dbname=dr_restore_target --role=dr_restore_migrator \
  --no-owner --no-acl --exit-on-error --single-transaction \
  /tmp/dr-restore-topology.dump

# Re-establish the logical-backup reader's current and future SELECT-only access.
docker exec -e PGPASSWORD=ci-dr-migration-password "$container_id" psql \
  --host=127.0.0.1 --username=dr_restore_migration_login \
  --dbname=dr_restore_target --no-psqlrc --set=ON_ERROR_STOP=1 \
  --command='SET ROLE dr_restore_migrator; GRANT SELECT ON ALL TABLES IN SCHEMA public TO dr_restore_backup_reader; GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO dr_restore_backup_reader; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO dr_restore_backup_reader; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON SEQUENCES TO dr_restore_backup_reader; RESET ROLE;'

# Verify restored data, owner topology, SET-only migration membership, and ACLs.
actual_data="$(pg_admin --dbname=dr_restore_target --tuples-only --no-align \
  --command="SELECT count(*) || ':' || string_agg(payload, ',' ORDER BY id) FROM public.dr_restore_probe;")"
if [[ "$actual_data" != "2:first,second" ]]; then
  echo "restored row content mismatch: $actual_data" >&2
  exit 1
fi

pg_admin --dbname=dr_restore_target <<'SQL'
DO $$
DECLARE
  table_owner text;
  sequence_owner text;
BEGIN
  SELECT pg_get_userbyid(relowner) INTO table_owner
    FROM pg_class WHERE oid='public.dr_restore_probe'::regclass;
  SELECT pg_get_userbyid(relowner) INTO sequence_owner
    FROM pg_class WHERE oid='public.dr_restore_probe_seq'::regclass;
  IF table_owner <> 'dr_restore_migrator' OR sequence_owner <> 'dr_restore_migrator' THEN
    RAISE EXCEPTION 'restored object ownership mismatch: table=%, sequence=%', table_owner, sequence_owner;
  END IF;
  IF NOT has_table_privilege('dr_restore_backup_reader', 'public.dr_restore_probe', 'SELECT')
     OR has_table_privilege('dr_restore_backup_reader', 'public.dr_restore_probe', 'INSERT')
     OR has_table_privilege('dr_restore_backup_reader', 'public.dr_restore_probe', 'UPDATE')
     OR has_table_privilege('dr_restore_backup_reader', 'public.dr_restore_probe', 'DELETE') THEN
    RAISE EXCEPTION 'backup reader does not have the exact SELECT-only table privilege';
  END IF;
  IF NOT has_sequence_privilege('dr_restore_backup_reader', 'public.dr_restore_probe_seq', 'SELECT')
     OR has_sequence_privilege('dr_restore_backup_reader', 'public.dr_restore_probe_seq', 'UPDATE') THEN
    RAISE EXCEPTION 'backup reader sequence privilege is not SELECT-only';
  END IF;
  IF has_table_privilege('dr_restore_app', 'public.dr_restore_probe', 'SELECT')
     OR pg_has_role('dr_restore_app', 'dr_restore_migrator', 'MEMBER') THEN
    RAISE EXCEPTION 'application role received unintended restore access';
  END IF;
  IF NOT pg_has_role('dr_restore_migration_login', 'dr_restore_migrator', 'SET')
     OR pg_has_role('dr_restore_migration_login', 'dr_restore_migrator', 'USAGE') THEN
    RAISE EXCEPTION 'migration login is not SET-only / non-inheriting';
  END IF;
  IF (SELECT rolcanlogin FROM pg_roles WHERE rolname='dr_restore_migrator')
     OR NOT (SELECT rolcanlogin FROM pg_roles WHERE rolname='dr_restore_migration_login') THEN
    RAISE EXCEPTION 'migration role LOGIN attributes are incorrect';
  END IF;
END
$$;
SQL

echo "Production-like logical restore role topology: PASS"
