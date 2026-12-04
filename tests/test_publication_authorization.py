import sqlite3
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

from layer1.publication_authorization import PublicationAuthorizationEngine


def now():
    return datetime.now(timezone.utc).isoformat()


class PublicationAuthorizationEngineTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE post_analytics (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE TABLE posts (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, coin_symbol TEXT, content TEXT NOT NULL)"
        )
        self.conn.execute("""
            CREATE TABLE publication_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, idempotency_key TEXT NOT NULL UNIQUE,
                coin_symbol TEXT NOT NULL, content_hash TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
        """)
        self.engine = PublicationAuthorizationEngine(self.conn)

    def tearDown(self):
        self.conn.close()

    def reserve(self, symbol="ABC", limit=3):
        return self.engine.reserve_daily_quota(symbol=symbol, daily_limit=limit)

    def authorize(self, reservation, **overrides):
        from layer1.content_generation import DraftStore
        from layer1.editorial_strategy import EditorialBrief, EditorialBriefStore, editorial_brief_payload_hash
        visual_validation_version = overrides.pop(
            "visual_validation_version", "visual-quality-v3",
        )
        args = {
            "symbol": "ABC", "asset_id": "coingecko:abc",
            "content": "$ABC market update. #ABC",
            "image_hashes": [],
            "eligibility_snapshot_at": now(), "eligibility_max_age_seconds": 300,
            "event_state": "NO_EVENT", "evidence_status": "VERIFIED",
            "text_validation_status": "PASS", "visual_validation_status": "NOT_REQUIRED",
            "quota_reservation_id": reservation, "repetition_hard_hours": 12,
        }
        event_type = overrides.pop("event_type", "other")
        args.update(overrides)
        draft_hash = __import__("hashlib").sha256(args["content"].encode()).hexdigest()
        research_id = "research:test:" + args["asset_id"]
        brief_store = EditorialBriefStore(self.conn)
        brief_payload = {
            "event_id": "event:test", "angle_id": "angle:test",
            "research_package_id": research_id, "research_question": "Explain ABC",
            "format": "MARKET_MOVEMENT_EXPLAINER", "angle": "Verified ABC context",
            "audience": "readers", "tone": "cautious",
            "min_words": 20, "max_words": 120, "outline": ("State facts",),
            "approved_claim_ids": ("a" * 64,), "prohibited_claims": (),
            "uncertainty_notes": (), "status": "READY", "policy_version": "test-v1",
        }
        brief_hash = editorial_brief_payload_hash(brief_payload)
        brief = brief_store.save(EditorialBrief(
            event_id=brief_payload["event_id"], angle_id=brief_payload["angle_id"],
            brief_id=brief_hash, version=0, research_package_id=research_id,
            research_question=brief_payload["research_question"],
            format=brief_payload["format"], angle=brief_payload["angle"],
            audience=brief_payload["audience"], tone=brief_payload["tone"],
            min_words=brief_payload["min_words"], max_words=brief_payload["max_words"],
            outline=brief_payload["outline"], approved_claim_ids=brief_payload["approved_claim_ids"],
            prohibited_claims=brief_payload["prohibited_claims"],
            uncertainty_notes=brief_payload["uncertainty_notes"], status="READY",
            brief_hash=brief_hash, policy_version=brief_payload["policy_version"],
        ))
        store = DraftStore(self.conn)
        store.save_draft(
            args["content"], asset_id=args["asset_id"],
            research_package_id=research_id,
            editorial_brief_id=brief.brief_id,
            approved_claim_ids=("a" * 64,),
        )
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS layer1_event_lifecycle (
                event_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, state TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'other'
            )
        """)
        if args["event_state"] != "NO_EVENT":
            self.conn.execute(
                "INSERT OR REPLACE INTO layer1_event_lifecycle(event_id, asset_id, state, event_type) VALUES (?, ?, ?, ?)",
                ("event:test", args["asset_id"], args["event_state"], event_type),
            )
        self.conn.commit()
        store.save_text_validation(
            draft_hash=draft_hash, status=args["text_validation_status"],
            reasons=(), validation_version="content-verification-v2-claim-attribution",
            verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(args["content"], asset_id=args["asset_id"], symbol=args["symbol"]),
        )
        for image_hash in args["image_hashes"]:
            if not isinstance(image_hash, str) or len(image_hash) != 64 or any(
                character not in "0123456789abcdef" for character in image_hash
            ):
                continue
            store.save_visual_validation(
                draft_hash=draft_hash, image_hash=image_hash,
                status=args["visual_validation_status"], reasons=(),
                validation_version=visual_validation_version,
            )
        return self.engine.authorize(**args)

    def _seed_tied_pass_then_later_failure(self, store, *, draft_hash, status, reasons, validation_version):
        tied_time = "2026-11-24T00:00:00+00:00"
        store.connection.executemany(
            "INSERT OR IGNORE INTO validation_sequence_ledger(sequence) VALUES (?)",
            [(1,), (2,)],
        )
        store.connection.executemany(
            "INSERT INTO content_draft_validation_results "
            "(validation_id,draft_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                ("f" * 64, draft_hash, "PASS", "[]", "text-v1", tied_time, 1),
                ("a" * 64, draft_hash, status, '["later failure"]', "text-v2", tied_time, 2),
            ],
        )
        return "a" * 64

    def test_actual_authorization_rejects_older_pass_when_equal_timestamp_later_reject_exists(self):
        from layer1.content_generation import DraftStore
        reservation = self.reserve()
        def seed_reject(store, *, draft_hash, status, reasons, validation_version, **kwargs):
            return self._seed_tied_pass_then_later_failure(
                store, draft_hash=draft_hash, status="REJECT",
                reasons=reasons, validation_version=validation_version,
            )
        with patch.object(DraftStore, "save_text_validation", seed_reject):
            with self.assertRaisesRegex(ValueError, "persisted text validation is not PASS"):
                self.authorize(reservation)
        draft_hash = __import__("hashlib").sha256(b"$ABC market update. #ABC").hexdigest()
        self.assertEqual(DraftStore(self.conn).latest_text_validation(draft_hash), "REJECT")

    def test_actual_authorization_rejects_older_pass_when_equal_timestamp_later_needs_revision_exists(self):
        from layer1.content_generation import DraftStore
        reservation = self.reserve()
        def seed_needs_revision(store, *, draft_hash, status, reasons, validation_version, **kwargs):
            return self._seed_tied_pass_then_later_failure(
                store, draft_hash=draft_hash, status="NEEDS_REVISION",
                reasons=reasons, validation_version=validation_version,
            )
        with patch.object(DraftStore, "save_text_validation", seed_needs_revision):
            with self.assertRaisesRegex(ValueError, "persisted text validation is not PASS"):
                self.authorize(reservation)
        draft_hash = __import__("hashlib").sha256(b"$ABC market update. #ABC").hexdigest()
        self.assertEqual(DraftStore(self.conn).latest_text_validation(draft_hash), "NEEDS_REVISION")

    def test_authorization_rejects_pass_from_an_obsolete_visual_validation_version(self):
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "current visual validation version"):
            self.authorize(
                reservation,
                image_hashes=["c" * 64],
                visual_validation_status="PASS",
                visual_validation_version="visual-quality-v1",
            )
        self.assertEqual(self.engine.quota_status(reservation), "RESERVED")

    def test_no_event_snapshot_cannot_bypass_existing_withdrawn_event(self):
        reservation = self.reserve()
        self.conn.execute("""
            CREATE TABLE layer1_event_lifecycle (
                event_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, state TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'other'
            )
        """)
        self.conn.execute(
            "INSERT INTO layer1_event_lifecycle(event_id, asset_id, state, event_type) VALUES (?, ?, ?, ?)",
            ("event:test", "coingecko:abc", "WITHDRAWN", "listing"),
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "EVENT_LIFECYCLE_STATE_MISMATCH"):
            self.authorize(reservation, event_state="NO_EVENT")

    def test_no_event_authorization_is_invalidated_if_its_event_lifecycle_appears(self):
        reservation = self.reserve()
        auth = self.authorize(reservation, event_state="NO_EVENT")
        self.conn.execute(
            "INSERT INTO layer1_event_lifecycle(event_id, asset_id, state, event_type) VALUES (?, ?, ?, ?)",
            ("event:test", "coingecko:abc", "WITHDRAWN", "listing"),
        )
        self.conn.commit()
        self.assertIn(
            "UNEXPECTED_PERSISTED_EVENT_FOR_NO_EVENT_AUTHORIZATION",
            self.engine.validate_persisted_event_binding(auth),
        )

    def test_authorization_binds_exact_editorial_event_and_revalidates_current_lifecycle(self):
        reservation = self.reserve()
        auth = self.authorize(reservation, event_state="CONFIRMED")
        self.assertEqual(auth.event_id, "event:test")
        self.assertTrue(auth.verify_integrity())
        self.assertEqual(self.engine.validate_persisted_event_binding(auth), ())

        self.conn.execute(
            "UPDATE layer1_event_lifecycle SET state='WITHDRAWN' WHERE event_id='event:test'"
        )
        self.conn.commit()
        self.assertIn(
            "EVENT_LIFECYCLE_CHANGED_AFTER_AUTHORIZATION",
            self.engine.validate_persisted_event_binding(auth),
        )

    def test_tampered_editorial_claim_allowlist_invalidates_authorization(self):
        reservation = self.reserve()
        auth = self.authorize(reservation, event_state="CONFIRMED")
        row = self.conn.execute(
            "SELECT payload_json FROM editorial_brief_versions WHERE brief_id=?",
            (auth.editorial_brief_id,),
        ).fetchone()
        import json
        payload = json.loads(row[0])
        payload["approved_claim_ids"] = []
        self.conn.execute(
            "UPDATE editorial_brief_versions SET payload_json=? WHERE brief_id=?",
            (json.dumps(payload, sort_keys=True, separators=(",", ":")), auth.editorial_brief_id),
        )
        self.conn.commit()
        self.assertIn(
            "EDITORIAL_CLAIM_ALLOWLIST_INVALID",
            self.engine.validate_persisted_event_binding(auth),
        )

    def test_persisted_event_asset_mismatch_invalidates_authorization(self):
        reservation = self.reserve()
        auth = self.authorize(reservation, event_state="CONFIRMED")
        self.conn.execute(
            "UPDATE layer1_event_lifecycle SET asset_id='coingecko:other' WHERE event_id='event:test'"
        )
        self.conn.commit()
        self.assertIn(
            "EVENT_ASSET_IDENTITY_CHANGED",
            self.engine.validate_persisted_event_binding(auth),
        )

    def test_authorization_is_immutable_hash_bound_to_exact_payload(self):
        reservation = self.reserve()
        auth = self.authorize(reservation)
        self.assertTrue(auth.verify_integrity())
        self.assertTrue(auth.draft_id)
        self.assertEqual(auth.research_package_id, "research:test:coingecko:abc")
        self.assertTrue(auth.editorial_brief_id)
        self.assertEqual(auth.approved_claim_ids, ("a" * 64,))
        self.assertEqual(len(auth.draft_provenance_hash), 64)
        self.assertEqual(auth.validate_for_submission(
            symbol="ABC", asset_id="coingecko:abc",
            content="$ABC market update. #ABC", image_hashes=[],
        ), ())
        self.assertTrue(self.engine.quota_status(reservation) == "RESERVED")

    def test_authorization_requires_a_persisted_draft_and_approved_claim_provenance(self):
        from layer1.content_generation import DraftStore
        reservation = self.reserve()
        content = "$ABC unpersisted draft. #ABC"
        draft_hash = __import__("hashlib").sha256(content.encode()).hexdigest()
        with self.assertRaisesRegex(ValueError, "exact persisted draft provenance"):
            DraftStore(self.conn).save_text_validation(
                draft_hash=draft_hash, status="PASS", reasons=(),
                validation_version="content-verification-v2-claim-attribution",
                verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(content),
            )
        with self.assertRaisesRegex(ValueError, "exact draft must be persisted"):
            self.engine.authorize(
                symbol="ABC", asset_id="coingecko:abc", content=content,
                image_hashes=[], eligibility_snapshot_at=now(),
                eligibility_max_age_seconds=300, event_state="NO_EVENT",
                evidence_status="VERIFIED", text_validation_status="PASS",
                visual_validation_status="NOT_REQUIRED",
                quota_reservation_id=reservation, repetition_hard_hours=12,
            )
        self.engine.mark_quota_status(reservation, "RELEASED")

    def test_changed_draft_asset_or_image_hash_is_rejected(self):
        reservation = self.reserve()
        auth = self.authorize(reservation)
        self.assertIn("DRAFT_CONTENT_CHANGED", auth.validate_for_submission(
            symbol="ABC", asset_id="coingecko:abc",
            content="$ABC changed. #ABC", image_hashes=[],
        ))
        self.assertIn("ASSET_IDENTITY_CHANGED", auth.validate_for_submission(
            symbol="XYZ", asset_id="coingecko:xyz",
            content="$ABC market update. #ABC", image_hashes=[],
        ))
        self.assertIn("IMAGE_ARTIFACT_CHANGED", auth.validate_for_submission(
            symbol="ABC", asset_id="coingecko:abc",
            content="$ABC market update. #ABC", image_hashes=["f" * 64],
        ))

    def test_stale_eligibility_event_state_and_expired_authorization_are_rejected(self):
        reservation = self.reserve()
        stale = (datetime.now(timezone.utc) - timedelta(seconds=400)).isoformat()
        with self.assertRaisesRegex(ValueError, "SPOT_ELIGIBILITY_SNAPSHOT_STALE"):
            self.authorize(reservation, eligibility_snapshot_at=stale)
        self.engine.mark_quota_status(reservation, "RELEASED")

        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "EVENT_STATE_NOT_PUBLISHABLE"):
            self.authorize(reservation, event_state="STALE")
        self.engine.mark_quota_status(reservation, "RELEASED")
        self.conn.execute("DELETE FROM layer1_event_lifecycle WHERE event_id='event:test'")
        self.conn.commit()

        reservation = self.reserve()
        auth = self.authorize(reservation, ttl_seconds=1)
        expired = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        self.assertIn("AUTHORIZATION_EXPIRED", auth.validate_for_submission(
            symbol="ABC", asset_id="coingecko:abc",
            content="$ABC market update. #ABC", image_hashes=[], now=expired,
        ))

    def test_missing_evidence_text_visual_or_duplicate_gate_denies_authorization(self):
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "EVIDENCE_GATE_FAILED"):
            self.authorize(reservation, evidence_status="UNVERIFIED")
        self.engine.mark_quota_status(reservation, "RELEASED")
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "persisted text validation is not PASS"):
            self.authorize(reservation, text_validation_status="REJECT")
        self.engine.mark_quota_status(reservation, "RELEASED")
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "VISUAL_VALIDATION_FAILED"):
            self.authorize(
                reservation, visual_validation_status="REJECT",
                content="$ABC visual gate test. #ABC",
            )
        self.engine.mark_quota_status(reservation, "RELEASED")
        reservation = self.reserve()
        self.conn.execute(
            "INSERT INTO posts(created_at, coin_symbol, content) VALUES (?, ?, ?)",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), "ABC", "prior content"),
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "RECENT_POST_COOLDOWN"):
            self.authorize(reservation, content="$ABC duplicate gate test. #ABC")

    def test_image_authorization_requires_visual_pass_and_exact_hash(self):
        image_hash = "a" * 64
        reservation = self.reserve()
        auth = self.authorize(
            reservation, image_hashes=[image_hash], visual_validation_status="PASS",
        )
        self.assertEqual(auth.image_hashes, (image_hash,))
        self.assertEqual(auth.validate_for_submission(
            symbol="ABC", asset_id="coingecko:abc",
            content="$ABC market update. #ABC", image_hashes=[image_hash],
        ), ())

    def test_media_receipt_requires_a_persisted_upload_intent_and_fencing_owner(self):
        from layer1.content_generation import DraftStore

        image_hash = "c" * 64
        reservation = self.reserve()
        auth = self.authorize(
            reservation, image_hashes=[image_hash], visual_validation_status="PASS",
        )
        store = DraftStore(self.conn)
        store.save_image_artifact({
            "provider": "cloudflare_workers_ai", "model": "@cf/black-forest-labs/flux-2-klein-4b",
            "generated_at": now(), "prompt_hash": "d" * 64,
            "generation_parameters": {"width": 1080, "height": 1350, "output_format": "PNG"},
            "source_image_hash": "e" * 64, "final_image_hash": image_hash,
            "draft_hash": auth.content_hash, "asset_id": "coingecko:abc",
            "symbol": "ABC", "dimensions": [1080, 1350],
        }, image_path="/tmp/nonexistent-test-artifact.png")

        with self.assertRaisesRegex(ValueError, "persisted upload intent"):
            store.save_media_upload_receipt(
                authorization_id=auth.authorization_id,
                quota_reservation_id=reservation,
                draft_hash=auth.content_hash, image_hash=image_hash,
                image_url="https://bin.bnbstatic.com/media/test.png",
                intent_owner_token="f" * 64, fencing_token=1,
            )

        self.assertIsNone(store.load_media_upload_receipt(auth.authorization_id, image_hash))

    def test_daily_quota_reservations_are_atomic_and_include_existing_analytics(self):
        first = self.reserve(limit=1)
        self.assertIsNotNone(first)
        self.assertIsNone(self.reserve(limit=1))
        self.engine.mark_quota_status(first, "RELEASED")
        self.conn.execute("INSERT INTO post_analytics(created_at) VALUES (?)", (now()[:10],))
        self.conn.commit()
        self.assertIsNone(self.reserve(limit=1))

    def test_quota_state_machine_rejects_illegal_transitions(self):
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "illegal quota reservation transition"):
            self.engine.mark_quota_status(reservation, "PUBLISHED_CONFIRMED")
        self.engine.mark_quota_status(reservation, "SUBMITTING")
        self.engine.mark_quota_status(reservation, "PUBLICATION_UNKNOWN")
        self.engine.mark_quota_status(reservation, "PUBLISHED_CONFIRMED")
        with self.assertRaisesRegex(ValueError, "illegal quota reservation transition"):
            self.engine.mark_quota_status(reservation, "RELEASED")

    def test_image_hashes_must_be_unique_sha256_hex_and_asset_identity_canonical(self):
        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "unique"):
            self.authorize(
                reservation, image_hashes=["a" * 64, "a" * 64],
                visual_validation_status="PASS",
            )
        self.engine.mark_quota_status(reservation, "RELEASED")

        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "SHA-256 hex"):
            self.authorize(
                reservation, image_hashes=["z" * 64],
                visual_validation_status="PASS",
            )
        self.engine.mark_quota_status(reservation, "RELEASED")

        reservation = self.reserve()
        with self.assertRaisesRegex(ValueError, "canonical asset identity"):
            self.authorize(reservation, asset_id="coingecko:")
        self.engine.mark_quota_status(reservation, "RELEASED")

    def test_authorization_cannot_be_created_with_another_symbols_quota(self):
        reservation = self.reserve(symbol="XYZ")
        with self.assertRaisesRegex(ValueError, "quota reservation is missing"):
            self.authorize(reservation)


    def test_unresolved_attempt_blocks_even_for_exceptional_event(self):
        reservation = self.reserve()
        self.conn.execute(
            "INSERT INTO publication_attempts(idempotency_key,coin_symbol,content_hash,status,created_at,updated_at) "
            "VALUES (?, ?, ?, 'PUBLICATION_UNKNOWN', ?, ?)",
            ("prior-attempt", "ABC", "b" * 64, now(), now()),
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "UNRESOLVED_PUBLICATION_ATTEMPT"):
            self.authorize(
                reservation, event_state="CONFIRMED", event_type="new_listing",
                content="$ABC exceptional listing update. #ABC",
            )

    def test_competing_active_quota_reservation_blocks_authorization(self):
        first = self.reserve()
        second = self.reserve()
        with self.assertRaisesRegex(ValueError, "COMPETING_ACTIVE_QUOTA_RESERVATION"):
            self.authorize(first)
        self.assertEqual(self.engine.quota_status(first), "RESERVED")
        self.assertEqual(self.engine.quota_status(second), "RESERVED")

    def test_exceptional_event_bypasses_recent_symbol_cooldown_only(self):
        reservation = self.reserve()
        self.conn.execute(
            "INSERT INTO posts(created_at, coin_symbol, content) VALUES (?, ?, ?)",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), "ABC", "prior content"),
        )
        self.conn.commit()
        auth = self.authorize(
            reservation, event_state="CONFIRMED", event_type="new_listing",
            content="$ABC verified new listing update. #ABC",
        )
        self.assertTrue(auth.duplicate_policy_passed)

    def test_duplicate_policy_is_rechecked_against_new_persisted_post(self):
        reservation = self.reserve()
        auth = self.authorize(reservation)
        self.conn.execute(
            "INSERT INTO posts(created_at, coin_symbol, content) VALUES (?, ?, ?)",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), "ABC", "later competing post"),
        )
        self.conn.commit()
        self.assertIn(
            "RECENT_POST_COOLDOWN",
            self.engine.validate_persisted_duplicate_policy(auth),
        )


if __name__ == "__main__":
    unittest.main()
