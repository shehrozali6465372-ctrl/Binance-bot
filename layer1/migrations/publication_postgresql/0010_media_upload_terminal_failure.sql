-- Persist a terminal provider-side media rejection without leaving a recoverable
-- encrypted ticket that a later scheduled poll could retry indefinitely.
-- Preserve put_acknowledged_at as immutable evidence that storage acknowledged
-- the binary PUT before the provider subsequently rejected processing.
ALTER TABLE publication_media_upload_intents
    DROP CONSTRAINT IF EXISTS publication_media_upload_intents_state_check;
ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_state_check
    CHECK (state IN ('CLAIMED','TICKET_ISSUED','UPLOAD_IN_FLIGHT','COMPLETED','FAILED'));

ALTER TABLE publication_media_upload_intents
    ADD COLUMN IF NOT EXISTS failure_code TEXT,
    ADD COLUMN IF NOT EXISTS failed_at TIMESTAMPTZ;

ALTER TABLE publication_media_upload_intents
    DROP CONSTRAINT IF EXISTS publication_media_upload_intents_put_ack_check;
ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_put_ack_check
    CHECK (put_acknowledged_at IS NULL OR state IN ('UPLOAD_IN_FLIGHT','COMPLETED','FAILED'));

ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_failure_state_check
    CHECK (
      (state = 'FAILED'
       AND failure_code IS NOT NULL
       AND failure_code ~ '^[A-Z][A-Z0-9_]{0,63}$'
       AND failed_at IS NOT NULL
       AND encrypted_ticket IS NULL
       AND ticket_key_id IS NULL
       AND ticket_issued_at IS NULL)
      OR
      (state <> 'FAILED' AND failure_code IS NULL AND failed_at IS NULL)
    );
