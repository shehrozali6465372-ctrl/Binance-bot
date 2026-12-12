-- Production-only grants for the separately credentialed Layer 1 CMS importer.
-- Run as neondb_owner on the production branch. The temporary SET grant is
-- revoked before commit; the importer never joins the migrator role.
BEGIN;
GRANT binance_publisher_migrator TO neondb_owner WITH SET TRUE;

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

-- A grant created earlier by another grantor (for example cloud_admin) is not
-- removed by revoking only this script's grant. Abort atomically if any path
-- still leaves the database owner able to SET ROLE to the migrator.
DO $$
BEGIN
  IF pg_has_role('neondb_owner', 'binance_publisher_migrator', 'MEMBER') THEN
    RAISE EXCEPTION 'neondb_owner still has binance_publisher_migrator membership; remove the original grant before retrying';
  END IF;
END
$$;

COMMIT;
