-- Append-only receipt observations preserve legacy event rows unchanged.
-- observation_id is the HMAC signature: stable for an exact receipt replay,
-- distinct for a conflicting receipt, and bound to the event content hash.
CREATE TABLE IF NOT EXISTS binance_announcement_receipt_observations (
  observation_id CHAR(64) NOT NULL,
  event_id BIGINT NOT NULL
    REFERENCES binance_announcement_events(id) ON DELETE RESTRICT,
  source_id CHAR(64) NOT NULL,
  content_hash CHAR(64) NOT NULL,
  receipt JSONB NOT NULL,
  inserted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT binance_announcement_receipt_observations_pk
    PRIMARY KEY (content_hash, observation_id),
  CONSTRAINT binance_announcement_receipt_observations_identity_check
    CHECK (
      observation_id ~ '^[a-f0-9]{64}$'
      AND btrim(observation_id) = receipt->>'signature'
      AND btrim(source_id) ~ '^[a-f0-9]{64}$'
      AND btrim(content_hash) ~ '^[a-f0-9]{64}$'
      AND jsonb_typeof(receipt) = 'object'
    )
);

CREATE INDEX IF NOT EXISTS idx_binance_announcement_receipt_observations_event
  ON binance_announcement_receipt_observations (event_id, inserted_at DESC);

-- Preserve receipts already persisted by earlier worker versions. Invalid
-- legacy envelopes are not promoted; the importer verifies every backfilled
-- envelope again against its explicit trusted keyring.
INSERT INTO binance_announcement_receipt_observations
  (observation_id, event_id, source_id, content_hash, receipt)
SELECT
  ingestion_receipt->>'signature',
  id,
  source_id,
  content_hash,
  ingestion_receipt
FROM binance_announcement_events
WHERE ingestion_receipt IS NOT NULL
  AND jsonb_typeof(ingestion_receipt) = 'object'
  AND ingestion_receipt->>'signature' ~ '^[a-f0-9]{64}$'
  AND btrim(source_id) ~ '^[a-f0-9]{64}$'
  AND btrim(content_hash) ~ '^[a-f0-9]{64}$'
ON CONFLICT (content_hash, observation_id) DO NOTHING;
