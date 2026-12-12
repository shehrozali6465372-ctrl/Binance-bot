-- Production-only grants for the separately credentialed Layer 1 CMS importer.
-- Run as neondb_owner on the production branch. The temporary SET grant is
-- revoked before commit; the importer never joins the migrator role.
BEGIN;
GRANT binance_publisher_migrator TO neondb_owner WITH SET TRUE, INHERIT FALSE;

-- PostgreSQL 15+ assigns public schema ownership to pg_database_owner.
-- neondb_owner is the database owner, so schema ACL changes must run before
-- SET ROLE switches the session to the non-owner migrator role.
REVOKE ALL PRIVILEGES ON SCHEMA public FROM binance_announcement_importer_prod;
GRANT USAGE ON SCHEMA public TO binance_announcement_importer_prod;

-- The migrator owns all application tables and sequences; reconcile their
-- ACLs only after entering that owner role.
SET LOCAL ROLE binance_publisher_migrator;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM binance_announcement_importer_prod;

GRANT SELECT ON TABLE
  public.binance_announcement_events,
  public.binance_announcement_receipt_observations
TO binance_announcement_importer_prod;

RESET ROLE;
REVOKE binance_publisher_migrator FROM neondb_owner;

-- PostgreSQL 16+ automatically records an ADMIN-only bootstrap membership when
-- a non-superuser CREATEROLE role creates a new role. On Neon its grantor is
-- cloud_admin. That row is intentionally retained: ADMIN allows the trusted
-- database owner to administer membership, but INHERIT=false and SET=false
-- prevent it from using the migrator's object privileges directly. Verify the
-- exact provider row and fail if the owner can inherit or SET ROLE to migrator.
DO $$
DECLARE
  v_owner_membership_count integer;
BEGIN
  SELECT count(*)
    INTO v_owner_membership_count
    FROM pg_auth_members AS membership
   WHERE membership.roleid = 'binance_publisher_migrator'::regrole
     AND membership.member = 'neondb_owner'::regrole;

  IF v_owner_membership_count <> 1 OR NOT EXISTS (
    SELECT 1
      FROM pg_auth_members AS membership
      JOIN pg_roles AS grantor ON grantor.oid = membership.grantor
     WHERE membership.roleid = 'binance_publisher_migrator'::regrole
       AND membership.member = 'neondb_owner'::regrole
       AND grantor.rolname = 'cloud_admin'
       AND membership.admin_option IS TRUE
       AND membership.inherit_option IS FALSE
       AND membership.set_option IS FALSE
  ) THEN
    RAISE EXCEPTION 'Neon database owner migrator membership is not the expected bootstrap ADMIN-only row';
  END IF;

  IF pg_has_role('neondb_owner', 'binance_publisher_migrator', 'SET')
     OR pg_has_role('neondb_owner', 'binance_publisher_migrator', 'USAGE') THEN
    RAISE EXCEPTION 'neondb_owner can still use or SET ROLE to the migrator';
  END IF;
END
$$;

COMMIT;
