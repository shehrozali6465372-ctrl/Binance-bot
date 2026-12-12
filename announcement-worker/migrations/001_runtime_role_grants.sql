-- Run as the database/schema owner after creating these two fresh LOGIN roles securely.
-- Do not store role passwords in this file or in source control.
REVOKE ALL PRIVILEGES ON TABLE binance_announcement_events
  FROM PUBLIC, binance_announcement_worker, binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON TABLE binance_announcement_worker_state
  FROM PUBLIC, binance_announcement_worker, binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON SEQUENCE binance_announcement_events_id_seq
  FROM PUBLIC, binance_announcement_worker, binance_announcement_importer_prod;
REVOKE ALL PRIVILEGES ON TABLE binance_announcement_receipt_observations
  FROM PUBLIC, binance_announcement_worker, binance_announcement_importer_prod;
-- Runtime roles must be created without schema CREATE privileges. The integration
-- test verifies both roles cannot create objects in the public schema.

GRANT USAGE ON SCHEMA public TO binance_announcement_worker;
GRANT USAGE ON SCHEMA public TO binance_announcement_importer_prod;

-- Worker needs content_hash for ON CONFLICT index inference and id for RETURNING.
-- source_id and observed_at are the only additional event identity metadata it may inspect.
-- No announcement payload columns are readable by the worker.
GRANT INSERT, SELECT (id, content_hash, source_id, observed_at) ON TABLE binance_announcement_events
  TO binance_announcement_worker;
GRANT USAGE ON SEQUENCE binance_announcement_events_id_seq
  TO binance_announcement_worker;

-- Receipt observations are append-only. The worker can insert and inspect only
-- the unique key columns needed for ON CONFLICT inference, never receipt JSON.
GRANT INSERT, SELECT (content_hash, observation_id)
  ON TABLE binance_announcement_receipt_observations
  TO binance_announcement_worker;

-- Worker state upsert reads existing state fields and inserts/updates one row.
GRANT SELECT, INSERT, UPDATE ON TABLE binance_announcement_worker_state
  TO binance_announcement_worker;

-- Layer 1 importer is read-only across both the event and receipt ledgers.
GRANT SELECT ON TABLE binance_announcement_events
  TO binance_announcement_importer_prod;
GRANT SELECT ON TABLE binance_announcement_receipt_observations
  TO binance_announcement_importer_prod;
