CREATE INDEX IF NOT EXISTS idx_onchain_transfer_event_keyset
    ON layer1_onchain_transfer_events (
        network_id COLLATE "C",
        block_number,
        transaction_hash COLLATE "C",
        event_id COLLATE "C",
        provider COLLATE "C",
        scope COLLATE "C"
    );
