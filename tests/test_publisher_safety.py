import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import main


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = json.dumps(payload).encode("utf-8")
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.payload if size < 0 else self.payload[:size]


class PublisherSafetyTests(unittest.TestCase):
    def test_binance_publish_response_reader_is_bounded(self):
        read_sizes = []

        class OversizedResponse:
            def read(self, size=-1):
                read_sizes.append(size)
                return b"x" * size

        with self.assertRaisesRegex(ValueError, "Binance response exceeds the 1048576-byte limit"):
            main._read_bounded_binance_response(OversizedResponse())
        self.assertEqual(read_sizes, [1024 * 1024 + 1])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.db_path = str(Path(self.tmp.name) / "agent.db")
        self.config = replace(
            main.CONFIG,
            database_path=self.db_path,
            dry_run=False,
            publisher_enabled=True,
            square_api_key="test-key-not-real",
            http_timeout_seconds=1,
        )
        self.publisher = main.PostPublisher(self.config)

    def tearDown(self):
        self.publisher.db.close()
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def _save_test_editorial_brief(self, research_id, event_id, approved_claim_ids=("a" * 64,)):
        from layer1.editorial_strategy import EditorialBrief, EditorialBriefStore, editorial_brief_payload_hash

        payload = {
            "event_id": event_id, "angle_id": "angle:" + research_id,
            "research_package_id": research_id,
            "research_question": "Explain the verified asset context",
            "format": "MARKET_MOVEMENT_EXPLAINER", "angle": "Use only approved facts",
            "audience": "Binance Square readers", "tone": "analytical and cautious",
            "min_words": 20, "max_words": 120, "outline": ("State verified evidence",),
            "approved_claim_ids": tuple(sorted(approved_claim_ids)),
            "prohibited_claims": (), "uncertainty_notes": (),
            "status": "READY", "policy_version": "publisher-safety-test-v1",
        }
        brief_hash = editorial_brief_payload_hash(payload)
        brief = EditorialBrief(
            event_id=event_id, angle_id=payload["angle_id"], brief_id=brief_hash,
            version=0, research_package_id=research_id,
            research_question=payload["research_question"], format=payload["format"],
            angle=payload["angle"], audience=payload["audience"], tone=payload["tone"],
            min_words=payload["min_words"], max_words=payload["max_words"],
            outline=payload["outline"], approved_claim_ids=payload["approved_claim_ids"],
            prohibited_claims=payload["prohibited_claims"],
            uncertainty_notes=payload["uncertainty_notes"], status="READY",
            brief_hash=brief_hash, policy_version=payload["policy_version"],
        )
        return EditorialBriefStore(self.publisher.db.conn).save(brief).brief_id

    def _authorization(self, coin, content, image_hashes=None, event_state="NO_EVENT"):
        from layer1.content_generation import DraftStore
        from layer1.publication_authorization import PublicationAuthorizationEngine
        coin = dict(coin)
        symbol = str(coin.get("symbol") or "").upper()
        coin.setdefault("asset_id", "coingecko:" + symbol.lower())
        hashes = list(image_hashes or [])
        engine = PublicationAuthorizationEngine(self.publisher.db.conn)
        reservation = engine.reserve_daily_quota(symbol=symbol, daily_limit=100)
        draft_hash = main.hashlib.sha256(content.encode("utf-8")).hexdigest()
        draft_store = DraftStore(self.publisher.db.conn)
        research_id = "research:test:" + coin["asset_id"]
        event_id = "event:test" if event_state != "NO_EVENT" else "no-event:" + research_id
        brief_id = self._save_test_editorial_brief(research_id, event_id)
        draft_store.save_draft(
            content, asset_id=coin["asset_id"],
            research_package_id=research_id,
            editorial_brief_id=brief_id,
            approved_claim_ids=("a" * 64,),
        )
        self.publisher.db.conn.execute("""
            CREATE TABLE IF NOT EXISTS layer1_event_lifecycle (
                event_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, state TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'other'
            )
        """)
        if event_state != "NO_EVENT":
            self.publisher.db.conn.execute(
                "INSERT OR REPLACE INTO layer1_event_lifecycle(event_id, asset_id, state) VALUES (?, ?, ?)",
                ("event:test", coin["asset_id"], event_state),
            )
        self.publisher.db.conn.commit()
        draft_store.save_text_validation(
            draft_hash=draft_hash, status="PASS", reasons=(),
            validation_version="content-verification-v2-claim-attribution",
            verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(content, asset_id=coin["asset_id"], symbol=symbol),
        )
        for image_hash in hashes:
            draft_store.save_visual_validation(
                draft_hash=draft_hash, image_hash=image_hash,
                status="PASS", reasons=(), validation_version="visual-quality-v3",
            )
            artifact_metadata = {
                "provider": "cloudflare_workers_ai",
                "model": "@cf/black-forest-labs/flux-2-klein-4b",
                "generated_at": "2026-11-28T00:00:00Z",
                "prompt_hash": main.hashlib.sha256(("prompt:" + image_hash).encode()).hexdigest(),
                "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
                "source_image_hash": main.hashlib.sha256(("source:" + image_hash).encode()).hexdigest(),
                "final_image_hash": image_hash,
                "draft_hash": draft_hash,
                "asset_id": coin["asset_id"],
                "symbol": symbol,
                "dimensions": [1024, 1024],
            }
            draft_store.save_image_artifact(
                artifact_metadata, image_path="/tmp/publisher-test-image.png",
            )
        auth = engine.authorize(
            symbol=symbol, asset_id=coin["asset_id"], content=content,
            image_hashes=hashes, eligibility_snapshot_at=main.utc_now(),
            eligibility_max_age_seconds=300, event_state=event_state,
            evidence_status="VERIFIED", text_validation_status="PASS",
            visual_validation_status="PASS" if hashes else "NOT_REQUIRED",
            quota_reservation_id=reservation,
            repetition_hard_hours=self.config.repetition_hard_hours,
        )
        return coin, auth, hashes

    def _publish(self, coin, content, image_list=None):
        try:
            coin, auth, hashes = self._authorization(coin, content)
        except ValueError as exc:
            return main.PublishResult(status="FAILED_CONFIRMED", error=str(exc))
        return self.publisher.publish(
            coin, content, image_list=image_list,
            authorization=auth, image_hashes=hashes,
        )

    def test_publisher_rejects_image_url_without_matching_persisted_upload_receipt(self):
        image_hash = "d" * 64
        content = "Authorized image receipt boundary test"
        coin, authorization, hashes = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        with patch("main._open_binance_publish_no_redirect") as opener:
            result = self.publisher.publish(
                coin, content, image_list=["https://bin.bnbstatic.com/unbound-image"],
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("upload receipt", result.error.lower())
        opener.assert_not_called()

    def test_publisher_rejects_sqlite_only_media_receipt_for_publication(self):
        from layer1.content_generation import DraftStore
        image_hash = "e" * 64
        content = "Authorized image receipt success fixture"
        coin, authorization, hashes = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        draft_store = DraftStore(self.publisher.db.conn)
        owner_token = "a" * 64
        claim = draft_store.claim_media_upload_intent(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash, image_hash=image_hash,
            owner_token=owner_token,
        )
        self.assertEqual(claim["status"], "CLAIMED")
        self.assertTrue(draft_store.mark_media_upload_started(
            authorization_id=authorization.authorization_id, image_hash=image_hash,
            owner_token=owner_token, fencing_token=claim["fencing_token"],
        ))
        image_url = "https://bin.bnbstatic.com/authorized-image"
        receipt_id = draft_store.save_media_upload_receipt(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash,
            image_hash=image_hash,
            image_url=image_url, intent_owner_token=owner_token,
            fencing_token=claim["fencing_token"],
        )
        self.assertTrue(receipt_id)
        with patch("main._open_binance_publish_no_redirect") as opener:
            result = self.publisher.publish(
                coin, content, image_list=[image_url],
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("durable PostgreSQL", result.error)
        opener.assert_not_called()

    def test_authorized_media_retry_reuses_real_sqlite_receipt_without_second_upload(self):
        import hashlib
        from image_engine import upload_authorized_image
        from layer1.content_generation import DraftStore

        image_bytes = b"persisted media retry exact image bytes"
        image_hash = hashlib.sha256(image_bytes).hexdigest()
        content = "Retry must reuse a durable exact media receipt"
        coin, authorization, hashes = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        self.assertEqual(tuple(hashes), (image_hash,))
        store = DraftStore(self.publisher.db.conn)
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "authorized.png"
            image_path.write_bytes(image_bytes)
            upload_calls = []
            common = dict(
                authorization=authorization, dry_run=False, publisher_enabled=True,
                image_path=str(image_path), api_key="test-key-not-real",
                symbol="ABC", asset_id=coin["asset_id"], content=content,
                image_hashes=hashes,
                visual_validation_check=store.visual_validation_is_current_pass,
                media_receipt_store=store.save_media_upload_receipt,
                media_receipt_loader=store.load_media_upload_receipt,
                media_intent_claim=store.claim_media_upload_intent,
                media_intent_start=store.mark_media_upload_started,
            )
            first_url = upload_authorized_image(
                **common,
                upload_fn=lambda path, key: upload_calls.append(Path(path).read_bytes())
                or "https://bin.bnbstatic.com/media/retry-safe.png",
            )
            second_url = upload_authorized_image(
                **common,
                upload_fn=lambda path, key: self.fail("persisted receipt must prevent another external upload"),
            )
        self.assertEqual(first_url, "https://bin.bnbstatic.com/media/retry-safe.png")
        self.assertEqual(second_url, first_url)
        self.assertEqual(upload_calls, [image_bytes])
        receipt = store.load_media_upload_receipt(authorization.authorization_id, image_hash)
        self.assertEqual(receipt["image_url"], first_url)
        intent = self.publisher.db.conn.execute(
            "SELECT state,fencing_token FROM authorized_media_upload_intents WHERE authorization_id=? AND image_hash=?",
            (authorization.authorization_id,image_hash),
        ).fetchone()
        self.assertEqual(intent[0], "COMPLETED")
        self.assertEqual(intent[1], 1)

    def test_sqlite_media_receipt_validation_and_insert_are_one_atomic_boundary(self):
        from layer1.content_generation import DraftStore
        image_hash = "8" * 64
        content = "Media receipt validation reads must run under the write transaction"
        coin, authorization, _ = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        store = DraftStore(self.publisher.db.conn)
        owner_token = "b" * 64
        claim = store.claim_media_upload_intent(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash, image_hash=image_hash,
            owner_token=owner_token,
        )
        self.assertEqual(claim["status"], "CLAIMED")
        self.assertTrue(store.mark_media_upload_started(
            authorization_id=authorization.authorization_id, image_hash=image_hash,
            owner_token=owner_token, fencing_token=claim["fencing_token"],
        ))
        original_check = store.visual_validation_is_current_pass
        transaction_states = []

        def observe_transaction(draft_hash, checked_image_hash):
            transaction_states.append(self.publisher.db.conn.in_transaction)
            return original_check(draft_hash, checked_image_hash)

        with patch.object(store, "visual_validation_is_current_pass", side_effect=observe_transaction):
            receipt_id = store.save_media_upload_receipt(
                authorization_id=authorization.authorization_id,
                quota_reservation_id=authorization.quota_reservation_id,
                draft_hash=authorization.content_hash, image_hash=image_hash,
                image_url="https://bin.bnbstatic.com/atomic-image",
                intent_owner_token=owner_token, fencing_token=claim["fencing_token"],
            )
        self.assertTrue(receipt_id)
        self.assertEqual(transaction_states, [True])
        self.assertFalse(self.publisher.db.conn.in_transaction)
        self.assertEqual(
            store.load_media_upload_receipt(authorization.authorization_id, image_hash)["receipt_id"],
            receipt_id,
        )

    def test_sqlite_media_receipt_rejects_persisted_image_not_in_authorization_snapshot(self):
        from layer1.content_generation import DraftStore
        authorized_hash = "f" * 64
        unauthorized_hash = "9" * 64
        content = "SQLite media receipt must bind the exact authorization image set"
        coin, authorization, _ = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[authorized_hash],
        )
        store = DraftStore(self.publisher.db.conn)
        draft_hash = authorization.content_hash
        store.save_visual_validation(
            draft_hash=draft_hash, image_hash=unauthorized_hash,
            status="PASS", reasons=(), validation_version="visual-quality-v3",
        )
        artifact_metadata = {
            "provider": "cloudflare_workers_ai",
            "model": "@cf/black-forest-labs/flux-2-klein-4b",
            "generated_at": "2026-11-28T00:00:00Z",
            "prompt_hash": main.hashlib.sha256(b"unauthorized-prompt").hexdigest(),
            "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
            "source_image_hash": main.hashlib.sha256(b"unauthorized-source").hexdigest(),
            "final_image_hash": unauthorized_hash,
            "draft_hash": draft_hash,
            "asset_id": coin["asset_id"],
            "symbol": "ABC",
            "dimensions": [1024, 1024],
        }
        store.save_image_artifact(artifact_metadata, image_path="/tmp/unapproved-image.png")
        with self.assertRaisesRegex(ValueError, "authorization"):
            store.save_media_upload_receipt(
                authorization_id=authorization.authorization_id,
                quota_reservation_id=authorization.quota_reservation_id,
                draft_hash=draft_hash, image_hash=unauthorized_hash,
                image_url="https://bin.bnbstatic.com/unapproved-image",
            )

    def _submitting_attempt_for_authorization(self, coin, content, authorization):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        key = self.publisher._idempotency_key(coin["symbol"], content, [])
        content_hash = main.hashlib.sha256(content.encode("utf-8")).hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, coin["symbol"], content_hash))
        attempt = self.publisher.db.conn.execute(
            "SELECT id FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        engine = PublicationAuthorizationEngine(self.publisher.db.conn)
        engine.bind_attempt(authorization.quota_reservation_id, int(attempt["id"]))
        engine.mark_quota_status(authorization.quota_reservation_id, "SUBMITTING")
        return int(attempt["id"])

    def test_provider_acceptance_receipt_recovers_canonical_post_and_finalizes_atomically(self):
        from layer1.publication_acceptance import (
            record_sqlite_provider_acceptance, recover_sqlite_publication_from_receipt,
        )
        content = "Exact accepted draft is reconstructed only from a durable receipt"
        coin, authorization, _ = self._authorization({"symbol": "ABC"}, content)
        attempt_id = self._submitting_attempt_for_authorization(coin, content, authorization)
        receipt = record_sqlite_provider_acceptance(
            self.publisher.db.conn, attempt_id=attempt_id,
            authorization_id=authorization.authorization_id, symbol="ABC",
            content_hash=authorization.content_hash, remote_post_id="receipt-post-abc",
            share_link="https://www.binance.com/square/post/receipt-post-abc",
            http_status=200, provider_code="000000",
            observed_at="2026-11-28T12:00:00+00:00",
        )
        result = recover_sqlite_publication_from_receipt(
            self.publisher.db.conn, attempt_id=attempt_id,
        )
        self.assertEqual(result["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(result["receipt_id"], receipt["receipt_id"])
        post = self.publisher.db.conn.execute(
            "SELECT content,coin_symbol,metadata FROM posts WHERE id=?", (result["post_id"],),
        ).fetchone()
        metadata = json.loads(post["metadata"])
        self.assertEqual(post["content"], content)
        self.assertEqual(post["coin_symbol"], "ABC")
        self.assertEqual(metadata["authorization_id"], authorization.authorization_id)
        self.assertEqual(metadata["acceptance_receipt_id"], receipt["receipt_id"])
        attempt = self.publisher.db.conn.execute(
            "SELECT status,remote_post_id FROM publication_attempts WHERE id=?", (attempt_id,),
        ).fetchone()
        quota = self.publisher.db.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertEqual(tuple(attempt), ("PUBLISHED_CONFIRMED", "receipt-post-abc"))
        self.assertEqual(quota["status"], "PUBLISHED_CONFIRMED")
        again = recover_sqlite_publication_from_receipt(self.publisher.db.conn, attempt_id=attempt_id)
        self.assertEqual(again["post_id"], result["post_id"])
        self.assertEqual(self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)

    def test_provider_acceptance_receipt_rejects_ambiguous_or_mismatched_provider_response(self):
        from layer1.publication_acceptance import record_sqlite_provider_acceptance
        content = "Do not turn an ambiguous response into acceptance proof"
        coin, authorization, _ = self._authorization({"symbol": "ABC"}, content)
        attempt_id = self._submitting_attempt_for_authorization(coin, content, authorization)
        for code, status, remote_id in (("-1", 200, "receipt-post"), ("000000", 504, "receipt-post"),
                                        ("000000", 200, "bad id with spaces")):
            with self.subTest(code=code, status=status, remote_id=remote_id):
                with self.assertRaises(ValueError):
                    record_sqlite_provider_acceptance(
                        self.publisher.db.conn, attempt_id=attempt_id,
                        authorization_id=authorization.authorization_id, symbol="ABC",
                        content_hash=authorization.content_hash, remote_post_id=remote_id,
                        share_link="", http_status=status, provider_code=code,
                        observed_at="2026-11-28T12:00:00+00:00",
                    )
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM publication_acceptance_receipts"
        ).fetchone()[0], 0)

    def test_canonical_recovery_refuses_conflicting_remote_identity_already_on_attempt(self):
        from layer1.publication_acceptance import record_sqlite_provider_acceptance, recover_sqlite_publication_from_receipt
        content = "Do not overwrite a conflicting remote identity"
        coin, authorization, _ = self._authorization({"symbol": "ABC"}, content)
        attempt_id = self._submitting_attempt_for_authorization(coin, content, authorization)
        record_sqlite_provider_acceptance(
            self.publisher.db.conn, attempt_id=attempt_id,
            authorization_id=authorization.authorization_id, symbol="ABC",
            content_hash=authorization.content_hash, remote_post_id="receipt-canonical-id",
            share_link="", http_status=200, provider_code="000000",
            observed_at="2026-11-28T12:00:00+00:00",
        )
        self.publisher.db.conn.execute(
            "UPDATE publication_attempts SET remote_post_id='different-remote-id' WHERE id=?",
            (attempt_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(ValueError, "recoverable publication attempt"):
            recover_sqlite_publication_from_receipt(self.publisher.db.conn, attempt_id=attempt_id)
        self.assertEqual(self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 0)

    def test_canonical_recovery_rejects_tampered_authorization_snapshot(self):
        from layer1.publication_acceptance import record_sqlite_provider_acceptance, recover_sqlite_publication_from_receipt
        content = "Recovery must reject tampered authorization snapshot"
        coin, authorization, _ = self._authorization({"symbol": "ABC"}, content)
        attempt_id = self._submitting_attempt_for_authorization(coin, content, authorization)
        record_sqlite_provider_acceptance(
            self.publisher.db.conn, attempt_id=attempt_id,
            authorization_id=authorization.authorization_id, symbol="ABC",
            content_hash=authorization.content_hash, remote_post_id="tamper-proof-post",
            share_link="", http_status=200, provider_code="000000",
            observed_at="2026-11-28T12:00:00+00:00",
        )
        self.publisher.db.conn.execute(
            "UPDATE publication_authorizations SET payload_json=json_set(payload_json,'$.symbol','EVIL') WHERE authorization_id=?",
            (authorization.authorization_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(ValueError, "snapshot integrity"):
            recover_sqlite_publication_from_receipt(self.publisher.db.conn, attempt_id=attempt_id)
        self.assertEqual(self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 0)

    def test_canonical_recovery_refuses_missing_receipt(self):
        from layer1.publication_acceptance import recover_sqlite_publication_from_receipt
        from layer1.publication_authorization import PublicationAuthorizationEngine
        PublicationAuthorizationEngine(self.publisher.db.conn)
        with self.assertRaisesRegex(ValueError, "receipt is missing"):
            recover_sqlite_publication_from_receipt(self.publisher.db.conn, attempt_id=1)

    def test_authorization_snapshot_is_durably_persisted_before_publication(self):
        content = "Persist exact authorization snapshot before any publication"
        coin, authorization, _ = self._authorization({"symbol": "ABC"}, content)
        row = self.publisher.db.conn.execute(
            "SELECT authorization_id,payload_json FROM publication_authorizations WHERE authorization_id=?",
            (authorization.authorization_id,),
        ).fetchone()
        self.assertIsNotNone(row)
        payload = json.loads(row["payload_json"])
        self.assertEqual(row["authorization_id"], authorization.authorization_id)
        self.assertEqual(payload["draft_id"], authorization.draft_id)
        self.assertEqual(payload["content_hash"], authorization.content_hash)
        self.assertEqual(payload["quota_reservation_id"], authorization.quota_reservation_id)
        self.assertEqual(payload["approved_claim_ids"], list(authorization.approved_claim_ids))

    def test_publisher_persists_acceptance_receipt_before_canonical_post_write(self):
        content = "Acceptance receipt must precede canonical post persistence"
        coin, authorization, hashes = self._authorization({"symbol": "ABC"}, content)
        response = FakeResponse({"code": "000000", "data": {"id": "receipt-publisher-post"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response):
            result = self.publisher.publish(coin, content, authorization=authorization, image_hashes=hashes)
        self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
        receipt = self.publisher.db.conn.execute(
            "SELECT * FROM publication_acceptance_receipts WHERE remote_post_id=?",
            ("receipt-publisher-post",),
        ).fetchone()
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["authorization_id"], authorization.authorization_id)
        self.assertEqual(receipt["content_hash"], authorization.content_hash)
        self.assertEqual(receipt["provider_code"], "000000")
        post = self.publisher.db.conn.execute(
            "SELECT metadata FROM posts WHERE id=?", (result.local_post_id,),
        ).fetchone()
        metadata = json.loads(post["metadata"])
        self.assertEqual(metadata["acceptance_receipt_id"], receipt["receipt_id"])

    def test_receipt_persistence_failure_keeps_provider_outcome_unknown(self):
        content = "Do not finalize when durable receipt persistence fails"
        coin, authorization, hashes = self._authorization({"symbol": "ABC"}, content)
        response = FakeResponse({"code": "000000", "data": {"id": "receipt-write-failure"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response), \
             patch("layer1.publication_acceptance.record_sqlite_provider_acceptance", side_effect=sqlite3.OperationalError("receipt ledger unavailable")):
            result = self.publisher.publish(coin, content, authorization=authorization, image_hashes=hashes)
        self.assertEqual(result.status, "PUBLICATION_UNKNOWN")
        attempt = self.publisher.db.conn.execute(
            "SELECT status,remote_post_id FROM publication_attempts WHERE coin_symbol='ABC'"
        ).fetchone()
        self.assertEqual(tuple(attempt), ("PUBLICATION_UNKNOWN", "receipt-write-failure"))
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM posts"
        ).fetchone()[0], 0)
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM publication_acceptance_receipts"
        ).fetchone()[0], 0)

    def test_post_write_failure_leaves_receipt_for_safe_recovery_without_resubmission(self):
        from layer1.publication_acceptance import recover_sqlite_publication_from_receipt
        content = "A local post write failure is recoverable from receipt only"
        coin, authorization, hashes = self._authorization({"symbol": "ABC"}, content)
        response = FakeResponse({"code": "000000", "data": {"id": "receipt-crash-post"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response), \
             patch.object(self.publisher.db, "save_post", side_effect=sqlite3.OperationalError("simulated crash boundary")):
            result = self.publisher.publish(coin, content, authorization=authorization, image_hashes=hashes)
        self.assertEqual(result.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM publication_acceptance_receipts WHERE remote_post_id='receipt-crash-post'"
        ).fetchone()[0], 1)
        before_attempts = self.publisher.db.conn.execute("SELECT COUNT(*) FROM publication_attempts").fetchone()[0]
        recovered = recover_sqlite_publication_from_receipt(
            self.publisher.db.conn,
            attempt_id=self.publisher.db.conn.execute(
                "SELECT id FROM publication_attempts WHERE remote_post_id='receipt-crash-post'"
            ).fetchone()[0],
        )
        self.assertEqual(recovered["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(self.publisher.db.conn.execute("SELECT COUNT(*) FROM publication_attempts").fetchone()[0], before_attempts)
        self.assertEqual(self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)

    def test_outbound_text_is_exactly_the_authorized_content_without_rewriting(self):
        from tests.evidence_fixtures import verifier_issued_content_result
        claim_id = "a" * 64
        content = (
            f"[[CLAIM:{claim_id}]]$ABC market context is verified. "
            "#ABC #Write2Earn #Binance #Crypto #Markets #Extra"
        )
        coin, authorization, hashes = self._authorization({"symbol": "ABC"}, content)
        response = FakeResponse({"code": "000000", "data": {"id": "mock-post-id"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response) as opener:
            result = self.publisher.publish(
                coin, content, authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
        request = opener.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["bodyTextOnly"], content)

    def test_oversized_binance_response_remains_unknown_and_non_retryable(self):
        class OversizedResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, size=-1):
                return b"x" * size

        with patch("main._open_binance_publish_no_redirect", return_value=OversizedResponse()) as opener:
            result = self._publish({"symbol": "BND"}, "bounded response body test")
        self.assertEqual(result.status, "PUBLICATION_UNKNOWN")
        opener.assert_called_once()
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE coin_symbol=?", ("BND",),
        ).fetchone()
        self.assertEqual(row["status"], "PUBLICATION_UNKNOWN")
        retry = self._publish({"symbol": "BND"}, "different regenerated content")
        self.assertNotEqual(retry.status, "PUBLISHED_CONFIRMED")
        opener.assert_called_once()

    def test_visual_validation_downgrade_after_authorization_blocks_before_network_post(self):
        image_hash = "c" * 64
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "visual version-bound content",
            image_hashes=[image_hash],
        )
        from layer1.content_generation import DraftStore
        DraftStore(self.publisher.db.conn).save_visual_validation(
            draft_hash=authorization.content_hash, image_hash=image_hash,
            status="PASS", reasons=(), validation_version="visual-quality-v1",
        )
        self.publisher.db.conn.execute(
            "UPDATE visual_validation_results SET created_at='9999-01-01T00:00:00+00:00' "
            "WHERE draft_hash=? AND image_hash=? AND validation_version='visual-quality-v1'",
            (authorization.content_hash, image_hash),
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "visual version-bound content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("current visual validation version", result.error)
        urlopen.assert_not_called()

    def test_final_publisher_gate_rejects_later_reject_at_equal_timestamp(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "equal timestamp rejection content",
        )
        tied_time = self.publisher.db.conn.execute(
            "SELECT created_at FROM content_draft_validation_results WHERE draft_hash=?",
            (authorization.content_hash,),
        ).fetchone()[0]
        self.publisher.db.conn.execute(
            "DELETE FROM content_draft_validation_results WHERE draft_hash=?",
            (authorization.content_hash,),
        )
        self.publisher.db.conn.execute(
            "INSERT OR IGNORE INTO validation_sequence_ledger(sequence) VALUES (2)"
        )
        self.publisher.db.conn.executemany(
            "INSERT INTO content_draft_validation_results "
            "(validation_id,draft_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                ("f" * 64, authorization.content_hash, "PASS", "[]", "text-v1", tied_time, 1),
                ("a" * 64, authorization.content_hash, "REJECT", '["later rejection"]', "text-v2", tied_time, 2),
            ],
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "equal timestamp rejection content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("persisted text validation is not PASS", result.error)
        urlopen.assert_not_called()

    def test_final_publisher_gate_rejects_later_needs_revision_at_equal_timestamp(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "equal timestamp revision content",
        )
        tied_time = self.publisher.db.conn.execute(
            "SELECT created_at FROM content_draft_validation_results WHERE draft_hash=?",
            (authorization.content_hash,),
        ).fetchone()[0]
        self.publisher.db.conn.execute(
            "DELETE FROM content_draft_validation_results WHERE draft_hash=?",
            (authorization.content_hash,),
        )
        self.publisher.db.conn.execute(
            "INSERT OR IGNORE INTO validation_sequence_ledger(sequence) VALUES (2)"
        )
        self.publisher.db.conn.executemany(
            "INSERT INTO content_draft_validation_results "
            "(validation_id,draft_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                ("f" * 64, authorization.content_hash, "PASS", "[]", "text-v1", tied_time, 1),
                ("a" * 64, authorization.content_hash, "NEEDS_REVISION", '["later revision"]', "text-v2", tied_time, 2),
            ],
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "equal timestamp revision content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("persisted text validation is not PASS", result.error)
        urlopen.assert_not_called()

    def test_final_publisher_gate_rejects_later_visual_reject_at_equal_timestamp(self):
        image_hash = "c" * 64
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "equal timestamp visual rejection content",
            image_hashes=[image_hash],
        )
        tied_time = self.publisher.db.conn.execute(
            "SELECT created_at FROM visual_validation_results WHERE draft_hash=? AND image_hash=?",
            (authorization.content_hash, image_hash),
        ).fetchone()[0]
        self.publisher.db.conn.execute(
            "DELETE FROM visual_validation_results WHERE draft_hash=? AND image_hash=?",
            (authorization.content_hash, image_hash),
        )
        self.publisher.db.conn.executemany(
            "INSERT INTO visual_validation_results "
            "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [
                ("f" * 64, authorization.content_hash, image_hash, "PASS", "[]", "visual-quality-v3", tied_time, 1),
                ("a" * 64, authorization.content_hash, image_hash, "REJECT", '["later visual rejection"]', "visual-quality-v3", tied_time, 2),
            ],
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "equal timestamp visual rejection content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("persisted visual validation is not PASS", result.error)
        urlopen.assert_not_called()

    def test_final_publisher_gate_rejects_later_visual_needs_revision_at_equal_timestamp(self):
        image_hash = "c" * 64
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "equal timestamp visual revision content",
            image_hashes=[image_hash],
        )
        tied_time = self.publisher.db.conn.execute(
            "SELECT created_at FROM visual_validation_results WHERE draft_hash=? AND image_hash=?",
            (authorization.content_hash, image_hash),
        ).fetchone()[0]
        self.publisher.db.conn.execute(
            "DELETE FROM visual_validation_results WHERE draft_hash=? AND image_hash=?",
            (authorization.content_hash, image_hash),
        )
        self.publisher.db.conn.executemany(
            "INSERT INTO visual_validation_results "
            "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [
                ("f" * 64, authorization.content_hash, image_hash, "PASS", "[]", "visual-quality-v3", tied_time, 1),
                ("a" * 64, authorization.content_hash, image_hash, "NEEDS_REVISION", '["later visual revision"]', "visual-quality-v3", tied_time, 2),
            ],
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "equal timestamp visual revision content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("persisted visual validation is not PASS", result.error)
        urlopen.assert_not_called()

    def test_lifecycle_change_after_authorization_blocks_before_network_post(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "event-backed content", event_state="CONFIRMED",
        )
        original_begin = self.publisher._begin_attempt

        def reserve_then_withdraw(*args, **kwargs):
            result = original_begin(*args, **kwargs)
            self.publisher.db.conn.execute(
                "UPDATE layer1_event_lifecycle SET state='WITHDRAWN' WHERE event_id='event:test'"
            )
            self.publisher.db.conn.commit()
            return result

        with patch.object(self.publisher, "_begin_attempt", side_effect=reserve_then_withdraw):
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                result = self.publisher.publish(
                    coin, "event-backed content", authorization=authorization,
                    image_hashes=hashes,
                )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("EVENT_LIFECYCLE_CHANGED", result.error)
        urlopen.assert_not_called()
        attempt = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE coin_symbol='BTC'"
        ).fetchone()
        self.assertEqual(attempt["status"], "FAILED_CONFIRMED")

    def test_postgres_opt_in_publisher_uses_durable_store_and_never_sqlite_attempt_ledger(self):
        from dataclasses import asdict

        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "postgres opt-in publisher content",
        )

        class FakePostgresStore:
            def __init__(self):
                self.calls = []
                self.payload = asdict(authorization)
                self.in_submission_guard = False

            def begin_authorized_attempt(self, **kwargs):
                self.calls.append(("begin", kwargs))
                return None

            @contextmanager
            def authorized_submission_guard(self, **kwargs):
                self.calls.append(("preflight", kwargs))
                self.in_submission_guard = True
                try:
                    yield
                finally:
                    self.in_submission_guard = False

            def record_provider_acceptance_receipt(self, key, **kwargs):
                self.calls.append(("receipt", key, kwargs))
                return {"receipt_id": "f" * 64, "attempt_id": 1,
                        "observed_at": "2026-11-28T12:00:00+00:00"}

            def finish_authorized_attempt(self, key, status, **kwargs):
                self.calls.append(("finish", key, status, kwargs))

        store = FakePostgresStore()
        publisher = main.PostPublisher(self.config, postgres_store=store)
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "pg-remote-1", "shareLink": "https://www.binance.com/square/post/pg-remote-1"},
        })
        try:
            def guarded_open(*args, **kwargs):
                self.assertTrue(store.in_submission_guard)
                return response
            with patch("main._open_binance_publish_no_redirect", side_effect=guarded_open) as urlopen:
                result = publisher.publish(
                    coin, "postgres opt-in publisher content",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
            self.assertEqual(result.post_id, "pg-remote-1")
            self.assertEqual(urlopen.call_count, 1)
            request = urlopen.call_args.args[0]
            outbound_payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(outbound_payload, {
                "contentType": 1,
                "bodyTextOnly": "postgres opt-in publisher content",
            })
            self.assertEqual(request.get_header("X-square-openapi-key"), "test-key-not-real")
            self.assertEqual(request.get_header("Clienttype"), "binanceSkill")
            self.assertFalse(store.in_submission_guard)
            self.assertEqual([call[0] for call in store.calls],
                             ["begin", "preflight", "receipt", "finish", "finish"])
            self.assertEqual(store.calls[-2][2], "PUBLICATION_UNKNOWN")
            self.assertEqual(store.calls[-1][2], "PUBLISHED_CONFIRMED")
            self.assertEqual(publisher.db.conn.execute(
                "SELECT COUNT(*) FROM publication_attempts"
            ).fetchone()[0], 0)
        finally:
            publisher.db.close()


    def test_postgres_confirmed_publication_is_not_downgraded_by_local_history_write_failure(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "postgres local history failure content",
        )

        class FakePostgresStore:
            def __init__(self):
                self.calls = []

            def begin_authorized_attempt(self, **kwargs):
                return None

            @contextmanager
            def authorized_submission_guard(self, **kwargs):
                self.calls.append(("preflight", kwargs))
                self.in_submission_guard = True
                try:
                    yield
                finally:
                    self.in_submission_guard = False

            def record_provider_acceptance_receipt(self, key, **kwargs):
                self.calls.append(("receipt", key, kwargs))
                return {"receipt_id": "f" * 64, "attempt_id": 1,
                        "observed_at": "2026-11-28T12:00:00+00:00"}

            def finish_authorized_attempt(self, key, status, **kwargs):
                self.calls.append(("finish", key, status, kwargs))

        store = FakePostgresStore()
        publisher = main.PostPublisher(self.config, postgres_store=store)
        publisher._save_locally = lambda *args, **kwargs: (_ for _ in ()).throw(
            OSError("local history disk unavailable")
        )
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "pg-remote-history-1", "shareLink": "https://www.binance.com/square/post/pg-remote-history-1"},
        })
        try:
            with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
                result = publisher.publish(
                    coin, "postgres local history failure content",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
            self.assertEqual(result.post_id, "pg-remote-history-1")
            self.assertEqual(
                [call[2] for call in store.calls if call[0] == "finish"],
                ["PUBLICATION_UNKNOWN", "PUBLISHED_CONFIRMED"],
            )
            urlopen.assert_called_once()
        finally:
            publisher.db.close()

    def test_postgres_opt_in_publisher_blocks_existing_unknown_attempt_without_post(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "postgres pending attempt content",
        )

        class PendingStore:
            def begin_authorized_attempt(self, **kwargs):
                return {"status": "PUBLICATION_UNKNOWN", "remote_post_id": "", "share_link": ""}

        publisher = main.PostPublisher(self.config, postgres_store=PendingStore())
        try:
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                result = publisher.publish(
                    coin, "postgres pending attempt content",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLICATION_UNKNOWN")
            urlopen.assert_not_called()
        finally:
            publisher.db.close()



    def test_postgres_duplicate_ledger_query_error_propagates_fail_closed(self):
        from contextlib import nullcontext
        from layer1.publication_postgres import PostgresPublicationStore

        class FakeConnection:
            def transaction(self):
                return nullcontext()

        store = object.__new__(PostgresPublicationStore)
        store.conn = FakeConnection()

        def query_failure(**kwargs):
            raise RuntimeError("duplicate ledger query failed")

        store._duplicate_policy_reasons_in_transaction = query_failure
        with self.assertRaisesRegex(RuntimeError, "duplicate ledger query failed"):
            store.validate_persisted_duplicate_policy(
                symbol="BTC", asset_id="coingecko:bitcoin", event_id="none",
                event_state="NO_EVENT", content_hash="a" * 64,
                quota_reservation_id="quota:test",
            )

    def test_postgres_pre_submit_ledger_failure_is_known_not_submitted_and_releases_quota(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "postgres pre-submit ledger failure content",
        )

        class RejectingPreflightStore:
            def __init__(self):
                self.calls = []

            def begin_authorized_attempt(self, **kwargs):
                self.calls.append(("begin", kwargs))
                return None

            @contextmanager
            def authorized_submission_guard(self, **kwargs):
                self.calls.append(("preflight", kwargs))
                raise RuntimeError("DUPLICATE_LEDGER_UNAVAILABLE")
                yield

            def finish_authorized_attempt(self, key, status, **kwargs):
                self.calls.append(("finish", key, status, kwargs))

        store = RejectingPreflightStore()
        publisher = main.PostPublisher(self.config, postgres_store=store)
        try:
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                result = publisher.publish(
                    coin, "postgres pre-submit ledger failure content",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "FAILED_CONFIRMED")
            self.assertIn("pre-submit authorization failed", result.error.lower())
            urlopen.assert_not_called()
            self.assertEqual([call[0] for call in store.calls], ["begin", "preflight", "finish"])
            self.assertEqual(store.calls[-1][2], "FAILED_CONFIRMED")
        finally:
            publisher.db.close()

    def test_square_publish_transport_refuses_redirects(self):
        from urllib.request import Request
        handler = main._NoRedirectHTTPHandler()
        request = Request(main.PostPublisher.API_URL, data=b"{}", method="POST")
        self.assertIsNone(handler.redirect_request(
            request, None, 307, "Temporary Redirect", {},
            "https://evil.example/collect",
        ))

    def test_dry_run_never_posts(self):
        dry = main.PostPublisher(replace(self.config, dry_run=True))
        try:
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                result = dry.publish({"symbol": "BTC"}, "educational content")
            self.assertEqual(result.status, "DRY_RUN")
            self.assertFalse(result.confirmed)
            urlopen.assert_not_called()
        finally:
            dry.db.close()

    def test_confirmed_post_is_submitted_once_and_duplicate_is_blocked(self):
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "remote-123", "shareLink": "https://www.binance.com/square/post/remote-123"},
        })
        with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
            first = self._publish({"symbol": "BTC"}, "same educational content")
            second = self._publish({"symbol": "BTC"}, "same educational content")

        self.assertEqual(first.status, "PUBLISHED_CONFIRMED")
        self.assertEqual(first.post_id, "remote-123")
        self.assertTrue(first.confirmed)
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertIn("RECENT_POST_COOLDOWN", second.error)
        self.assertFalse(second.confirmed)
        self.assertEqual(urlopen.call_count, 1)

    def test_live_publisher_rechecks_exact_persisted_draft_claim_provenance(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "immutable provenance test",
        )
        self.publisher.db.conn.execute(
            "UPDATE content_draft_versions SET approved_claim_ids_json=? WHERE draft_id=?",
            (json.dumps(["claim:tampered"]), authorization.draft_id),
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "immutable provenance test",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("provenance", result.error)
        urlopen.assert_not_called()

    def test_live_publisher_blocks_missing_or_mismatched_authorization(self):
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            missing = self.publisher.publish(
                {"symbol": "BTC", "asset_id": "coingecko:btc"},
                "no authorization",
            )
            coin, authorization, hashes = self._authorization(
                {"symbol": "BTC"}, "authorized draft",
            )
            changed = self.publisher.publish(
                coin, "changed after authorization",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(missing.status, "FAILED_CONFIRMED")
        self.assertEqual(changed.status, "FAILED_CONFIRMED")
        urlopen.assert_not_called()

    def test_ambiguous_timeout_blocks_changed_content_for_same_symbol(self):
        with patch("main._open_binance_publish_no_redirect", side_effect=URLError("socket timeout")) as urlopen:
            first = self._publish({"symbol": "ETH"}, "first generated text")
            second = self._publish({"symbol": "ETH"}, "different regenerated text")

        self.assertEqual(first.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertIn("UNRESOLVED_PUBLICATION_ATTEMPT", second.error)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM publication_acceptance_receipts"
        ).fetchone()[0], 0)

    def test_definitive_client_rejection_is_not_retried(self):
        response = FakeResponse({"code": "400001", "message": "Rejected"})
        from urllib.error import HTTPError
        error = HTTPError("https://example.invalid", 400, "Bad Request", {}, io.BytesIO(b""))
        with patch("main._open_binance_publish_no_redirect", side_effect=error) as urlopen:
            first = self._publish({"symbol": "SOL"}, "rejected content")
            second = self._publish({"symbol": "SOL"}, "rejected content")

        self.assertEqual(first.status, "FAILED_CONFIRMED")
        self.assertEqual(second.status, "DUPLICATE_BLOCKED")
        self.assertEqual(urlopen.call_count, 1)


    def test_sqlite_confirmed_publication_is_not_downgraded_by_local_history_write_failure(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "LTC"}, "sqlite local history failure content",
        )
        self.publisher._save_locally = lambda *args, **kwargs: (_ for _ in ()).throw(
            OSError("local history disk unavailable")
        )
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "sqlite-remote-history-1", "shareLink": "https://www.binance.com/square/post/sqlite-remote-history-1"},
        })
        with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
            result = self.publisher.publish(
                coin, "sqlite local history failure content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
        self.assertEqual(result.post_id, "sqlite-remote-history-1")
        row = self.publisher.db.conn.execute(
            "SELECT status, remote_post_id FROM publication_attempts WHERE coin_symbol='LTC'"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(row["remote_post_id"], "sqlite-remote-history-1")
        urlopen.assert_called_once()


    def test_sqlite_attempt_and_quota_are_finalized_atomically_after_remote_confirmation(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine

        coin, authorization, hashes = self._authorization(
            {"symbol": "DOGE"}, "sqlite quota finalization failure content",
        )
        original = PublicationAuthorizationEngine.mark_quota_status
        final_status_calls = []

        def fail_only_final_status(engine, reservation_id, status):
            if status == "PUBLISHED_CONFIRMED":
                final_status_calls.append(status)
                raise sqlite3.OperationalError("quota ledger temporarily unavailable")
            return original(engine, reservation_id, status)

        response = FakeResponse({
            "code": "000000",
            "data": {"id": "sqlite-remote-quota-1", "shareLink": "https://www.binance.com/square/post/sqlite-remote-quota-1"},
        })
        with patch.object(
            PublicationAuthorizationEngine, "mark_quota_status",
            new=fail_only_final_status,
        ):
            with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
                result = self.publisher.publish(
                    coin, "sqlite quota finalization failure content",
                    authorization=authorization, image_hashes=hashes,
                )
        self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
        self.assertEqual(result.post_id, "sqlite-remote-quota-1")
        attempt = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE coin_symbol='DOGE'"
        ).fetchone()
        reservation = self.publisher.db.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(reservation["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(final_status_calls, [])
        urlopen.assert_called_once()

    def test_remote_acceptance_followed_by_local_persistence_failure_is_not_retried(self):
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "remote-after-db-error", "shareLink": "https://www.binance.com/square/post/remote-after-db-error"},
        })
        with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
            with patch.object(self.publisher.db, "save_post", side_effect=sqlite3.OperationalError("disk full")):
                first = self._publish({"symbol": "XRP"}, "first content")
            second = self._publish({"symbol": "XRP"}, "regenerated content")

        self.assertEqual(first.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertIn("UNRESOLVED_PUBLICATION_ATTEMPT", second.error)
        self.assertEqual(urlopen.call_count, 1)
        row = self.publisher.db.conn.execute(
            "SELECT status, remote_post_id, share_link FROM publication_attempts WHERE coin_symbol = 'XRP'"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLICATION_UNKNOWN")
        self.assertEqual(row["remote_post_id"], "remote-after-db-error")
        self.assertEqual(row["share_link"], "https://www.binance.com/square/post/remote-after-db-error")

    def test_sqlite_valid_remote_id_without_share_link_can_be_confirmed_without_inventing_link(self):
        response = FakeResponse({"code": "000000", "data": {"id": "remote-no-link-1"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response) as opener:
            result = self._publish({"symbol": "ALGO"}, "valid remote identity without link")
        self.assertEqual(result.status, "PUBLISHED_CONFIRMED")
        self.assertEqual(result.post_id, "remote-no-link-1")
        self.assertEqual(result.share_link, "")
        row = self.publisher.db.conn.execute(
            "SELECT status,remote_post_id,share_link FROM publication_attempts WHERE coin_symbol='ALGO'"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(row["remote_post_id"], "remote-no-link-1")
        self.assertIsNone(row["share_link"])
        opener.assert_called_once()

    def test_sqlite_success_shaped_response_with_invalid_remote_id_is_unknown_and_not_persisted(self):
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "remote id with spaces", "shareLink": "https://www.binance.com/square/post/remote-id"},
        })
        with patch("main._open_binance_publish_no_redirect", return_value=response) as opener:
            first = self._publish({"symbol": "DOT"}, "malformed remote identity")
            second = self._publish({"symbol": "DOT"}, "malformed remote identity")
        self.assertEqual(first.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertEqual(opener.call_count, 1)
        row = self.publisher.db.conn.execute(
            "SELECT status,remote_post_id,share_link FROM publication_attempts WHERE coin_symbol='DOT'"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLICATION_UNKNOWN")
        self.assertIsNone(row["remote_post_id"])
        self.assertIsNone(row["share_link"])
        posts = self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts WHERE coin_symbol='DOT'").fetchone()[0]
        self.assertEqual(posts, 0)
        self.assertEqual(self.publisher.db.conn.execute(
            "SELECT COUNT(*) FROM publication_acceptance_receipts"
        ).fetchone()[0], 0)

    def test_sqlite_success_shaped_response_with_untrusted_share_link_keeps_only_valid_id_unknown(self):
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "remote-safe-1", "shareLink": "https://evil.example/phishing"},
        })
        with patch("main._open_binance_publish_no_redirect", return_value=response) as opener:
            first = self._publish({"symbol": "NEAR"}, "untrusted share link")
            second = self._publish({"symbol": "NEAR"}, "untrusted share link")
        self.assertEqual(first.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(first.post_id, "remote-safe-1")
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertEqual(opener.call_count, 1)
        row = self.publisher.db.conn.execute(
            "SELECT status,remote_post_id,share_link FROM publication_attempts WHERE coin_symbol='NEAR'"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLICATION_UNKNOWN")
        self.assertEqual(row["remote_post_id"], "remote-safe-1")
        self.assertIsNone(row["share_link"])
        posts = self.publisher.db.conn.execute("SELECT COUNT(*) FROM posts WHERE coin_symbol='NEAR'").fetchone()[0]
        self.assertEqual(posts, 0)

    def test_success_response_without_remote_id_is_unknown_and_not_retried(self):
        response = FakeResponse({"code": "000000", "data": {"shareLink": "https://example.invalid/no-id"}})
        with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
            first = self._publish({"symbol": "ADA"}, "content without remote identity")
            second = self._publish({"symbol": "ADA"}, "regenerated content")

        self.assertEqual(first.status, "PUBLICATION_UNKNOWN")
        self.assertEqual(second.status, "FAILED_CONFIRMED")
        self.assertIn("UNRESOLVED_PUBLICATION_ATTEMPT", second.error)
        self.assertEqual(urlopen.call_count, 1)

    def test_metrics_require_exact_remote_post_identity(self):
        analyzer = main.PerformanceAnalyzer(self.publisher.db)
        analyzer.record_publish(
            {"symbol": "DOGE"}, "educational post #DOGE",
            square_link="https://www.binance.com/square/post/remote-doge",
            remote_post_id="remote-doge",
        )
        self.assertFalse(analyzer.update_metrics("DOGE", views=100, remote_post_id="wrong-id"))
        self.assertTrue(analyzer.update_metrics("DOGE", views=100, remote_post_id="remote-doge"))
        row = self.publisher.db.conn.execute(
            "SELECT views, remote_post_id FROM post_analytics WHERE coin_symbol = 'DOGE'"
        ).fetchone()
        self.assertEqual(row["views"], 100)
        self.assertEqual(row["remote_post_id"], "remote-doge")

    def test_schema_has_additive_ledger_and_remote_identity(self):
        columns = {
            row["name"] for row in self.publisher.db.conn.execute(
                "PRAGMA table_info(post_analytics)"
            ).fetchall()
        }
        self.assertIn("remote_post_id", columns)
        table = self.publisher.db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='publication_attempts'"
        ).fetchone()
        self.assertIsNotNone(table)

    def test_existing_analytics_rows_survive_additive_migration(self):
        legacy_path = str(Path(self.tmp.name) / "legacy.db")
        legacy = sqlite3.connect(legacy_path)
        legacy.execute(
            "CREATE TABLE post_analytics (id INTEGER PRIMARY KEY, coin_symbol TEXT, created_at TEXT, views INTEGER)"
        )
        legacy.execute(
            "INSERT INTO post_analytics (id, coin_symbol, created_at, views) VALUES (1, 'BTC', '2026-01-01T00:00:00+00:00', 7)"
        )
        legacy.execute("""
            CREATE TABLE publication_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                coin_symbol TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                remote_post_id TEXT UNIQUE,
                share_link TEXT,
                http_status INTEGER,
                error TEXT,
                reconciliation_note TEXT,
                reconciliation_evidence TEXT,
                reconciled_by TEXT,
                reconciled_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        legacy.execute(
            "INSERT INTO publication_attempts "
            "(idempotency_key,coin_symbol,content_hash,status,created_at,updated_at) "
            "VALUES ('legacy-attempt','BTC','legacy-hash','SUBMITTING','2026-01-01','2026-01-01')"
        )
        legacy.commit()
        legacy.close()

        migrated = main.Database(legacy_path)
        try:
            row = migrated.conn.execute(
                "SELECT id, coin_symbol, views FROM post_analytics WHERE id = 1"
            ).fetchone()
            columns = {
                item["name"] for item in migrated.conn.execute(
                    "PRAGMA table_info(post_analytics)"
                ).fetchall()
            }
            self.assertEqual((row["id"], row["coin_symbol"], row["views"]), (1, "BTC", 7))
            self.assertIn("remote_post_id", columns)
            attempt_columns = {
                item["name"] for item in migrated.conn.execute(
                    "PRAGMA table_info(publication_attempts)"
                ).fetchall()
            }
            self.assertIn("authorization_id", attempt_columns)
            legacy_attempt = migrated.conn.execute(
                "SELECT status,authorization_id FROM publication_attempts WHERE idempotency_key='legacy-attempt'"
            ).fetchone()
            self.assertEqual(legacy_attempt["status"], "SUBMITTING")
            self.assertIsNone(legacy_attempt["authorization_id"])
            ledger = migrated.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='publication_attempts'"
            ).fetchone()
            self.assertIsNotNone(ledger)
        finally:
            migrated.close()

    def test_second_database_connection_observes_unresolved_reservation(self):
        second = main.PostPublisher(self.config)
        try:
            key = self.publisher._idempotency_key("LINK", "reserved content", [])
            content_hash = main.hashlib.sha256(b"reserved content").hexdigest()
            self.assertIsNone(self.publisher._begin_attempt(key, "LINK", content_hash))
            with self.assertRaisesRegex(ValueError, "UNRESOLVED_PUBLICATION_ATTEMPT"):
                self._authorization({"symbol": "LINK"}, "different regenerated content")
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                urlopen.assert_not_called()
        finally:
            second.db.close()

    def test_sqlite_backup_restore_preserves_publication_ledger(self):
        key = self.publisher._idempotency_key("AVAX", "backup content", [])
        content_hash = main.hashlib.sha256(b"backup content").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "AVAX", content_hash))
        self.publisher._finish_attempt(
            key, "PUBLICATION_UNKNOWN", post_id="remote-backup-1",
            share_link="https://www.binance.com/square/post/remote-backup-1", http_status=504,
            error="ambiguous gateway timeout",
        )
        backup_path = str(Path(self.tmp.name) / "backup.db")
        restored_path = str(Path(self.tmp.name) / "restored.db")
        backup = sqlite3.connect(backup_path)
        try:
            self.publisher.db.conn.backup(backup)
        finally:
            backup.close()
        restored = sqlite3.connect(backup_path)
        try:
            target = sqlite3.connect(restored_path)
            try:
                restored.backup(target)
            finally:
                target.close()
        finally:
            restored.close()
        check = main.Database(restored_path)
        try:
            row = check.conn.execute(
                "SELECT status, remote_post_id, share_link, http_status FROM publication_attempts WHERE idempotency_key = ?",
                (key,),
            ).fetchone()
            self.assertEqual(row["status"], "PUBLICATION_UNKNOWN")
            self.assertEqual(row["remote_post_id"], "remote-backup-1")
            self.assertEqual(row["share_link"], "https://www.binance.com/square/post/remote-backup-1")
            self.assertEqual(row["http_status"], 504)
        finally:
            check.close()

    def test_operator_reconciliation_rejects_untrusted_or_mismatched_post_links(self):
        from scripts.reconcile_publications import _validate_reconciliation_identity
        self.assertEqual(
            _validate_reconciliation_identity(
                "remote-atom", "https://www.binance.com/square/post/remote-atom",
            ),
            "https://www.binance.com/square/post/remote-atom",
        )
        invalid_links = (
            "http://www.binance.com/square/post/remote-atom",
            "https://binance.com.evil.example/square/post/remote-atom",
            "https://user:pass@www.binance.com/square/post/remote-atom",
            "https://www.binance.com/square/post/different-id",
            "https://www.binance.com/profile/remote-atom",
        )
        for link in invalid_links:
            with self.subTest(link=link):
                with self.assertRaisesRegex(ValueError, "HTTPS Binance Square"):
                    _validate_reconciliation_identity("remote-atom", link)
        with self.assertRaisesRegex(ValueError, "remote post ID"):
            _validate_reconciliation_identity("remote atom", "")

    def test_operator_reconciliation_confirms_known_remote_id_without_network(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        from layer1.content_generation import DraftStore
        quota = PublicationAuthorizationEngine(self.publisher.db.conn)
        reservation = quota.reserve_daily_quota(symbol="ATOM", daily_limit=6)
        draft_hash = main.hashlib.sha256(b"pending content").hexdigest()
        research_id = "research:test:coingecko:atom"
        brief_id = self._save_test_editorial_brief(research_id, "no-event:" + research_id)
        DraftStore(self.publisher.db.conn).save_draft(
            "pending content", asset_id="coingecko:atom",
            research_package_id=research_id,
            editorial_brief_id=brief_id,
            approved_claim_ids=("a" * 64,),
        )
        self.publisher.db.conn.execute("""
            CREATE TABLE IF NOT EXISTS layer1_event_lifecycle (
                event_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, state TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'other'
            )
        """)
        self.publisher.db.conn.commit()
        DraftStore(self.publisher.db.conn).save_text_validation(
            draft_hash=draft_hash,
            status="PASS", reasons=(), validation_version="content-verification-v2-claim-attribution",
            verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result("pending content", asset_id="coingecko:atom", symbol="ATOM"),
        )
        auth = quota.authorize(
            symbol="ATOM", asset_id="coingecko:atom", content="pending content",
            image_hashes=[], eligibility_snapshot_at=main.utc_now(),
            eligibility_max_age_seconds=300, event_state="NO_EVENT",
            evidence_status="VERIFIED", text_validation_status="PASS",
            visual_validation_status="NOT_REQUIRED", quota_reservation_id=reservation,
            repetition_hard_hours=12,
        )
        key = self.publisher._idempotency_key("ATOM", "pending content", [])
        digest = main.hashlib.sha256(b"pending content").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "ATOM", digest))
        attempt_id = self.publisher.db.conn.execute(
            "SELECT id FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()["id"]
        quota.bind_attempt(reservation, attempt_id)
        quota.mark_quota_status(reservation, "SUBMITTING")
        quota.mark_quota_status(reservation, "PUBLICATION_UNKNOWN")
        import scripts.reconcile_publications as reconcile
        args = type("Args", (), {
            "action": "confirm-published", "attempt_id": 1,
            "operator": "test-operator", "note": "Verified in Creator Center",
            "evidence": "manual-check:creator-center/post/remote-atom",
            "remote_post_id": "remote-atom",
            "share_link": "https://www.binance.com/square/post/remote-atom",
        })()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            reconcile.reconcile(self.publisher.db.conn, args)
        urlopen.assert_not_called()
        row = self.publisher.db.conn.execute(
            "SELECT status, remote_post_id, reconciled_by, reconciliation_note "
            "FROM publication_attempts WHERE id = 1"
        ).fetchone()
        self.assertEqual(row["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(row["remote_post_id"], "remote-atom")
        self.assertEqual(row["reconciled_by"], "test-operator")
        self.assertEqual(row["reconciliation_note"], "Verified in Creator Center")
        self.assertEqual(quota.quota_status(reservation), "PUBLISHED_CONFIRMED")

    def test_failed_reconciliation_requires_explicit_no_post_acknowledgement(self):
        key = self.publisher._idempotency_key("ETC", "ambiguous content", [])
        digest = main.hashlib.sha256(b"ambiguous content").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "ETC", digest))
        import scripts.reconcile_publications as reconcile
        base = {
            "action": "confirm-failed", "attempt_id": 1,
            "operator": "test-operator", "note": "No post found after manual review",
            "evidence": "manual-check:creator-center/search-2026-11-09",
            "share_link": "", "confirm_no_post_created": False,
        }
        with self.assertRaises(SystemExit):
            reconcile.reconcile(self.publisher.db.conn, type("Args", (), base)())
        base["confirm_no_post_created"] = True
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            reconcile.reconcile(self.publisher.db.conn, type("Args", (), base)())
        urlopen.assert_not_called()
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE id = 1"
        ).fetchone()
        self.assertEqual(row["status"], "FAILED_CONFIRMED")

    def test_cannot_reconcile_failed_when_remote_post_id_is_known(self):
        key = self.publisher._idempotency_key("NEAR", "accepted content", [])
        digest = main.hashlib.sha256(b"accepted content").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "NEAR", digest))
        self.publisher._finish_attempt(
            key, "PUBLICATION_UNKNOWN", post_id="known-remote-near"
        )
        import scripts.reconcile_publications as reconcile
        args = type("Args", (), {
            "action": "confirm-failed", "attempt_id": 1,
            "operator": "test-operator", "note": "attempted contradiction",
            "evidence": "manual-check", "share_link": "",
            "confirm_no_post_created": True,
        })()
        with self.assertRaisesRegex(ValueError, "remote post ID is already recorded"):
            reconcile.reconcile(self.publisher.db.conn, args)

    def test_terminal_publication_state_cannot_be_reconciled_again(self):
        key = self.publisher._idempotency_key("XLM", "already done", [])
        digest = main.hashlib.sha256(b"already done").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "XLM", digest))
        self.publisher._finish_attempt(key, "FAILED_CONFIRMED", error="definitive rejection")
        import scripts.reconcile_publications as reconcile
        args = type("Args", (), {
            "action": "confirm-published", "attempt_id": 1,
            "operator": "test-operator", "note": "incorrect attempt",
            "evidence": "manual-check", "remote_post_id": "remote-conflict",
            "share_link": "",
        })()
        with self.assertRaisesRegex(ValueError, "terminal"):
            reconcile.reconcile(self.publisher.db.conn, args)

    def test_legacy_node_script_cannot_issue_direct_publication(self):
        script = (Path(__file__).resolve().parents[1] / "scripts" / "post-text.mjs").read_text(encoding="utf-8")
        self.assertIn("Direct publishing is disabled", script)
        self.assertNotIn("content/add", script)
        self.assertNotIn("fetch(", script)

    def test_jsonl_keeps_remote_post_identity(self):
        original = main._POST_HISTORY_FILE
        try:
            main._POST_HISTORY_FILE = str(Path(self.tmp.name) / "published_posts.jsonl")
            ok = main._append_post_record(
                "BTC", "market_move", "https://example.invalid/p/1",
                remote_post_id="remote-123",
            )
            self.assertTrue(ok)
            record = json.loads(Path(main._POST_HISTORY_FILE).read_text().strip())
            self.assertEqual(record["remote_post_id"], "remote-123")
        finally:
            main._POST_HISTORY_FILE = original


    def test_live_config_requires_explicit_publisher_enablement(self):
        config = replace(
            self.config, publisher_enabled=False,
            deepseek_api_key="test-deepseek-key-not-real",
            persistence_backend="postgresql", postgres_dsn="postgresql://test.invalid/test",
        )
        with self.assertRaisesRegex(ValueError, "PUBLISHER_ENABLED"):
            config.validate()

    def test_publisher_kill_switch_defaults_off(self):
        with patch.dict(os.environ, {}, clear=True):
            config = main.Config.from_env()
        self.assertFalse(config.publisher_enabled)

    def test_disabled_publisher_blocks_before_authorization_or_network(self):
        config = replace(self.config, publisher_enabled=False)
        publisher = main.PostPublisher(config)
        try:
            with patch("main._open_binance_publish_no_redirect") as urlopen:
                result = publisher.publish({"symbol": "BTC"}, "must not leave the process")
            self.assertEqual(result.status, "PUBLISHER_DISABLED")
            urlopen.assert_not_called()
        finally:
            publisher.db.close()



    def test_sqlite_pre_submit_duplicate_ledger_failure_is_known_not_submitted(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine

        coin, authorization, hashes = self._authorization(
            {"symbol": "AVAX"}, "sqlite pre-submit ledger failure content",
        )
        response = FakeResponse({
            "code": "000000",
            "data": {"id": "should-never-be-submitted", "shareLink": "https://example.invalid/should-never-be-submitted"},
        })
        with patch.object(
            PublicationAuthorizationEngine, "validate_persisted_duplicate_policy",
            side_effect=[(), sqlite3.OperationalError("duplicate ledger unavailable")],
        ):
            with patch("main._open_binance_publish_no_redirect", return_value=response) as urlopen:
                result = self.publisher.publish(
                    coin, "sqlite pre-submit ledger failure content",
                    authorization=authorization, image_hashes=hashes,
                )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("no Binance request was sent", result.error)
        urlopen.assert_not_called()
        attempt = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE coin_symbol='AVAX'"
        ).fetchone()
        reservation = self.publisher.db.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "FAILED_CONFIRMED")
        self.assertEqual(reservation["status"], "FAILED_CONFIRMED")

    def test_recent_persisted_post_after_authorization_blocks_before_network_post(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "late duplicate policy content",
        )
        self.publisher.db.conn.execute(
            "INSERT INTO posts(created_at, coin_symbol, content) VALUES (?, ?, ?)",
            ((main.datetime.now(main.timezone.utc) - __import__("datetime").timedelta(hours=1)).isoformat(),
             "BTC", "another post inserted after authorization"),
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as urlopen:
            result = self.publisher.publish(
                coin, "late duplicate policy content",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("RECENT_POST_COOLDOWN", result.error)
        urlopen.assert_not_called()


    def _attempt_with_bound_quota(self, symbol, content):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        coin, authorization, hashes = self._authorization({"symbol": symbol}, content)
        key = self.publisher._idempotency_key(symbol, content, [])
        digest = main.hashlib.sha256(content.encode("utf-8")).hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, symbol, digest))
        attempt_id = self.publisher.db.conn.execute(
            "SELECT id FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()["id"]
        engine = PublicationAuthorizationEngine(self.publisher.db.conn)
        engine.bind_attempt(authorization.quota_reservation_id, attempt_id)
        engine.mark_quota_status(authorization.quota_reservation_id, "SUBMITTING")
        return key, authorization

    def test_authorization_engine_backfills_legacy_bound_attempt_identity(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        key, authorization = self._attempt_with_bound_quota(
            "BACKFILL", "backfill legacy attempt authorization identity",
        )
        self.publisher.db.conn.execute(
            "UPDATE publication_attempts SET authorization_id=NULL WHERE idempotency_key=?",
            (key,),
        )
        self.publisher.db.conn.commit()
        PublicationAuthorizationEngine(self.publisher.db.conn)
        row = self.publisher.db.conn.execute(
            "SELECT authorization_id FROM publication_attempts WHERE idempotency_key=?",
            (key,),
        ).fetchone()
        self.assertEqual(row["authorization_id"], authorization.authorization_id)
        self.publisher._finish_attempt(key, "PUBLISHED_CONFIRMED", post_id="synthetic-backfill")
        attempt = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        quota = self.publisher.db.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(quota["status"], "PUBLISHED_CONFIRMED")

    def test_finish_attempt_rolls_back_when_bound_quota_reservation_is_missing(self):
        key, authorization = self._attempt_with_bound_quota("MISS", "missing bound quota")
        self.publisher.db.conn.execute(
            "DELETE FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "exactly one bound quota reservation"):
            self.publisher._finish_attempt(key, "PUBLISHED_CONFIRMED", post_id="synthetic")
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        self.assertEqual(row["status"], "SUBMITTING")

    def test_finish_attempt_rolls_back_when_bound_quota_reservation_was_released(self):
        key, authorization = self._attempt_with_bound_quota("REL", "released bound quota")
        self.publisher.db.conn.execute(
            "UPDATE publication_quota_reservations SET status='RELEASED' WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "quota reservation state is inconsistent"):
            self.publisher._finish_attempt(key, "PUBLISHED_CONFIRMED", post_id="synthetic")
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        self.assertEqual(row["status"], "SUBMITTING")

    def test_finish_attempt_rejects_quota_authorization_identity_mismatch(self):
        key, authorization = self._attempt_with_bound_quota("IDENT", "wrong quota identity")
        self.publisher.db.conn.execute(
            "UPDATE publication_quota_reservations SET authorization_id='forged-authorization' "
            "WHERE reservation_id=?", (authorization.quota_reservation_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "authorization identity does not match"):
            self.publisher._finish_attempt(key, "PUBLISHED_CONFIRMED", post_id="synthetic")
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        self.assertEqual(row["status"], "SUBMITTING")

    def test_finish_attempt_rejects_illegal_bound_quota_source_state(self):
        key, authorization = self._attempt_with_bound_quota("STATE", "illegal quota state")
        self.publisher.db.conn.execute(
            "UPDATE publication_quota_reservations SET status='RESERVED' WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        )
        self.publisher.db.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "quota reservation state is inconsistent"):
            self.publisher._finish_attempt(key, "PUBLISHED_CONFIRMED", post_id="synthetic")
        row = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()
        self.assertEqual(row["status"], "SUBMITTING")

    def test_sqlite_event_withdrawal_before_final_gate_blocks_network_post(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "WITHDRAW"}, "event withdrawal before final gate",
            event_state="CONFIRMED",
        )
        self.publisher.db.conn.execute(
            "UPDATE layer1_event_lifecycle SET state='WITHDRAWN' WHERE event_id=?",
            (authorization.event_id,),
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as transport:
            result = self.publisher.publish(
                coin, "event withdrawal before final gate",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("EVENT_LIFECYCLE_CHANGED", result.error)
        transport.assert_not_called()

    def test_sqlite_no_event_insertion_before_final_gate_blocks_network_post(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "NOEVENT"}, "no-event insertion before final gate",
        )
        self.publisher.db.conn.execute(
            "INSERT INTO layer1_event_lifecycle(event_id,asset_id,state,event_type) "
            "VALUES (?, ?, 'CONFIRMED', 'listing')",
            (authorization.event_id, authorization.asset_id),
        )
        self.publisher.db.conn.commit()
        with patch("main._open_binance_publish_no_redirect") as transport:
            result = self.publisher.publish(
                coin, "no-event insertion before final gate",
                authorization=authorization, image_hashes=hashes,
            )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("EVENT_LIFECYCLE_STATE_MISMATCH", result.error)
        transport.assert_not_called()

    def test_publish_does_not_escape_when_quota_binding_fails(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        coin, authorization, hashes = self._authorization(
            {"symbol": "BINDFAIL"}, "quota bind failure stays fenced",
        )
        with patch.object(
            PublicationAuthorizationEngine, "bind_attempt",
            side_effect=ValueError("synthetic binding mismatch"),
        ):
            with patch("main._open_binance_publish_no_redirect") as transport:
                result = self.publisher.publish(
                    coin, "quota bind failure stays fenced",
                    authorization=authorization, image_hashes=hashes,
                )
        self.assertEqual(result.status, "FAILED_CONFIRMED")
        self.assertIn("no request was sent", result.error)
        transport.assert_not_called()
        attempt = self.publisher.db.conn.execute(
            "SELECT status FROM publication_attempts WHERE coin_symbol='BINDFAIL'"
        ).fetchone()
        reservation = self.publisher.db.conn.execute(
            "SELECT status,attempt_id FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "SUBMITTING")
        self.assertEqual(reservation["status"], "RELEASED")
        self.assertIsNone(reservation["attempt_id"])

    def test_quota_attempt_binding_rejects_symbol_mismatch(self):
        from layer1.publication_authorization import PublicationAuthorizationEngine
        coin, authorization, hashes = self._authorization(
            {"symbol": "QUOTA"}, "quota symbol mismatch",
        )
        key = self.publisher._idempotency_key("OTHER", "different symbol", [])
        digest = main.hashlib.sha256(b"different symbol").hexdigest()
        self.assertIsNone(self.publisher._begin_attempt(key, "OTHER", digest))
        attempt_id = self.publisher.db.conn.execute(
            "SELECT id FROM publication_attempts WHERE idempotency_key=?", (key,),
        ).fetchone()["id"]
        engine = PublicationAuthorizationEngine(self.publisher.db.conn)
        with self.assertRaisesRegex(ValueError, "cannot be bound"):
            engine.bind_attempt(authorization.quota_reservation_id, attempt_id)
        reservation = self.publisher.db.conn.execute(
            "SELECT attempt_id,status FROM publication_quota_reservations WHERE reservation_id=?",
            (authorization.quota_reservation_id,),
        ).fetchone()
        self.assertIsNone(reservation["attempt_id"])
        self.assertEqual(reservation["status"], "RESERVED")

    def _publish_with_second_connection_write_at_transport(self, *, mutation):
        coin, authorization, hashes = self._authorization(
            {"symbol": "FENCE"}, "sqlite submission fence content " + mutation,
            event_state="CONFIRMED" if mutation == "withdraw" else "NO_EVENT",
        )
        second = sqlite3.connect(self.db_path, timeout=0.05)
        write_errors = []
        write_completed = []

        def competing_write(request, *, timeout):
            try:
                if mutation == "withdraw":
                    second.execute(
                        "UPDATE layer1_event_lifecycle SET state='WITHDRAWN' WHERE event_id=?",
                        (authorization.event_id,),
                    )
                elif mutation == "no_event_insert":
                    second.execute(
                        "INSERT INTO layer1_event_lifecycle(event_id,asset_id,state,event_type) "
                        "VALUES (?, ?, 'CONFIRMED', 'listing')",
                        (authorization.event_id, authorization.asset_id),
                    )
                elif mutation == "recent_post":
                    second.execute(
                        "INSERT INTO posts(created_at,coin_symbol,content) VALUES (?, ?, ?)",
                        (main.utc_now(), "FENCE", "competing recent post"),
                    )
                elif mutation == "competing_reservation":
                    second.execute(
                        "INSERT INTO publication_quota_reservations "
                        "(reservation_id,day_utc,symbol,status,created_at,updated_at) "
                        "VALUES ('competing-reservation','2026-11-22','FENCE','RESERVED',?,?)",
                        (main.utc_now(), main.utc_now()),
                    )
                second.commit()
                write_completed.append(True)
            except sqlite3.OperationalError as exc:
                write_errors.append(str(exc))
                second.rollback()
            return FakeResponse({
                "code": "000000",
                "data": {"id": "synthetic-fenced-post", "shareLink": "https://www.binance.com/square/post/synthetic-fenced-post"},
            })

        try:
            with patch("main._open_binance_publish_no_redirect", side_effect=competing_write) as transport:
                result = self.publisher.publish(
                    coin, "sqlite submission fence content " + mutation,
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLISHED_CONFIRMED", result.error)
            transport.assert_called_once()
            self.assertEqual(write_completed, [], "concurrent SQLite writer must not cross the submission fence")
            self.assertEqual(len(write_errors), 1)
            self.assertIn("locked", write_errors[0].lower())
            if mutation == "withdraw":
                state = self.publisher.db.conn.execute(
                    "SELECT state FROM layer1_event_lifecycle WHERE event_id=?",
                    (authorization.event_id,),
                ).fetchone()[0]
                self.assertEqual(state, "CONFIRMED")
            elif mutation == "no_event_insert":
                event = self.publisher.db.conn.execute(
                    "SELECT 1 FROM layer1_event_lifecycle WHERE event_id=?",
                    (authorization.event_id,),
                ).fetchone()
                self.assertIsNone(event)
            elif mutation == "recent_post":
                count = self.publisher.db.conn.execute(
                    "SELECT COUNT(*) FROM posts WHERE coin_symbol='FENCE' AND content='competing recent post'"
                ).fetchone()[0]
                self.assertEqual(count, 0)
            elif mutation == "competing_reservation":
                row = self.publisher.db.conn.execute(
                    "SELECT 1 FROM publication_quota_reservations WHERE reservation_id='competing-reservation'"
                ).fetchone()
                self.assertIsNone(row)
        finally:
            second.close()

    def test_sqlite_submission_guard_caps_socket_timeout_at_fifteen_seconds(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "TIMEOUTCAP"}, "sqlite bounded submission timeout",
        )
        original_config = self.publisher.config
        self.publisher.config = replace(original_config, http_timeout_seconds=45)
        observed_timeouts = []

        def transport(request, *, timeout):
            observed_timeouts.append(timeout)
            return FakeResponse({
                "code": "000000",
                "data": {"id": "synthetic-timeout-cap", "shareLink": "https://www.binance.com/square/post/synthetic-timeout-cap"},
            })

        try:
            with patch("main._open_binance_publish_no_redirect", side_effect=transport):
                result = self.publisher.publish(
                    coin, "sqlite bounded submission timeout",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLISHED_CONFIRMED", result.error)
            self.assertEqual(observed_timeouts, [15])
        finally:
            self.publisher.config = original_config

    def test_sqlite_submission_guard_releases_before_response_body_read(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BODYREAD"}, "sqlite response body outside write fence",
            event_state="CONFIRMED",
        )
        second = sqlite3.connect(self.db_path, timeout=0.05)
        writes = []

        class UpdatingResponse(FakeResponse):
            def read(inner_self, size=-1):
                second.execute(
                    "UPDATE layer1_event_lifecycle SET state='WITHDRAWN' WHERE event_id=?",
                    (authorization.event_id,),
                )
                second.commit()
                writes.append(True)
                return super(UpdatingResponse, inner_self).read(size)

        try:
            response = UpdatingResponse({
                "code": "000000",
                "data": {"id": "synthetic-body-read-post", "shareLink": "https://www.binance.com/square/post/synthetic-body-read-post"},
            })
            with patch("main._open_binance_publish_no_redirect", return_value=response) as transport:
                result = self.publisher.publish(
                    coin, "sqlite response body outside write fence",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLISHED_CONFIRMED", result.error)
            transport.assert_called_once()
            self.assertEqual(writes, [True])
            state = self.publisher.db.conn.execute(
                "SELECT state FROM layer1_event_lifecycle WHERE event_id=?",
                (authorization.event_id,),
            ).fetchone()[0]
            self.assertEqual(state, "WITHDRAWN")
        finally:
            second.close()

    def test_sqlite_submission_guard_serializes_event_withdrawal_through_transport(self):
        self._publish_with_second_connection_write_at_transport(mutation="withdraw")

    def test_sqlite_submission_guard_serializes_no_event_insertion_through_transport(self):
        self._publish_with_second_connection_write_at_transport(mutation="no_event_insert")

    def test_sqlite_submission_guard_serializes_recent_post_insertion_through_transport(self):
        self._publish_with_second_connection_write_at_transport(mutation="recent_post")

    def test_sqlite_submission_guard_serializes_competing_quota_reservation_through_transport(self):
        self._publish_with_second_connection_write_at_transport(mutation="competing_reservation")

    def test_postgres_receipt_persistence_failure_keeps_provider_outcome_unknown(self):
        coin, authorization, hashes = self._authorization(
            {"symbol": "BTC"}, "postgres durable receipt failure content",
        )

        class FailingReceiptStore:
            def __init__(self):
                self.calls = []
                self.in_submission_guard = False

            def begin_authorized_attempt(self, **kwargs):
                self.calls.append(("begin", kwargs))
                return None

            @contextmanager
            def authorized_submission_guard(self, **kwargs):
                self.calls.append(("preflight", kwargs))
                self.in_submission_guard = True
                try:
                    yield
                finally:
                    self.in_submission_guard = False

            def record_provider_acceptance_receipt(self, key, **kwargs):
                self.calls.append(("receipt", key, kwargs))
                raise RuntimeError("disposable receipt store unavailable")

            def finish_authorized_attempt(self, key, status, **kwargs):
                self.calls.append(("finish", key, status, kwargs))

        store = FailingReceiptStore()
        publisher = main.PostPublisher(self.config, postgres_store=store)
        response = FakeResponse({
            "code": "000000",
            "data": {
                "id": "pg-receipt-failure-post",
                "shareLink": "https://www.binance.com/square/post/pg-receipt-failure-post",
            },
        })
        try:
            with patch("main._open_binance_publish_no_redirect", return_value=response) as transport:
                result = publisher.publish(
                    coin, "postgres durable receipt failure content",
                    authorization=authorization, image_hashes=hashes,
                )
            self.assertEqual(result.status, "PUBLICATION_UNKNOWN")
            self.assertEqual(result.post_id, "pg-receipt-failure-post")
            self.assertIn("manual reconciliation", result.error.lower())
            transport.assert_called_once()
            finish_calls = [call for call in store.calls if call[0] == "finish"]
            self.assertEqual(len(finish_calls), 1)
            self.assertEqual(finish_calls[0][2], "PUBLICATION_UNKNOWN")
            self.assertFalse(any(
                call[0] == "finish" and call[2] == "PUBLISHED_CONFIRMED"
                for call in store.calls
            ))
            self.assertEqual(
                publisher.db.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
                0,
            )
        finally:
            publisher.db.close()


    def test_jsonl_append_is_idempotent_and_serialized_across_processes(self):
        import subprocess
        import sys

        original = main._POST_HISTORY_FILE
        history = Path(self.tmp.name) / "published_posts.jsonl"
        try:
            main._POST_HISTORY_FILE = str(history)
            self.assertTrue(main._append_post_record(
                "BTC", "market_move", "https://square.example/post/remote-lock-1",
                remote_post_id="remote-lock-1",
            ))
            self.assertTrue(main._append_post_record(
                "BTC", "market_move", "https://square.example/post/remote-lock-1",
                remote_post_id="remote-lock-1",
            ))
            self.assertFalse(main._append_post_record(
                "BTC", "market_move", "https://square.example/post/remote-lock-1",
                remote_post_id="different-remote-id",
            ))
            rows = [json.loads(line) for line in history.read_text().splitlines()]
            self.assertEqual(
                sum(row.get("remote_post_id") == "remote-lock-1" for row in rows),
                1,
            )
            legacy_link = "https://square.example/post/legacy-lock"
            with history.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"symbol": "SOL", "link": legacy_link}) + "\n")
            before_legacy = len(history.read_text().splitlines())
            self.assertTrue(main._append_post_record(
                "SOL", "market_move", legacy_link, remote_post_id="remote-legacy-lock",
            ))
            rows = [json.loads(line) for line in history.read_text().splitlines()]
            self.assertEqual(len(rows), before_legacy)
            self.assertFalse(any(row.get("remote_post_id") == "remote-legacy-lock" for row in rows))

            child = (
                "import sys, main; "
                "main._POST_HISTORY_FILE=sys.argv[1]; "
                "ok=main._append_post_record('ETH','market_move',"
                "'https://square.example/post/remote-lock-race',"
                "remote_post_id='remote-lock-race'); "
                "raise SystemExit(0 if ok else 2)"
            )
            repo = str(Path(__file__).resolve().parents[1])
            workers = [
                subprocess.Popen(
                    [sys.executable, "-c", child, str(history)],
                    cwd=repo, env=os.environ.copy(),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for _ in range(2)
            ]
            outputs = [worker.communicate(timeout=20) for worker in workers]
            self.assertEqual(
                [worker.returncode for worker in workers], [0, 0],
                [output for output in outputs],
            )
            rows = [json.loads(line) for line in history.read_text().splitlines()]
            self.assertEqual(
                sum(row.get("remote_post_id") == "remote-lock-race" for row in rows),
                1,
            )
        finally:
            main._POST_HISTORY_FILE = original



    def test_media_upload_start_rechecks_latest_visual_pass_at_put_boundary(self):
        from layer1.content_generation import DraftStore

        image_hash = "f" * 64
        content = "Visual approval must still be current at the irreversible storage PUT boundary"
        _, authorization, _ = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        store = DraftStore(self.publisher.db.conn)
        owner_token = "d" * 64
        claim = store.claim_media_upload_intent(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash, image_hash=image_hash,
            owner_token=owner_token,
        )
        self.assertEqual(claim["status"], "CLAIMED")
        # A new append-only validation record can supersede the earlier PASS
        # after claim/ticket preparation but before the irreversible PUT gate.
        store.save_visual_validation(
            draft_hash=authorization.content_hash, image_hash=image_hash,
            status="REJECT", reasons=["new visual rejection"],
            validation_version="visual-quality-v3",
        )
        self.assertFalse(store.mark_media_upload_started(
            authorization_id=authorization.authorization_id, image_hash=image_hash,
            owner_token=owner_token, fencing_token=claim["fencing_token"],
        ))
        state = self.publisher.db.conn.execute(
            "SELECT state FROM authorized_media_upload_intents WHERE authorization_id=? AND image_hash=?",
            (authorization.authorization_id, image_hash),
        ).fetchone()[0]
        self.assertEqual(state, "CLAIMED")

    def test_media_upload_intent_serializes_workers_and_fences_expired_claim_owner(self):
        import hashlib
        from layer1.content_generation import DraftStore

        image_bytes = b"durable upload intent ownership fixture"
        image_hash = hashlib.sha256(image_bytes).hexdigest()
        content = "A durable upload intent must serialize concurrent publishers"
        coin, authorization, _ = self._authorization(
            {"symbol": "ABC"}, content, image_hashes=[image_hash],
        )
        store_a = DraftStore(self.publisher.db.conn)
        second_connection = sqlite3.connect(self.db_path, isolation_level=None, timeout=1)
        try:
            store_b = DraftStore(second_connection)
            identity = dict(
                authorization_id=authorization.authorization_id,
                quota_reservation_id=authorization.quota_reservation_id,
                draft_hash=authorization.content_hash, image_hash=image_hash,
                lease_seconds=30,
            )
            first = store_a.claim_media_upload_intent(
                **identity, owner_token="a" * 64, now="2026-11-28T12:00:00+00:00",
            )
            self.assertEqual(first["status"], "CLAIMED")
            self.assertEqual(first["fencing_token"], 1)
            concurrent = store_b.claim_media_upload_intent(
                **identity, owner_token="b" * 64, now="2026-11-28T12:00:01+00:00",
            )
            self.assertEqual(concurrent["status"], "BUSY")
            reclaimed = store_b.claim_media_upload_intent(
                **identity, owner_token="c" * 64, now="2026-11-28T12:01:00+00:00",
            )
            self.assertEqual(reclaimed["status"], "CLAIMED")
            self.assertEqual(reclaimed["fencing_token"], 2)
            self.assertFalse(store_a.mark_media_upload_started(
                authorization_id=authorization.authorization_id, image_hash=image_hash,
                owner_token="a" * 64, fencing_token=1,
                now="2026-11-28T12:01:01+00:00",
            ))
            self.assertTrue(store_b.mark_media_upload_started(
                authorization_id=authorization.authorization_id, image_hash=image_hash,
                owner_token="c" * 64, fencing_token=2,
                now="2026-11-28T12:01:01+00:00",
            ))
            ambiguous = store_a.claim_media_upload_intent(
                **identity, owner_token="d" * 64, now="2026-11-28T12:10:00+00:00",
            )
            self.assertEqual(ambiguous["status"], "AMBIGUOUS")
            self.assertEqual(ambiguous["fencing_token"], 2)
        finally:
            second_connection.close()

    def test_interrupted_media_upload_is_fenced_as_ambiguous_and_never_retried_automatically(self):
        import hashlib
        from image_engine import upload_authorized_image
        from layer1.content_generation import DraftStore

        image_bytes=b"simulated lost provider response after upload began"
        image_hash=hashlib.sha256(image_bytes).hexdigest()
        content="A lost provider response must not trigger a duplicate media upload"
        coin,authorization,hashes=self._authorization(
            {"symbol":"LOST"},content,image_hashes=[image_hash],
        )
        store=DraftStore(self.publisher.db.conn)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"authorized.png"; path.write_bytes(image_bytes)
            common=dict(
                authorization=authorization,dry_run=False,publisher_enabled=True,
                image_path=str(path),api_key="test-key-not-real",symbol="LOST",
                asset_id=coin["asset_id"],content=content,image_hashes=hashes,
                visual_validation_check=store.visual_validation_is_current_pass,
                media_receipt_store=store.save_media_upload_receipt,
                media_receipt_loader=store.load_media_upload_receipt,
                media_intent_claim=store.claim_media_upload_intent,
                media_intent_start=store.mark_media_upload_started,
            )
            with self.assertRaisesRegex(RuntimeError,"simulated lost provider response"):
                upload_authorized_image(
                    **common,
                    upload_fn=lambda snapshot,key: (_ for _ in ()).throw(RuntimeError("simulated lost provider response")),
                )
            state=self.publisher.db.conn.execute(
                "SELECT state FROM authorized_media_upload_intents WHERE authorization_id=? AND image_hash=?",
                (authorization.authorization_id,image_hash),
            ).fetchone()[0]
            self.assertEqual(state,"UPLOAD_IN_FLIGHT")
            second_calls=[]
            with self.assertRaisesRegex(ValueError,"operator/provider reconciliation"):
                upload_authorized_image(
                    **common,
                    upload_fn=lambda snapshot,key: second_calls.append(snapshot),
                )
        self.assertEqual(second_calls,[])

    def test_media_receipt_completion_requires_exact_upload_intent_fencing_owner(self):
        import hashlib
        from layer1.content_generation import DraftStore

        image_hash = hashlib.sha256(b"fenced receipt completion image").hexdigest()
        content = "Receipt completion must be bound to the exact worker fence"
        _, authorization, _ = self._authorization(
            {"symbol":"FENCE"},content,image_hashes=[image_hash],
        )
        store=DraftStore(self.publisher.db.conn)
        claim=store.claim_media_upload_intent(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash,image_hash=image_hash,
            owner_token="1"*64,now="2026-11-28T12:00:00+00:00",
        )
        self.assertTrue(store.mark_media_upload_started(
            authorization_id=authorization.authorization_id,image_hash=image_hash,
            owner_token="1"*64,fencing_token=claim["fencing_token"],
            now="2026-11-28T12:00:01+00:00",
        ))
        values=dict(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash,image_hash=image_hash,
            image_url="https://bin.bnbstatic.com/fenced-receipt.png",
        )
        with self.assertRaisesRegex(ValueError,"another fencing token"):
            store.save_media_upload_receipt(
                **values,intent_owner_token="2"*64,fencing_token=claim["fencing_token"],
            )
        receipt_id=store.save_media_upload_receipt(
            **values,intent_owner_token="1"*64,fencing_token=claim["fencing_token"],
        )
        self.assertTrue(receipt_id)
        state=self.publisher.db.conn.execute(
            "SELECT state FROM authorized_media_upload_intents WHERE authorization_id=? AND image_hash=?",
            (authorization.authorization_id,image_hash),
        ).fetchone()[0]
        self.assertEqual(state,"COMPLETED")

    def test_media_upload_intent_rejects_stale_owner_and_never_reclaims_after_upload_start(self):
        import hashlib
        from layer1.content_generation import DraftStore

        image_bytes = b"upload start is the no-automatic-retry boundary"
        image_hash = hashlib.sha256(image_bytes).hexdigest()
        content = "An uncertain provider upload must not be repeated"
        _, authorization, _ = self._authorization(
            {"symbol": "XYZ"}, content, image_hashes=[image_hash],
        )
        store = DraftStore(self.publisher.db.conn)
        identity = dict(
            authorization_id=authorization.authorization_id,
            quota_reservation_id=authorization.quota_reservation_id,
            draft_hash=authorization.content_hash, image_hash=image_hash,
            lease_seconds=5,
        )
        claim = store.claim_media_upload_intent(
            **identity, owner_token="e" * 64, now="2026-11-28T12:00:00+00:00",
        )
        self.assertTrue(store.mark_media_upload_started(
            authorization_id=authorization.authorization_id, image_hash=image_hash,
            owner_token="e" * 64, fencing_token=claim["fencing_token"],
            now="2026-11-28T12:00:01+00:00",
        ))
        self.assertFalse(store.mark_media_upload_started(
            authorization_id=authorization.authorization_id, image_hash=image_hash,
            owner_token="f" * 64, fencing_token=claim["fencing_token"],
            now="2026-11-28T12:00:02+00:00",
        ))
        later = store.claim_media_upload_intent(
            **identity, owner_token="f" * 64, now="2026-11-28T12:05:00+00:00",
        )
        self.assertEqual(later["status"], "AMBIGUOUS")


if __name__ == "__main__":
    unittest.main()
