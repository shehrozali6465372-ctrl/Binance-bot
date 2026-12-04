-- Submitted association evidence is retained immutably but never trusted by this migration.
CREATE TABLE layer1_onchain_project_domain_associations (
    association_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL CHECK (length(btrim(project_id)) > 0),
    normalized_domain TEXT NOT NULL CHECK (length(btrim(normalized_domain)) > 0),
    network_id TEXT NOT NULL CHECK (length(btrim(network_id)) > 0),
    asset_identifier TEXT NOT NULL CHECK (length(btrim(asset_identifier)) > 0),
    payload_json JSONB NOT NULL,
    lifecycle_state TEXT NOT NULL CHECK (lifecycle_state IN ('PENDING', 'REVOKED', 'SUPERSEDED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_onchain_project_domain_scope
    ON layer1_onchain_project_domain_associations(project_id, normalized_domain, network_id, asset_identifier);
