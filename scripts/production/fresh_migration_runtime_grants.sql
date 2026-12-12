-- Fresh migrator-owned PostgreSQL bootstrap: grant only the audited runtime matrix.
-- Run as a standalone psql script after all curated migrations; do not source it
-- inside another transaction. The explicit transaction keeps SET LOCAL ROLE active
-- for every grant and makes the complete ACL installation atomic.
-- Invocation: psql "$PRODUCTION_DSN" --set=ON_ERROR_STOP=1 --file=scripts/production/fresh_migration_runtime_grants.sql
-- Future migrator-owned objects must remain readable by the dedicated logical-backup role.
-- Existing objects and future objects are both covered with SELECT-only backup access.
-- No application write access or PUBLIC access is introduced.
-- No broad grants, PUBLIC grants, owner SET/INHERIT membership, or runtime DDL authority are introduced.
-- Neon may retain the PostgreSQL 16+ bootstrap ADMIN-only membership for the trusted database owner.
BEGIN;
SET LOCAL ROLE binance_publisher_migrator;
GRANT SELECT, INSERT ON TABLE public."content_draft_validation_results" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."content_draft_versions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."editorial_brief_versions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."image_generation_artifacts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_claim_verification_runs" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_event_lifecycle" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_event_revisions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_event_transitions" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public."layer1_identity_proofs" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_asset_mappings" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_blocks" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_checkpoints" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_ingestion_page_acceptance_lifecycle" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_ingestion_page_acceptances" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_pages" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_observations" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_project_domain_association_events" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_project_domain_associations" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_provider_quota_buckets" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_provider_request_buckets" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_solana_quarantine" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_solana_slot_journal" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_transfer_events" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_worker_leases" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_research_package_versions" TO binance_publisher_app;
GRANT SELECT, INSERT, DELETE ON TABLE public."layer1_run_lease" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_runs" TO binance_publisher_app;
GRANT SELECT ON TABLE public."layer1_schema_migrations" TO binance_publisher_app;
GRANT INSERT ON TABLE public."metrics" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."opportunity_decisions" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."post_analytics" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."posts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_acceptance_receipts" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_attempts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_authorizations" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_media_upload_intents" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_media_upload_receipts" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_quota_reservations" TO binance_publisher_app;
GRANT INSERT ON TABLE public."publication_reconciliation_events" TO binance_publisher_app;
GRANT INSERT ON TABLE public."runs" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."visual_validation_results" TO binance_publisher_app;
GRANT SELECT, USAGE ON SEQUENCE public."content_draft_validation_sequence_seq", public."layer1_event_transitions_transition_id_seq", public."layer1_onchain_project_domain_association_events_event_id_seq", public."metrics_id_seq", public."post_analytics_id_seq", public."posts_id_seq", public."publication_attempts_id_seq", public."runs_id_seq", public."visual_validation_sequence_seq" TO binance_publisher_app;

-- Ensure current objects are readable by the logical-backup role.
GRANT SELECT ON ALL TABLES IN SCHEMA public TO binance_backup_reader;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO binance_backup_reader;

-- Ensure future tables created by the migrator are included in pg_dump backups.
ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_migrator IN SCHEMA public
    GRANT SELECT ON TABLES TO binance_backup_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_migrator IN SCHEMA public
    GRANT SELECT ON SEQUENCES TO binance_backup_reader;
COMMIT;
