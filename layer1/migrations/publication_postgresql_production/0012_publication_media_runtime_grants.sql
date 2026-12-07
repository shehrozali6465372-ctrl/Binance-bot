-- Replace any inherited/default direct grants with the exact publisher runtime matrix.
-- The migrator remains the owner; the application role receives no DDL or DELETE.
REVOKE ALL PRIVILEGES ON TABLE publication_media_upload_intents,
    publication_media_upload_receipts, publication_acceptance_receipts
    FROM binance_publisher_app;
GRANT SELECT, INSERT, UPDATE ON publication_media_upload_intents TO binance_publisher_app;
GRANT SELECT, INSERT ON publication_media_upload_receipts TO binance_publisher_app;
GRANT SELECT, INSERT ON publication_acceptance_receipts TO binance_publisher_app;
REVOKE ALL PRIVILEGES ON SEQUENCE content_draft_validation_sequence_seq,
    visual_validation_sequence_seq FROM binance_publisher_app;
GRANT USAGE, SELECT ON SEQUENCE content_draft_validation_sequence_seq TO binance_publisher_app;
GRANT USAGE, SELECT ON SEQUENCE visual_validation_sequence_seq TO binance_publisher_app;
