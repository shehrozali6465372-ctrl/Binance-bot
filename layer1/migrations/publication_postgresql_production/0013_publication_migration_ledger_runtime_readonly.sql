-- The runtime role verifies migration state but never applies or mutates migrations.
REVOKE ALL PRIVILEGES ON TABLE layer1_schema_migrations FROM binance_publisher_app;
GRANT SELECT ON TABLE layer1_schema_migrations TO binance_publisher_app;
