import os
import unittest
from datetime import datetime, timedelta, timezone


class PostgresEventLifecycleAdapterTests(unittest.TestCase):
    def test_adapter_requires_shared_publication_store_contract(self):
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore
        with self.assertRaisesRegex(TypeError, "PostgreSQL publication store"):
            PostgresEventLifecycleStore(object())

    def test_postgres_adapter_rejects_caller_asserted_resolution_before_database_access(self):
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore
        from layer1.foundation import AnnouncementEvidence

        store = object.__new__(PostgresEventLifecycleStore)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        evidence = AnnouncementEvidence(
            source_id="stable-event-lifecycle-test",
            source_url="https://www.binance.com/en/support/announcement/stable-event-lifecycle-test",
            publisher="Binance", event_type="listing", title="ABC Spot listing",
            published_at=now, observed_at=now, asset_ids=("coingecko:abc",),
            content_hash="a" * 64,
        )
        with self.assertRaisesRegex(ValueError, "verifier-issued"):
            store.observe(
                evidence, verification_state="VERIFIED", resolved=True,
                resolution_evidence_id="evidence:caller-asserted",
            )

    def test_postgres_adapter_rejects_caller_asserted_contradicted_or_stale_state_before_database_access(self):
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore
        from layer1.foundation import AnnouncementEvidence

        store = object.__new__(PostgresEventLifecycleStore)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        evidence = AnnouncementEvidence(
            source_id="stable-event-lifecycle-untrusted-status-test",
            source_url="https://www.binance.com/en/support/announcement/stable-event-lifecycle-untrusted-status-test",
            publisher="Binance", event_type="listing", title="ABC Spot listing",
            published_at=now, observed_at=now, asset_ids=("coingecko:abc",),
            content_hash="c" * 64,
        )
        for state in ("CONTRADICTED", "STALE"):
            with self.subTest(state=state):
                with self.assertRaisesRegex(ValueError, "verifier-issued"):
                    store.observe(evidence, verification_state=state)

    def test_postgres_adapter_rejects_caller_asserted_verified_state_before_database_access(self):
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore
        from layer1.foundation import AnnouncementEvidence

        store = object.__new__(PostgresEventLifecycleStore)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        evidence = AnnouncementEvidence(
            source_id="stable-event-lifecycle-unverified-test",
            source_url="https://www.binance.com/en/support/announcement/stable-event-lifecycle-unverified-test",
            publisher="Binance", event_type="listing", title="ABC Spot listing",
            published_at=now, observed_at=now, asset_ids=("coingecko:abc",),
            content_hash="b" * 64,
        )
        with self.assertRaisesRegex(ValueError, "verifier-issued"):
            store.observe(evidence, verification_state="VERIFIED")

    def test_adapter_does_not_close_shared_postgres_connection(self):
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore

        class Connection:
            closed = False
            def execute(self, *args, **kwargs):
                return None
            def close(self):
                self.closed = True

        class Store:
            conn = Connection()
            def load_event_lifecycle(self, event_id):
                return None
            def sync_event_lifecycle_snapshot(self, connection, event_id):
                return None

        store = Store()
        PostgresEventLifecycleStore(store).close()
        self.assertFalse(store.conn.closed)


_EVENT_TEST_DSN = os.environ.get("TEST_POSTGRES_DSN")


@unittest.skipUnless(_EVENT_TEST_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresEventLifecycleIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.postgres_test_support import validate_postgres_test_target
        validate_postgres_test_target(
            _EVENT_TEST_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip()
        )
        from layer1.publication_postgres import apply_publication_postgres_migrations
        apply_publication_postgres_migrations(_EVENT_TEST_DSN)

    def setUp(self):
        import uuid
        from layer1.publication_postgres import PostgresPublicationStore
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore
        self.owner = PostgresPublicationStore(_EVENT_TEST_DSN)
        self.store = PostgresEventLifecycleStore(self.owner)
        self.suffix = uuid.uuid4().hex
        self.asset_id = "coingecko:event-test-" + self.suffix
        self.source_id = "event-source-" + self.suffix
        self.event_id = None
        self.event_ids = []

    def tearDown(self):
        if self.event_id:
            self.event_ids.append(self.event_id)
        if self.event_ids:
            with self.owner.conn.transaction():
                self.owner.conn.execute("DELETE FROM layer1_event_transitions WHERE event_id = ANY(%s)", (self.event_ids,))
                self.owner.conn.execute("DELETE FROM layer1_event_revisions WHERE event_id = ANY(%s)", (self.event_ids,))
                self.owner.conn.execute("DELETE FROM layer1_event_lifecycle WHERE event_id = ANY(%s)", (self.event_ids,))
        self.owner.close()

    def _observe_verified(self, announcement):
        from tests.event_lifecycle_fixtures import test_receipted_announcement_registry
        registry = test_receipted_announcement_registry(announcement)
        return self.store.sync_announcements([announcement], registry)[0]

    def _evidence(self, revision="a", title="Test listing", body="Listing details", observed_delta=0):
        from layer1.foundation import AnnouncementEvidence, utc_now
        observed = datetime.now(timezone.utc) + timedelta(seconds=observed_delta)
        published = observed - timedelta(minutes=5)
        return AnnouncementEvidence(
            self.source_id,
            "https://www.binance.com/en/support/announcement/" + self.suffix,
            "Binance", "listing", title, published.isoformat(), observed.isoformat(),
            (self.asset_id,), revision * 64, body=body,
        )

    def test_event_lifecycle_survives_fresh_process_reopen(self):
        import subprocess
        import sys
        from pathlib import Path
        from layer1.publication_postgres import PostgresPublicationStore
        from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore

        initial = self._observe_verified(self._evidence("a"))
        self.event_id = initial.event_id
        expected_history = self.store.history(self.event_id)
        self.owner.close()

        child = "\n".join((
            "import os, sys",
            "from layer1.publication_postgres import PostgresPublicationStore",
            "from layer1.event_lifecycle_postgres import PostgresEventLifecycleStore",
            "owner = PostgresPublicationStore(os.environ['TEST_POSTGRES_DSN'])",
            "try:",
            "    store = PostgresEventLifecycleStore(owner)",
            "    record = store.get(sys.argv[1])",
            "    assert record is not None and record.state == 'CONFIRMED'",
            "    assert [item['to_state'] for item in store.history(sys.argv[1])] == ['DISCOVERED', 'UNDER_VERIFICATION', 'CONFIRMED']",
            "finally:",
            "    owner.close()",
        ))
        result = subprocess.run(
            [sys.executable, "-c", child, self.event_id],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=os.environ.copy(), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        self.owner = PostgresPublicationStore(_EVENT_TEST_DSN)
        self.store = PostgresEventLifecycleStore(self.owner)
        self.assertEqual(self.store.get(self.event_id), initial)
        self.assertEqual(self.store.history(self.event_id), expected_history)

    def test_bootstrap_imports_only_missing_sqlite_lifecycle_snapshots(self):
        import tempfile
        from pathlib import Path
        from layer1.event_lifecycle import EventLifecycleStore
        from layer1.foundation import Layer1Store

        temporary = tempfile.TemporaryDirectory()
        legacy = Layer1Store(str(Path(temporary.name) / "legacy.db"))
        try:
            legacy_store = EventLifecycleStore(legacy)
            record = legacy_store.observe(self._evidence("d"), verification_state="UNVERIFIED")
            self.event_ids.append(record.event_id)
            imported = self.store.bootstrap_sqlite_snapshots(legacy.conn)
            self.assertEqual(imported, (record.event_id,))
            self.assertEqual(self.store.get(record.event_id), record)
            self.assertEqual(self.store.bootstrap_sqlite_snapshots(legacy.conn), ())
        finally:
            legacy.close()
            temporary.cleanup()

    def test_postgres_sync_uses_semantic_paraphrase_and_status_change_classifier(self):
        from tests.event_lifecycle_fixtures import test_receipted_announcement_registry

        first = self._evidence(
            "a", title="ABC Spot listing announced",
            body="Binance will list ABC on 2026-12-01. Trading starts at 08:00 UTC.",
        )
        first_registry = test_receipted_announcement_registry(first)
        initial = self.store.sync_announcements([first], first_registry)[0]
        self.event_id = initial.event_id
        self.assertEqual(initial.state, "CONFIRMED")

        paraphrase = self._evidence(
            "b", title=first.title,
            body="Binance is going to list ABC on 2026-12-01. Trading will begin at 08:00 UTC.",
            observed_delta=1,
        )
        paraphrase_registry = test_receipted_announcement_registry(paraphrase)
        unchanged = self.store.sync_announcements([paraphrase], paraphrase_registry)[0]
        self.assertEqual(unchanged.state, "CONFIRMED")

        status_change = self._evidence(
            "c", title=first.title,
            body="Trading for ABC has been suspended at 08:00 UTC on 2026-12-01.",
            observed_delta=2,
        )
        status_registry = test_receipted_announcement_registry(status_change)
        developing = self.store.sync_announcements([status_change], status_registry)[0]
        self.assertEqual(developing.state, "DEVELOPING")
        self.assertEqual(self.store.history(developing.event_id)[-1]["reason_code"], "MATERIAL_NEW_EVIDENCE")

    def test_postgres_sync_accepts_only_verifier_issued_contradicted_and_stale_states(self):
        from dataclasses import replace
        from tests.event_lifecycle_fixtures import (
            test_contradicted_announcement_registry, test_stale_announcement_registry,
        )

        contradicted = self._evidence("a")
        contradicted_registry = test_contradicted_announcement_registry(contradicted)
        disputed_record = self.store.sync_announcements([contradicted], contradicted_registry)[0]
        self.event_ids.append(disputed_record.event_id)
        self.assertEqual(disputed_record.state, "DISPUTED")
        self.assertEqual(self.store.history(disputed_record.event_id)[-1]["reason_code"], "SOURCE_EVIDENCE_CONTRADICTED")

        stale = replace(
            self._evidence("b"),
            source_id=self.source_id + "-stale",
            source_url="https://www.binance.com/en/support/announcement/" + self.suffix + "-stale",
        )
        stale_registry = test_stale_announcement_registry(stale)
        stale_record = self.store.sync_announcements([stale], stale_registry)[0]
        self.event_ids.append(stale_record.event_id)
        self.assertEqual(stale_record.state, "STALE")
        self.assertEqual(self.store.history(stale_record.event_id)[-1]["reason_code"], "SOURCE_EVIDENCE_STALE")

    def test_postgres_direct_api_derives_materiality_from_persisted_revision(self):
        from dataclasses import replace
        from tests.event_lifecycle_fixtures import test_receipted_announcement_registry

        first = self._evidence("a")
        first_registry = test_receipted_announcement_registry(first)
        confirmed = self.store.observe(
            first, verification_state="VERIFIED", claim_registry=first_registry,
        )
        self.event_ids.append(confirmed.event_id)
        self.assertEqual(confirmed.state, "CONFIRMED")

        cosmetic = replace(
            self._evidence("b", title=first.title.upper()),
        )
        cosmetic_registry = test_receipted_announcement_registry(cosmetic)
        still_confirmed = self.store.observe(
            cosmetic, verification_state="VERIFIED", claim_registry=cosmetic_registry,
            materially_new=True,
        )
        self.assertEqual(still_confirmed.state, "CONFIRMED")

        material = self._evidence(
            "c", title="Binance changes ABC listing schedule",
            body="Trading starts at 10:00 UTC.",
        )
        material_registry = test_receipted_announcement_registry(material)
        developing = self.store.observe(
            material, verification_state="VERIFIED", claim_registry=material_registry,
            materially_new=False,
        )
        self.assertEqual(developing.state, "DEVELOPING")
        self.assertEqual(self.store.history(developing.event_id)[-1]["reason_code"], "MATERIAL_NEW_EVIDENCE")

    def test_postgres_event_lifecycle_persists_verified_transitions_and_material_revision(self):
        first = self._evidence("a")
        record = self.store.observe(first, verification_state="UNVERIFIED")
        self.event_id = record.event_id
        self.assertEqual(record.state, "UNDER_VERIFICATION")
        self.assertEqual([item["to_state"] for item in self.store.history(record.event_id)],
                         ["DISCOVERED", "UNDER_VERIFICATION"])

        verified = self._observe_verified(first)
        self.assertEqual(verified.state, "CONFIRMED")
        self.assertEqual(len(self.store.history(record.event_id)), 3)

        changed = self._evidence("b", title="Test listing", body="Listing date moved", observed_delta=1)
        developing = self._observe_verified(changed)
        self.assertEqual(developing.state, "DEVELOPING")
        self.assertEqual(len(self.store.history(record.event_id)), 4)

        replay = self._observe_verified(changed)
        self.assertEqual(replay.state, "DEVELOPING")
        self.assertEqual(len(self.store.history(record.event_id)), 4)


    def test_postgres_mark_stale_rechecks_latest_timestamp_under_event_lock(self):
        from unittest.mock import patch

        initial = self._observe_verified(self._evidence("a"))
        self.event_id = initial.event_id
        original_get = self.store.get
        refreshed = False

        def get_after_concurrent_refresh(event_id):
            nonlocal refreshed
            record = original_get(event_id)
            if not refreshed:
                refreshed = True
                fresh_at = (datetime.now(timezone.utc) + timedelta(seconds=950)).isoformat()
                with self.owner.conn.transaction():
                    self.owner.conn.execute(
                        "UPDATE layer1_event_lifecycle SET last_updated_at=%s,updated_at=%s WHERE event_id=%s",
                        (fresh_at, fresh_at, event_id),
                    )
            return record

        with patch.object(self.store, "get", side_effect=get_after_concurrent_refresh):
            with self.assertRaisesRegex(ValueError, "has not exceeded its freshness window"):
                self.store.mark_stale(
                    initial.event_id,
                    now=(datetime.now(timezone.utc) + timedelta(seconds=1000)).isoformat(),
                    max_age_seconds=100,
                )
        self.assertEqual(original_get(initial.event_id).state, "CONFIRMED")

    def test_postgres_non_material_revision_does_not_reopen_stale_event(self):
        initial = self._observe_verified(self._evidence("a"))
        self.event_id = initial.event_id
        stale = self.store.mark_stale(
            initial.event_id, now=(datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
            max_age_seconds=1,
        )
        revised = self._evidence("b", observed_delta=30)
        result = self._observe_verified(revised)
        self.assertEqual(stale.state, "STALE")
        self.assertEqual(result.state, "STALE")
        self.assertEqual(
            [item["to_state"] for item in self.store.history(initial.event_id)],
            ["DISCOVERED", "UNDER_VERIFICATION", "CONFIRMED", "STALE"],
        )

    def test_postgres_direct_api_cannot_create_resolved_terminal_event_from_caller_string(self):
        initial = self._observe_verified(self._evidence("a"))
        self.event_id = initial.event_id
        with self.assertRaisesRegex(ValueError, "verifier-issued"):
            self.store.observe(
                self._evidence("b"), verification_state="VERIFIED", resolved=True,
                resolution_evidence_id="evidence:explicit-resolution",
            )
        revised = self._evidence("c", observed_delta=30)
        result = self._observe_verified(revised)
        self.assertEqual(result.state, "CONFIRMED")
        self.assertEqual(
            [item["to_state"] for item in self.store.history(initial.event_id)],
            ["DISCOVERED", "UNDER_VERIFICATION", "CONFIRMED"],
        )


if __name__ == "__main__":
    unittest.main()
