-- Shared account-wide Alchemy throughput-CU token bucket. Capacity is supplied
-- by deployment config as CU/s multiplied by Alchemy's documented 10-second window.
CREATE TABLE layer1_onchain_provider_quota_buckets (
    bucket_id TEXT PRIMARY KEY,
    capacity_cu DOUBLE PRECISION NOT NULL CHECK (capacity_cu > 0),
    refill_cu_per_second DOUBLE PRECISION NOT NULL CHECK (refill_cu_per_second > 0),
    config_fingerprint TEXT NOT NULL CHECK (length(config_fingerprint) = 64),
    available_cu DOUBLE PRECISION NOT NULL CHECK (available_cu >= 0 AND available_cu <= capacity_cu),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (length(btrim(bucket_id)) > 0 AND length(bucket_id) <= 128)
);
