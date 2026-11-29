-- Durable cross-process ownership for one authorized media upload.
-- Once state reaches UPLOAD_IN_FLIGHT, automatic retries are forbidden until
-- an operator/provider reconciliation proves the remote outcome.
CREATE TABLE IF NOT EXISTS publication_media_upload_intents (
    authorization_id TEXT NOT NULL REFERENCES publication_authorizations(authorization_id),
    image_hash TEXT NOT NULL CHECK(image_hash ~ '^[0-9a-f]{64}$'),
    quota_reservation_id TEXT NOT NULL REFERENCES publication_quota_reservations(reservation_id),
    draft_hash TEXT NOT NULL CHECK(draft_hash ~ '^[0-9a-f]{64}$'),
    state TEXT NOT NULL CHECK(state IN ('CLAIMED','UPLOAD_IN_FLIGHT','COMPLETED')),
    owner_token TEXT NOT NULL CHECK(owner_token ~ '^[0-9a-f]{64}$'),
    fencing_token BIGINT NOT NULL CHECK(fencing_token > 0),
    lease_expires_at TIMESTAMPTZ NOT NULL,
    upload_started_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY(authorization_id,image_hash)
);
CREATE INDEX IF NOT EXISTS idx_publication_media_upload_intents_state_lease
    ON publication_media_upload_intents(state,lease_expires_at);
