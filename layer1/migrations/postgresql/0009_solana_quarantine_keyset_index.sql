-- Match the deterministic keyset continuation order used by quarantine recovery.
DROP INDEX IF EXISTS idx_solana_quarantine_pending;
CREATE INDEX idx_solana_quarantine_pending_keyset
    ON layer1_onchain_solana_quarantine(
        network_id, provider, scope, status, slot, transaction_index, signature COLLATE "C"
    );
