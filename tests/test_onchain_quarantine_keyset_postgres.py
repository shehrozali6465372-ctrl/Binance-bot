"""Focused PostgreSQL acceptance for AUD-ONCHAIN-108.

This module deliberately does not apply migrations or truncate shared tables.
The approved migration is applied separately and only after the disposable-target
TLS/database guard succeeds. Test rows use unique identities and are cleaned up.
"""
from __future__ import annotations

import os
import unittest
from uuid import uuid4

TEST_DSN = os.environ.get("TEST_POSTGRES_DSN", "").strip()


@unittest.skipUnless(TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresQuarantineKeysetAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.postgres_test_support import validate_postgres_test_target
        validate_postgres_test_target(
            TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip(),
        )

    def test_keyset_order_and_checkpoint_progress_are_durable(self):
        import psycopg
        from layer1.onchain_postgres import (
            PostgresOnChainIngestionStore, StaleCheckpointError,
        )
        from layer1.onchain_worker_leases import PostgresOnChainWorkerLeaseStore

        suffix = uuid4().hex
        cursor_key = "solana:keyset:acceptance:" + suffix
        scope = "address:wallet-test:mapping:sol-usdc-v1:" + suffix
        identity = ("solana-mainnet", "alchemy", scope)
        page_id = uuid4().hex + uuid4().hex
        receipt_digest = uuid4().hex + uuid4().hex
        store = PostgresOnChainIngestionStore(TEST_DSN)
        leases = PostgresOnChainWorkerLeaseStore(TEST_DSN)
        worker_lease = leases.acquire(*identity, "quarantine-keyset-test", lease_seconds=120)
        conn = psycopg.connect(TEST_DSN, autocommit=True)
        try:
            first_checkpoint = {
                "next_slot": 300,
                "quarantine_replay_after": [1, 0, "sig-a"],
            }
            store.advance_checkpoint(
                cursor_key, first_checkpoint, expected_cursor=None,
                scope_identity=identity, worker_lease=worker_lease,
            )
            self.assertEqual(store.get_checkpoint(cursor_key), first_checkpoint)
            with self.assertRaises(StaleCheckpointError):
                store.advance_checkpoint(
                    cursor_key, {"next_slot": 301}, expected_cursor=None,
                    scope_identity=identity, worker_lease=worker_lease,
                )
            self.assertEqual(store.get_checkpoint(cursor_key), first_checkpoint)

            conn.execute(
                """INSERT INTO layer1_onchain_ingestion_pages
                   (page_id, cursor_key, page_material_json, receipt_sha256, receipts_json)
                   VALUES (%s, %s, '{}'::jsonb, %s, '[]'::jsonb)""",
                (page_id, cursor_key, receipt_digest),
            )
            for slot, tx_index, signature in (
                (1, 0, "sig-a"), (1, 1, "sig-b"), (2, 0, "sig-c"),
            ):
                conn.execute(
                    """INSERT INTO layer1_onchain_solana_quarantine
                       (network_id, provider, scope, signature, slot, transaction_index,
                        block_hash, payload_json, source_page_id, status)
                       VALUES ('solana-mainnet', 'alchemy', %s, %s, %s, %s,
                               'block', '{}'::jsonb, %s, 'PENDING')""",
                    (scope, signature, slot, tx_index, page_id),
                )
            rows = store.list_pending_solana_quarantine(
                "solana-mainnet", "alchemy", scope, limit=2,
                after=(1, 0, "sig-a"),
            )
            self.assertEqual(
                [(row["slot"], row["transaction_index"], row["signature"]) for row in rows],
                [(1, 1, "sig-b"), (2, 0, "sig-c")],
            )
            self.assertEqual(
                len(store.list_pending_solana_quarantine(
                    "solana-mainnet", "alchemy", scope, limit=10,
                )),
                3,
            )
        finally:
            conn.execute(
                "DELETE FROM layer1_onchain_solana_quarantine WHERE network_id='solana-mainnet' AND provider='alchemy' AND scope=%s",
                (scope,),
            )
            conn.execute("DELETE FROM layer1_onchain_ingestion_pages WHERE page_id=%s", (page_id,))
            conn.execute("DELETE FROM layer1_onchain_ingestion_checkpoints WHERE cursor_key=%s", (cursor_key,))
            conn.close()
            leases.release(worker_lease)
            leases.close()
            store.close()
