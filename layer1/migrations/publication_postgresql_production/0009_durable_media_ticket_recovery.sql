-- Store only authenticated-encryption envelopes; never persist presigned URLs or plaintext file tickets.
ALTER TABLE publication_media_upload_intents
    DROP CONSTRAINT IF EXISTS publication_media_upload_intents_state_check;
ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_state_check
    CHECK (state IN ('CLAIMED','TICKET_ISSUED','UPLOAD_IN_FLIGHT','COMPLETED'));
ALTER TABLE publication_media_upload_intents
    ADD COLUMN IF NOT EXISTS encrypted_ticket JSONB,
    ADD COLUMN IF NOT EXISTS ticket_key_id TEXT,
    ADD COLUMN IF NOT EXISTS ticket_issued_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS put_acknowledged_at TIMESTAMPTZ;
ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_ticket_envelope_check
    CHECK (
      (encrypted_ticket IS NULL AND ticket_key_id IS NULL AND ticket_issued_at IS NULL)
      OR
      (encrypted_ticket IS NOT NULL AND jsonb_typeof(encrypted_ticket) = 'object'
       AND ticket_key_id IS NOT NULL AND ticket_key_id ~ '^[A-Za-z0-9._-]{1,64}$'
       AND ticket_issued_at IS NOT NULL)
    );
ALTER TABLE publication_media_upload_intents
    ADD CONSTRAINT publication_media_upload_intents_put_ack_check
    CHECK (put_acknowledged_at IS NULL OR (state IN ('UPLOAD_IN_FLIGHT','COMPLETED') AND encrypted_ticket IS NOT NULL));
