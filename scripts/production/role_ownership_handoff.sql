-- ONE-TIME OWNER-ONLY ROLE HANDOFF. DO NOT RUN BEFORE ALL 25 SOURCE MIGRATIONS ARE APPLIED.
-- Connect as binance_publisher_owner. Execute the entire file in ONE transaction.
-- This is not a normal migration; do not run it as binance_publisher_migration_login.
-- It transfers 47 tables: 35 existing owner-owned tables plus 12 tables created by the initial owner-run migrations.
-- Three pre-existing tables are already migrator-owned and are intentionally excluded.
-- Afterward run scripts/audit_onchain_postgres_roles.py and verify every gate before production GO.

GRANT CREATE ON SCHEMA public TO binance_publisher_migrator;
GRANT binance_publisher_migrator TO binance_publisher_owner WITH SET TRUE;

ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_owner REVOKE ALL ON TABLES FROM binance_publisher_app;
ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_owner IN SCHEMA public REVOKE ALL ON TABLES FROM binance_publisher_app;
ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_owner REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE binance_publisher_owner IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC;

ALTER TABLE public."content_draft_versions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."editorial_brief_versions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."image_generation_artifacts" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_announcement_evidence" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_announcement_revisions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_candidate_rejections" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_candidate_scores" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_candidates" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_claim_verification_runs" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_event_lifecycle" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_event_revisions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_event_transitions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_identity_proofs" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_market_analyses" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_market_observations" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_asset_mappings" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_ingestion_blocks" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_ingestion_checkpoints" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_observations" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_solana_slot_journal" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_transfer_events" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_research_package_versions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_run_lease" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_runs" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_trend_clusters" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_trend_signals" OWNER TO binance_publisher_migrator;
ALTER TABLE public."metrics" OWNER TO binance_publisher_migrator;
ALTER TABLE public."opportunity_decisions" OWNER TO binance_publisher_migrator;
ALTER TABLE public."post_analytics" OWNER TO binance_publisher_migrator;
ALTER TABLE public."posts" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_attempts" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_authorizations" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_quota_reservations" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_reconciliation_events" OWNER TO binance_publisher_migrator;
ALTER TABLE public."runs" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_project_domain_association_events" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_project_domain_associations" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_ingestion_page_acceptances" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_ingestion_page_acceptance_lifecycle" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_ingestion_pages" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_provider_quota_buckets" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_provider_request_buckets" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_solana_quarantine" OWNER TO binance_publisher_migrator;
ALTER TABLE public."layer1_onchain_worker_leases" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_acceptance_receipts" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_media_upload_intents" OWNER TO binance_publisher_migrator;
ALTER TABLE public."publication_media_upload_receipts" OWNER TO binance_publisher_migrator;

SET LOCAL ROLE binance_publisher_migrator;
ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM binance_publisher_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM binance_publisher_app;
ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, USAGE ON SEQUENCES TO binance_publisher_app;

REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM binance_publisher_app;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM binance_publisher_app;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;

GRANT SELECT, INSERT ON TABLE public."layer1_onchain_project_domain_associations" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_asset_mappings" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_observations" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_ingestion_page_acceptances" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_ingestion_page_acceptance_lifecycle" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_onchain_project_domain_association_events" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_checkpoints" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_pages" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_transfer_events" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_ingestion_blocks" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_solana_slot_journal" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_solana_quarantine" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_provider_quota_buckets" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_provider_request_buckets" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_onchain_worker_leases" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public."layer1_identity_proofs" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_event_lifecycle" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_event_revisions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_event_transitions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_research_package_versions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."editorial_brief_versions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."content_draft_versions" TO binance_publisher_app;
GRANT INSERT ON TABLE public."content_draft_validation_results" TO binance_publisher_app;
GRANT INSERT ON TABLE public."visual_validation_results" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."image_generation_artifacts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."opportunity_decisions" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."layer1_claim_verification_runs" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_attempts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_authorizations" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_quota_reservations" TO binance_publisher_app;
GRANT INSERT ON TABLE public."publication_reconciliation_events" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."publication_media_upload_intents" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_media_upload_receipts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."publication_acceptance_receipts" TO binance_publisher_app;
GRANT SELECT, INSERT ON TABLE public."posts" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."post_analytics" TO binance_publisher_app;
GRANT INSERT ON TABLE public."metrics" TO binance_publisher_app;
GRANT INSERT ON TABLE public."runs" TO binance_publisher_app;
GRANT SELECT, INSERT, DELETE ON TABLE public."layer1_run_lease" TO binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON TABLE public."layer1_runs" TO binance_publisher_app;
GRANT SELECT ON TABLE public."layer1_schema_migrations" TO binance_publisher_app;

GRANT SELECT, USAGE ON SEQUENCE public."content_draft_validation_sequence_seq", public."layer1_event_transitions_transition_id_seq", public."layer1_onchain_project_domain_association_events_event_id_seq", public."metrics_id_seq", public."post_analytics_id_seq", public."posts_id_seq", public."publication_attempts_id_seq", public."runs_id_seq", public."visual_validation_sequence_seq" TO binance_publisher_app;

RESET ROLE;
REVOKE SET OPTION FOR binance_publisher_migrator FROM binance_publisher_owner;
