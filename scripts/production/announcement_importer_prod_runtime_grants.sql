-- Production-only grants for the separately credentialed Layer 1 CMS importer.
-- Run as neondb_owner on the production branch. The temporary SET grant is
-- revoked before commit; the importer never joins the migrator role.
BEGIN;
GRANT binance_publisher_migrator TO neondb_owner WITH SET TRUE;
SET LOCAL ROLE binance_publisher_migrator;

-- Reconcile to an explicit allowlist, including future accidental grants.
REVOKE ALL PRIVILEGES ON SCHEMA public FROM binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM binance_announcement_importer_prod;

GRANT USAGE ON SCHEMA public TO binance_announcement_importer_prod;
GRANT SELECT ON TABLE
  public.binance_announcement_events,
  public.binance_announcement_receipt_observations
TO binance_announcement_importer_prod;

RESET ROLE;
REVOKE binance_publisher_migrator FROM neondb_owner;
COMMIT;
