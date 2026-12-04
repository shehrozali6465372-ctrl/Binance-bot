-- Adopt the historical lease table when present, or create it on a fresh target.
-- The orphaned historical 0002 migration is not reconstructed or rewritten.
CREATE TABLE IF NOT EXISTS layer1_onchain_worker_leases (
    network_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    scope TEXT NOT NULL,
    worker_id TEXT,
    fencing_token BIGINT NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT '-infinity'::timestamptz,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (network_id, provider, scope),
    CHECK (length(btrim(network_id)) > 0),
    CHECK (length(btrim(provider)) > 0),
    CHECK (length(btrim(scope)) > 0),
    CHECK (worker_id IS NULL OR length(btrim(worker_id)) > 0)
);

ALTER TABLE layer1_onchain_worker_leases
    ADD COLUMN IF NOT EXISTS owner_token TEXT;

-- Invalidate any legacy owner rows created by an earlier experimental schema;
-- preserve fencing_token so a later claim cannot reuse an old generation.
UPDATE layer1_onchain_worker_leases
SET worker_id=NULL, owner_token=NULL, expires_at=clock_timestamp(),
    updated_at=clock_timestamp()
WHERE worker_id IS NOT NULL AND owner_token IS NULL;

ALTER TABLE layer1_onchain_worker_leases
    ADD CONSTRAINT layer1_onchain_worker_leases_owner_token_check
    CHECK ((worker_id IS NULL AND owner_token IS NULL)
        OR (worker_id IS NOT NULL AND length(btrim(owner_token)) >= 32));

CREATE INDEX IF NOT EXISTS idx_layer1_onchain_worker_lease_expiry
    ON layer1_onchain_worker_leases(expires_at)
    WHERE worker_id IS NOT NULL;
