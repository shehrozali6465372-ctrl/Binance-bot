-- Append-only audit events for project-domain association submissions and future lifecycle decisions.
CREATE TABLE layer1_onchain_project_domain_association_events (
    event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    association_id TEXT NOT NULL REFERENCES layer1_onchain_project_domain_associations(association_id),
    event_type TEXT NOT NULL CHECK (event_type IN ('SUBMITTED', 'VERIFICATION_REJECTED', 'REVOKED', 'SUPERSEDED', 'REVALIDATED')),
    event_payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_onchain_project_domain_events_association
    ON layer1_onchain_project_domain_association_events(association_id, event_id);
REVOKE UPDATE, DELETE ON layer1_onchain_project_domain_associations FROM PUBLIC;
REVOKE UPDATE, DELETE ON layer1_onchain_project_domain_association_events FROM PUBLIC;
