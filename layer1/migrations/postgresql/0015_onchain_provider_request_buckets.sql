-- Operator-configured shared request-rate bucket for providers without a
-- published numeric quota (currently the XRPL public endpoint).
CREATE TABLE layer1_onchain_provider_request_buckets (
    bucket_id TEXT PRIMARY KEY,
    capacity_requests INTEGER NOT NULL CHECK (capacity_requests > 0),
    refill_requests_per_second DOUBLE PRECISION NOT NULL CHECK (refill_requests_per_second > 0),
    config_fingerprint TEXT NOT NULL CHECK (length(config_fingerprint) = 64),
    available_requests DOUBLE PRECISION NOT NULL
        CHECK (available_requests >= 0 AND available_requests <= capacity_requests),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (length(btrim(bucket_id)) > 0 AND length(bucket_id) <= 128)
);
