-- Production forward migration for the minimal, canonical provider-acceptance receipt.
-- This table stores only the typed fields required for crash recovery; it does not
-- persist raw provider response bodies, credentials, or request headers.
CREATE TABLE IF NOT EXISTS publication_acceptance_receipts (
    receipt_id TEXT PRIMARY KEY CHECK (receipt_id ~ '^[0-9a-f]{64}$'),
    attempt_id BIGINT NOT NULL UNIQUE REFERENCES publication_attempts(id),
    authorization_id TEXT NOT NULL REFERENCES publication_authorizations(authorization_id),
    symbol TEXT NOT NULL CHECK (length(btrim(symbol)) BETWEEN 2 AND 20),
    content_hash TEXT NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    remote_post_id TEXT NOT NULL UNIQUE CHECK (remote_post_id ~ '^[A-Za-z0-9_-]{1,128}$'),
    share_link TEXT NOT NULL DEFAULT '',
    http_status INTEGER NOT NULL CHECK (http_status BETWEEN 200 AND 299),
    provider_code TEXT NOT NULL CHECK (provider_code = '000000'),
    observed_at TIMESTAMPTZ NOT NULL,
    payload_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_publication_acceptance_authorization
    ON publication_acceptance_receipts(authorization_id, observed_at DESC);
