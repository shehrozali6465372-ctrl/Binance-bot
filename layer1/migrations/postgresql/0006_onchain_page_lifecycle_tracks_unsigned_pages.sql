ALTER TABLE layer1_onchain_ingestion_page_acceptance_lifecycle
    DROP CONSTRAINT IF EXISTS layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey;

ALTER TABLE layer1_onchain_ingestion_page_acceptance_lifecycle
    ADD CONSTRAINT layer1_onchain_ingestion_page_acceptance_lifecycle_page_id_fkey
    FOREIGN KEY (page_id)
    REFERENCES layer1_onchain_ingestion_pages(page_id);
