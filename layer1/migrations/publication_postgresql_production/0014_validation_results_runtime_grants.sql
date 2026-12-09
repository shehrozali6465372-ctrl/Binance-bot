-- Validation records are append-only for the publisher runtime.
-- Reads remain required for deterministic validation reuse; UPDATE/DELETE are forbidden.
REVOKE ALL PRIVILEGES ON TABLE content_draft_validation_results,
    visual_validation_results FROM binance_publisher_app;
GRANT SELECT, INSERT ON TABLE content_draft_validation_results,
    visual_validation_results TO binance_publisher_app;
