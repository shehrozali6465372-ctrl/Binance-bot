CREATE INDEX IF NOT EXISTS idx_onchain_ingestion_pages_scope_page_id
    ON layer1_onchain_ingestion_pages(scope_identity, page_id);
