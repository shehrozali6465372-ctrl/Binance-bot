CREATE INDEX IF NOT EXISTS idx_layer1_onchain_mapping_observation_id
    ON layer1_onchain_observations(mapping_id, observation_id);
