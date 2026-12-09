-- Persist the exact uploader-produced CDN URL against the authorization and image digest.
-- The receipt establishes upload-path lineage; it is not a provider-side content digest.
CREATE TABLE IF NOT EXISTS publication_media_upload_receipts (
 receipt_id TEXT PRIMARY KEY CHECK(receipt_id ~ '^[0-9a-f]{64}$'),
 authorization_id TEXT NOT NULL REFERENCES publication_authorizations(authorization_id),
 quota_reservation_id TEXT NOT NULL REFERENCES publication_quota_reservations(reservation_id),
 draft_hash TEXT NOT NULL CHECK(draft_hash ~ '^[0-9a-f]{64}$'),
 image_hash TEXT NOT NULL CHECK(image_hash ~ '^[0-9a-f]{64}$'),
 image_url TEXT NOT NULL,
 uploaded_at TIMESTAMPTZ NOT NULL,
 UNIQUE(authorization_id,image_hash),
 UNIQUE(authorization_id,image_url)
);
CREATE INDEX IF NOT EXISTS idx_publication_media_receipts_authorization
 ON publication_media_upload_receipts(authorization_id,image_hash);
