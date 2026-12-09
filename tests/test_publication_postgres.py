import unittest
from pathlib import Path
from unittest.mock import call, patch


class PublicationPostgresStateMachineTests(unittest.TestCase):
    def test_daily_quota_counts_unmirrored_analytics_and_reservations_additively(self):
        from layer1.publication_postgres import _quota_usage_count

        self.assertEqual(_quota_usage_count(1, 7), 8)
        self.assertEqual(_quota_usage_count(3, 0), 3)
        self.assertEqual(_quota_usage_count(0, 7), 7)
        for invalid in (True, -1, 1.5, "1"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    _quota_usage_count(invalid, 0)

    def test_quota_state_machine_accepts_only_forward_transitions(self):
        from layer1.publication_postgres import validate_quota_transition

        self.assertTrue(validate_quota_transition("RESERVED", "SUBMITTING"))
        self.assertTrue(validate_quota_transition("SUBMITTING", "PUBLICATION_UNKNOWN"))
        self.assertTrue(validate_quota_transition("PUBLICATION_UNKNOWN", "PUBLISHED_CONFIRMED"))
        self.assertTrue(validate_quota_transition("RESERVED", "RELEASED"))
        self.assertFalse(validate_quota_transition("RELEASED", "RESERVED"))
        self.assertFalse(validate_quota_transition("PUBLISHED_CONFIRMED", "FAILED_CONFIRMED"))
        self.assertFalse(validate_quota_transition("SUBMITTING", "RELEASED"))

    def test_attempt_state_machine_never_reopens_terminal_attempts(self):
        from layer1.publication_postgres import validate_attempt_transition

        self.assertTrue(validate_attempt_transition("SUBMITTING", "PUBLICATION_UNKNOWN"))
        self.assertTrue(validate_attempt_transition("SUBMITTING", "FAILED_CONFIRMED"))
        self.assertTrue(validate_attempt_transition("PUBLICATION_UNKNOWN", "PUBLISHED_CONFIRMED"))
        self.assertFalse(validate_attempt_transition("PUBLISHED_CONFIRMED", "SUBMITTING"))
        self.assertFalse(validate_attempt_transition("FAILED_CONFIRMED", "PUBLICATION_UNKNOWN"))
        self.assertFalse(validate_attempt_transition("SUBMITTING", "RELEASED"))

    def test_interrupted_submitting_attempt_is_eligible_for_operator_reconciliation(self):
        from layer1.publication_postgres import validate_reconciliation_source_status

        self.assertTrue(validate_reconciliation_source_status("SUBMITTING"))
        self.assertTrue(validate_reconciliation_source_status("PUBLICATION_UNKNOWN"))
        self.assertFalse(validate_reconciliation_source_status("PUBLISHED_CONFIRMED"))
        self.assertFalse(validate_reconciliation_source_status("FAILED_CONFIRMED"))

    def test_invalid_or_unknown_states_are_rejected(self):
        from layer1.publication_postgres import validate_quota_transition, validate_attempt_transition

        self.assertFalse(validate_quota_transition("NOT_A_STATE", "RESERVED"))
        self.assertFalse(validate_quota_transition("RESERVED", "NOT_A_STATE"))
        self.assertFalse(validate_attempt_transition("NOT_A_STATE", "SUBMITTING"))
        self.assertFalse(validate_attempt_transition("SUBMITTING", "NOT_A_STATE"))

    def test_event_revision_payload_and_evidence_are_bounded(self):
        from layer1.publication_postgres import validate_event_revision_payload

        payload_json, refs_json = validate_event_revision_payload(
            {"headline": "Exchange announcement"}, ["source:announcement:123"],
        )
        self.assertIn("Exchange announcement", payload_json)
        self.assertEqual(refs_json, '["source:announcement:123"]')
        with self.assertRaisesRegex(ValueError, "payload exceeds"):
            validate_event_revision_payload({"body": "x" * (256 * 1024)}, ["source:1"])
        with self.assertRaisesRegex(ValueError, "too many"):
            validate_event_revision_payload({}, [f"source:{i}" for i in range(101)])
        with self.assertRaisesRegex(ValueError, "too long"):
            validate_event_revision_payload({}, ["x" * 2049])
        nested = current = {}
        for _ in range(1200):
            current["child"] = {}
            current = current["child"]
        with self.assertRaisesRegex(ValueError, "structural limits"):
            validate_event_revision_payload(nested, ["source:1"])


class PublicationPostgresMigrationTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_postgres_projection_recovery_apply_is_idempotent_on_guarded_disposable_database(self):
        import os
        import tempfile
        import uuid
        from datetime import datetime, timezone
        from layer1.publication_postgres import PostgresPublicationStore
        from layer1.publication_projection_recovery import recover_postgres_publication_projections
        from tests.postgres_test_support import validate_postgres_test_target

        dsn = os.environ["TEST_POSTGRES_DSN"]
        validate_postgres_test_target(dsn, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip())
        store = PostgresPublicationStore(dsn)
        remote_id = "projection-recovery-" + uuid.uuid4().hex
        share_link = "https://www.binance.com/square/post/" + remote_id
        created_at = datetime.now(timezone.utc)
        metadata = {
            "remote_post_id": remote_id, "share_link": share_link,
            "publication_status": "PUBLISHED_CONFIRMED", "catalyst": "market_move",
        }
        post = None
        try:
            post = store.conn.execute(
                "INSERT INTO posts(created_at,coin_symbol,content,metadata) VALUES (%s,%s,%s,%s::jsonb) RETURNING id",
                (created_at, "ETH", "ETH projection recovery test #ETH " + remote_id,
                 __import__("json").dumps(metadata, sort_keys=True)),
            ).fetchone()
            with tempfile.TemporaryDirectory() as directory:
                history = Path(directory) / "published_posts.jsonl"
                first = recover_postgres_publication_projections(
                    store.conn, history_path=history, apply=True,
                )
                self.assertEqual(first["mode"], "APPLIED")
                self.assertEqual(first["summary"]["analytics_rebuilt"], 1)
                self.assertEqual(first["summary"]["jsonl_appended"], 1)
                analytics = store.conn.execute(
                    "SELECT post_id,coin_symbol,remote_post_id,square_post_link FROM post_analytics WHERE remote_post_id=%s",
                    (remote_id,),
                ).fetchall()
                self.assertEqual(len(analytics), 1)
                self.assertEqual(analytics[0]["post_id"], post["id"])
                self.assertEqual(analytics[0]["coin_symbol"], "ETH")
                record = __import__("json").loads(history.read_text(encoding="utf-8").strip())
                self.assertEqual(record["remote_post_id"], remote_id)
                second = recover_postgres_publication_projections(
                    store.conn, history_path=history, apply=True,
                )
                self.assertEqual(second["summary"]["analytics_rebuilt"], 0)
                self.assertEqual(second["summary"]["jsonl_appended"], 0)
                self.assertEqual(len(history.read_text(encoding="utf-8").splitlines()), 1)
        finally:
            if post is not None:
                store.conn.execute("DELETE FROM post_analytics WHERE remote_post_id=%s", (remote_id,))
                store.conn.execute("DELETE FROM posts WHERE id=%s", (post["id"],))
            store.close()

    def test_media_upload_terminal_failure_migration_is_fenced_and_preserves_put_ack(self):
        path = (Path(__file__).resolve().parents[1] / "layer1" / "migrations"
                / "publication_postgresql" / "0010_media_upload_terminal_failure.sql")
        source = path.read_text(encoding="utf-8").upper()
        self.assertIn("STATE IN ('CLAIMED','TICKET_ISSUED','UPLOAD_IN_FLIGHT','COMPLETED','FAILED')", source)
        self.assertIn("ADD COLUMN IF NOT EXISTS FAILURE_CODE TEXT", source)
        self.assertIn("ADD COLUMN IF NOT EXISTS FAILED_AT TIMESTAMPTZ", source)
        self.assertIn("STATE = 'FAILED'", source)
        self.assertIn("ENCRYPTED_TICKET IS NULL", source)
        self.assertIn("PUT_ACKNOWLEDGED_AT IS NULL OR STATE IN ('UPLOAD_IN_FLIGHT','COMPLETED','FAILED')", source)
        self.assertNotRegex(source, r"DROP\s+(TABLE|COLUMN|INDEX)")
        self.assertNotIn("DELETE FROM", source)
        self.assertNotIn("TRUNCATE", source)

    def test_runtime_store_verifies_migrations_without_applying_them(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import main

        config = SimpleNamespace(persistence_backend="postgresql", postgres_dsn="postgresql://app:secret@example.invalid/db")
        store = object()
        with patch("layer1.publication_postgres.verify_publication_postgres_migrations", return_value=("0001_example.sql",)) as verify:
            with patch("layer1.publication_postgres.PostgresPublicationStore", return_value=store):
                with patch("layer1.publication_postgres.apply_publication_postgres_migrations") as apply:
                    self.assertIs(main._create_runtime_postgres_store(config), store)
        verify.assert_called_once_with(config.postgres_dsn)
        apply.assert_not_called()

    def test_runtime_migration_verifier_checks_all_expected_checksums_read_only(self):
        import hashlib
        import tempfile
        from unittest.mock import patch
        from layer1.onchain_postgres import verify_postgres_migrations

        with tempfile.TemporaryDirectory() as tmp:
            migration = Path(tmp) / "0001_example.sql"
            migration.write_text("CREATE TABLE example (id INTEGER);\n", encoding="utf-8")
            checksum = hashlib.sha256(migration.read_bytes()).hexdigest()
            with patch("layer1.onchain_postgres._driver") as driver:
                driver.return_value = (driver, None)
                connection = driver.connect.return_value.__enter__.return_value
                connection.execute.return_value.fetchone.return_value = (checksum,)
                self.assertEqual(
                    verify_postgres_migrations("postgresql://app:secret@example.invalid/db", tmp),
                    ("0001_example.sql",),
                )
                statements = [call.args[0] for call in connection.execute.call_args_list]
                self.assertEqual(len(statements), 1)
                self.assertEqual(statements[0], "SELECT checksum FROM layer1_schema_migrations WHERE version=%s")

    def test_runtime_migration_verifier_rejects_a_missing_migration(self):
        import tempfile
        from unittest.mock import patch
        from layer1.onchain_postgres import verify_postgres_migrations

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "0001_example.sql").write_text("SELECT 1;", encoding="utf-8")
            with patch("layer1.onchain_postgres._driver") as driver:
                driver.return_value = (driver, None)
                connection = driver.connect.return_value.__enter__.return_value
                connection.execute.return_value.fetchone.return_value = None
                with self.assertRaisesRegex(RuntimeError, "missing applied PostgreSQL migration"):
                    verify_postgres_migrations("postgresql://app:secret@example.invalid/db", tmp)
                self.assertEqual(connection.execute.call_count, 1)
                self.assertTrue(connection.execute.call_args.args[0].startswith("SELECT"))

    def test_runtime_migration_verifier_rejects_checksum_drift(self):
        import tempfile
        from unittest.mock import patch
        from layer1.onchain_postgres import verify_postgres_migrations

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "0001_example.sql").write_text("SELECT 2;", encoding="utf-8")
            with patch("layer1.onchain_postgres._driver") as driver:
                driver.return_value = (driver, None)
                connection = driver.connect.return_value.__enter__.return_value
                connection.execute.return_value.fetchone.return_value = ("wrong-checksum",)
                with self.assertRaisesRegex(RuntimeError, "applied migration checksum changed"):
                    verify_postgres_migrations("postgresql://app:secret@example.invalid/db", tmp)
                self.assertEqual(connection.execute.call_count, 1)
                self.assertTrue(connection.execute.call_args.args[0].startswith("SELECT"))

    def test_media_upload_receipt_migration_is_additive_and_binds_authorization_to_image(self):
        path = (Path(__file__).resolve().parents[1] / "layer1" / "migrations"
                / "publication_postgresql" / "0006_media_upload_receipts.sql")
        source = path.read_text(encoding="utf-8").upper()
        self.assertIn("CREATE TABLE IF NOT EXISTS PUBLICATION_MEDIA_UPLOAD_RECEIPTS", source)
        self.assertIn("REFERENCES PUBLICATION_AUTHORIZATIONS(AUTHORIZATION_ID)", source)
        self.assertIn("UNIQUE(AUTHORIZATION_ID,IMAGE_HASH)", source)
        self.assertIn("IMAGE_URL TEXT NOT NULL", source)
        self.assertIn("UNIQUE(AUTHORIZATION_ID,IMAGE_URL)", source)
        self.assertNotRegex(source, r"DROP\s+(TABLE|COLUMN|INDEX)")
        self.assertNotIn("DELETE FROM", source)
        self.assertNotIn("TRUNCATE", source)

    def test_media_upload_intent_migration_is_additive_and_fenced(self):
        path = (Path(__file__).resolve().parents[1] / "layer1" / "migrations"
                / "publication_postgresql" / "0008_media_upload_intents.sql")
        source = path.read_text(encoding="utf-8").upper()
        self.assertIn("CREATE TABLE IF NOT EXISTS PUBLICATION_MEDIA_UPLOAD_INTENTS", source)
        self.assertIn("PRIMARY KEY(AUTHORIZATION_ID,IMAGE_HASH)", source)
        self.assertIn("FENCING_TOKEN BIGINT NOT NULL CHECK(FENCING_TOKEN > 0)", source)
        self.assertIn("STATE IN ('CLAIMED','UPLOAD_IN_FLIGHT','COMPLETED')", source)
        self.assertIn("REFERENCES PUBLICATION_AUTHORIZATIONS(AUTHORIZATION_ID)", source)
        self.assertIn("REFERENCES PUBLICATION_QUOTA_RESERVATIONS(RESERVATION_ID)", source)
        self.assertNotRegex(source, r"DROP\s+(TABLE|COLUMN|INDEX)")
        self.assertNotIn("DELETE FROM", source)
        self.assertNotIn("TRUNCATE", source)

    def test_mark_media_upload_failed_is_owner_fenced_and_clears_ticket_envelope(self):
        from contextlib import contextmanager
        from layer1.publication_postgres import PostgresPublicationStore

        authorization_id = "a" * 64
        image_hash = "c" * 64
        owner_token = "d" * 64
        class Cursor:
            def __init__(self, row=None): self.row = row
            def fetchone(self): return self.row
        class Connection:
            def __init__(self): self.statements = []
            @contextmanager
            def transaction(self): yield
            def execute(self, sql, params=None):
                self.statements.append((sql, params))
                if "UPDATE publication_media_upload_intents SET state='FAILED'" in sql:
                    return Cursor({"authorization_id": authorization_id})
                raise AssertionError("unexpected SQL: " + sql)
        connection = Connection()
        store = object.__new__(PostgresPublicationStore)
        store.conn = connection

        changed = store.mark_media_upload_failed(
            authorization_id=authorization_id, image_hash=image_hash,
            owner_token=owner_token, fencing_token=9,
            failure_code="PROVIDER_REPORTED_FAILURE", now="2026-11-29T12:00:00+00:00",
        )
        self.assertTrue(changed)
        sql, params = connection.statements[0]
        self.assertIn("state='UPLOAD_IN_FLIGHT'", sql)
        self.assertIn("owner_token=%s", sql)
        self.assertIn("fencing_token=%s", sql)
        self.assertIn("encrypted_ticket=NULL", sql)
        self.assertIn("ticket_key_id=NULL", sql)
        self.assertIn("ticket_issued_at=NULL", sql)
        self.assertIn("failure_code=%s", sql)
        self.assertIn("failed_at=%s", sql)
        self.assertEqual(params[0], "PROVIDER_REPORTED_FAILURE")
        self.assertIn(owner_token, params)
        self.assertIn(9, params)

    def test_mark_media_upload_failed_rejects_invalid_reason_and_fence(self):
        from layer1.publication_postgres import PostgresPublicationStore
        store = object.__new__(PostgresPublicationStore)
        class Connection:
            def __init__(self): self.calls = 0
            def execute(self, *args, **kwargs): self.calls += 1
        connection = Connection()
        store.conn = connection
        common = dict(authorization_id="a"*64, image_hash="b"*64,
                      owner_token="c"*64, fencing_token=1,
                      failure_code="PROVIDER_REPORTED_FAILURE")
        for overrides in ({"failure_code":"provider failure"}, {"failure_code":""},
                          {"fencing_token":True}, {"owner_token":"bad"}):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    store.mark_media_upload_failed(**(common | overrides))
        self.assertEqual(connection.calls, 0)

    def test_failed_media_upload_intent_is_terminal_and_never_reclaimed(self):
        from contextlib import contextmanager
        from datetime import datetime, timezone
        from unittest.mock import patch
        from layer1.publication_postgres import PostgresPublicationStore
        authorization_id, draft_hash, image_hash = "a"*64, "b"*64, "c"*64
        quota_id = "quota:terminal-failure"
        row = {"quota_reservation_id":quota_id,"draft_hash":draft_hash,"state":"FAILED",
               "owner_token":"d"*64,"fencing_token":12,
               "lease_expires_at":datetime(2026,11,29,11,0,tzinfo=timezone.utc)}
        class Cursor:
            def __init__(self, value=None): self.value=value
            def fetchone(self): return self.value
        class Connection:
            def __init__(self): self.statements=[]
            @contextmanager
            def transaction(self): yield
            def execute(self, sql, params=None):
                self.statements.append((sql,params))
                if "pg_advisory_xact_lock" in sql: return Cursor()
                if "SELECT authorization_id FROM publication_quota_reservations" in sql:
                    return Cursor({"authorization_id":authorization_id})
                if "SELECT quota_reservation_id,payload_json FROM publication_authorizations" in sql:
                    return Cursor({"quota_reservation_id":quota_id,"payload_json":{"content_hash":draft_hash,"image_hashes":[image_hash]}})
                if "SELECT 1 FROM image_generation_artifacts" in sql: return Cursor({"present":1})
                if "SELECT quota_reservation_id,draft_hash,state,owner_token,fencing_token,lease_expires_at" in sql:
                    return Cursor(row)
                raise AssertionError("unexpected SQL: "+sql)
        connection=Connection(); store=object.__new__(PostgresPublicationStore); store.conn=connection
        store.load_latest_visual_validation=lambda *_:{"status":"PASS","validation_version":"visual-quality-v3"}
        with patch("layer1.authorization_snapshot.verify_authorization_snapshot"):
            result=store.claim_media_upload_intent(
                authorization_id=authorization_id,quota_reservation_id=quota_id,draft_hash=draft_hash,
                image_hash=image_hash,owner_token="e"*64,now="2026-11-29T12:00:00+00:00",lease_seconds=60,
            )
        self.assertEqual(result["status"],"FAILED")
        self.assertEqual(result["fencing_token"],12)
        self.assertFalse(any("UPDATE publication_media_upload_intents SET state='CLAIMED'" in sql for sql,_ in connection.statements))

    def test_postgres_media_upload_intent_claim_and_start_use_advisory_lock_and_fencing(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from layer1.publication_postgres import PostgresPublicationStore

        authorization_id = "a" * 64
        draft_hash = "b" * 64
        image_hash = "c" * 64
        quota_id = "quota:pg-media-intent"
        class Cursor:
            def __init__(self, row=None): self.row = row
            def fetchone(self): return self.row
        class Connection:
            def __init__(self): self.statements=[]
            @contextmanager
            def transaction(self): yield
            def execute(self, sql, params=None):
                self.statements.append((sql,params))
                if "pg_advisory_xact_lock" in sql:
                    return Cursor(None)
                if "SELECT authorization_id FROM publication_quota_reservations" in sql:
                    return Cursor({"authorization_id":authorization_id})
                if "SELECT quota_reservation_id,payload_json FROM publication_authorizations" in sql:
                    return Cursor({"quota_reservation_id":quota_id,"payload_json":{"content_hash":draft_hash,"image_hashes":[image_hash]}})
                if "SELECT 1 FROM image_generation_artifacts" in sql:
                    return Cursor({"present":1})
                if "SELECT draft_hash FROM publication_media_upload_intents" in sql:
                    return Cursor({"draft_hash":draft_hash})
                if "SELECT quota_reservation_id,draft_hash,state,owner_token,fencing_token,lease_expires_at" in sql:
                    return Cursor(None)
                if "INSERT INTO publication_media_upload_intents" in sql:
                    return Cursor(None)
                if "UPDATE publication_media_upload_intents SET state='UPLOAD_IN_FLIGHT'" in sql:
                    return Cursor({"authorization_id":authorization_id})
                raise AssertionError("unexpected SQL: " + sql)
        connection=Connection()
        store=object.__new__(PostgresPublicationStore); store.conn=connection
        store.load_latest_visual_validation=lambda *args: {"status":"PASS","validation_version":"visual-quality-v3"}
        with patch("layer1.authorization_snapshot.verify_authorization_snapshot"):
            claim=store.claim_media_upload_intent(
                authorization_id=authorization_id,quota_reservation_id=quota_id,
                draft_hash=draft_hash,image_hash=image_hash,owner_token="d"*64,
                now="2026-11-28T12:00:00+00:00",lease_seconds=30,
            )
        self.assertEqual(claim["status"],"CLAIMED")
        self.assertEqual(claim["fencing_token"],1)
        self.assertTrue(any("pg_advisory_xact_lock" in sql for sql,_ in connection.statements))
        self.assertTrue(any("INSERT INTO publication_media_upload_intents" in sql for sql,_ in connection.statements))
        started=store.mark_media_upload_started(
            authorization_id=authorization_id,image_hash=image_hash,owner_token="d"*64,
            fencing_token=1,now="2026-11-28T12:00:01+00:00",
        )
        self.assertTrue(started)
        start_sql=next(sql for sql,_ in connection.statements if "UPDATE publication_media_upload_intents SET state='UPLOAD_IN_FLIGHT'" in sql)
        self.assertIn("fencing_token=%s",start_sql)
        self.assertIn("lease_expires_at>%s",start_sql)

    def test_expired_ticket_issued_intent_is_reclaimed_with_new_fence_and_ticket_cleared(self):
        from contextlib import contextmanager
        from datetime import datetime, timezone
        from unittest.mock import patch
        from layer1.publication_postgres import PostgresPublicationStore

        authorization_id = "a" * 64
        draft_hash = "b" * 64
        image_hash = "c" * 64
        quota_id = "quota:expired-ticket"
        row = {
            "quota_reservation_id": quota_id, "draft_hash": draft_hash,
            "state": "TICKET_ISSUED", "owner_token": "d" * 64,
            "fencing_token": 7, "lease_expires_at": datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc),
        }

        class Cursor:
            def __init__(self, value=None): self.value = value
            def fetchone(self): return self.value

        class Connection:
            def __init__(self): self.statements = []
            @contextmanager
            def transaction(self): yield
            def execute(self, sql, params=None):
                self.statements.append((sql, params))
                if "pg_advisory_xact_lock" in sql: return Cursor()
                if "SELECT authorization_id FROM publication_quota_reservations" in sql:
                    return Cursor({"authorization_id": authorization_id})
                if "SELECT quota_reservation_id,payload_json FROM publication_authorizations" in sql:
                    return Cursor({"quota_reservation_id": quota_id, "payload_json": {
                        "content_hash": draft_hash, "image_hashes": [image_hash],
                    }})
                if "SELECT 1 FROM image_generation_artifacts" in sql: return Cursor({"present": 1})
                if "SELECT quota_reservation_id,draft_hash,state,owner_token,fencing_token,lease_expires_at" in sql:
                    return Cursor(row)
                if "UPDATE publication_media_upload_intents SET state='CLAIMED'" in sql:
                    return Cursor({"authorization_id": authorization_id})
                raise AssertionError("unexpected SQL: " + sql)

        connection = Connection()
        store = object.__new__(PostgresPublicationStore)
        store.conn = connection
        store.load_latest_visual_validation = lambda *args: {
            "status": "PASS", "validation_version": "visual-quality-v3",
        }
        with patch("layer1.authorization_snapshot.verify_authorization_snapshot"):
            claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=draft_hash, image_hash=image_hash, owner_token="e" * 64,
                now="2026-11-29T12:02:00+00:00", lease_seconds=60,
            )

        self.assertEqual(claim["status"], "CLAIMED")
        self.assertEqual(claim["fencing_token"], 8)
        reclaim_sql, reclaim_params = next(
            (sql, params) for sql, params in connection.statements
            if "UPDATE publication_media_upload_intents SET state='CLAIMED'" in sql
        )
        self.assertIn("state='TICKET_ISSUED'", reclaim_sql)
        self.assertIn("lease_expires_at<=%s", reclaim_sql)
        self.assertIn("encrypted_ticket=NULL", reclaim_sql)
        self.assertIn("ticket_key_id=NULL", reclaim_sql)
        self.assertIn("ticket_issued_at=NULL", reclaim_sql)
        self.assertIn("e" * 64, reclaim_params)
        self.assertIn(8, reclaim_params)

    def test_active_ticket_issued_intent_is_not_reclaimed(self):
        from contextlib import contextmanager
        from datetime import datetime, timezone
        from unittest.mock import patch
        from layer1.publication_postgres import PostgresPublicationStore

        authorization_id = "a" * 64
        draft_hash = "b" * 64
        image_hash = "c" * 64
        quota_id = "quota:active-ticket"
        row = {
            "quota_reservation_id": quota_id, "draft_hash": draft_hash,
            "state": "TICKET_ISSUED", "owner_token": "d" * 64,
            "fencing_token": 7, "lease_expires_at": datetime(2026, 11, 29, 12, 5, tzinfo=timezone.utc),
        }

        class Cursor:
            def __init__(self, value=None): self.value = value
            def fetchone(self): return self.value

        class Connection:
            def __init__(self): self.statements = []
            @contextmanager
            def transaction(self): yield
            def execute(self, sql, params=None):
                self.statements.append((sql, params))
                if "pg_advisory_xact_lock" in sql: return Cursor()
                if "SELECT authorization_id FROM publication_quota_reservations" in sql:
                    return Cursor({"authorization_id": authorization_id})
                if "SELECT quota_reservation_id,payload_json FROM publication_authorizations" in sql:
                    return Cursor({"quota_reservation_id": quota_id, "payload_json": {
                        "content_hash": draft_hash, "image_hashes": [image_hash],
                    }})
                if "SELECT 1 FROM image_generation_artifacts" in sql: return Cursor({"present": 1})
                if "SELECT quota_reservation_id,draft_hash,state,owner_token,fencing_token,lease_expires_at" in sql:
                    return Cursor(row)
                raise AssertionError("unexpected SQL: " + sql)

        connection = Connection()
        store = object.__new__(PostgresPublicationStore)
        store.conn = connection
        store.load_latest_visual_validation = lambda *args: {
            "status": "PASS", "validation_version": "visual-quality-v3",
        }
        with patch("layer1.authorization_snapshot.verify_authorization_snapshot"):
            claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=draft_hash, image_hash=image_hash, owner_token="e" * 64,
                now="2026-11-29T12:02:00+00:00", lease_seconds=60,
            )

        self.assertEqual(claim["status"], "BUSY")
        self.assertEqual(claim["fencing_token"], 7)
        self.assertFalse(any("UPDATE publication_media_upload_intents SET state='CLAIMED'" in sql
                             for sql, _ in connection.statements))

    def test_postgres_acceptance_receipt_binds_attempt_authorization_draft_and_quota(self):
        import hashlib
        import json
        from contextlib import contextmanager
        from dataclasses import asdict, replace
        from layer1.publication_authorization import PublicationAuthorization, _draft_provenance_digest
        from layer1.publication_postgres import PostgresPublicationStore

        content = "exact persisted PostgreSQL draft"
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        now = "2026-11-28T12:00:00+00:00"
        candidate = PublicationAuthorization(
            authorization_id="", symbol="BTC", asset_id="coingecko:bitcoin",
            draft_id="draft:btc:1", research_package_id="research:btc:1",
            editorial_brief_id="brief:btc:1", event_id="event:btc:1",
            approved_claim_ids=("a" * 64,),
            draft_provenance_hash=_draft_provenance_digest(
                "draft:btc:1", "coingecko:bitcoin", content_hash,
                "research:btc:1", "brief:btc:1", ("a" * 64,),
            ),
            content_hash=content_hash, image_hashes=(),
            eligibility_snapshot_at=now, eligibility_max_age_seconds=300,
            event_state="NO_EVENT", evidence_status="VERIFIED",
            text_validation_status="PASS", visual_validation_status="NOT_REQUIRED",
            quota_reservation_id="quota:btc:1", repetition_hard_hours=12,
            duplicate_policy_passed=True, created_at=now,
            expires_at="2026-11-28T12:01:00+00:00",
        )
        material = asdict(candidate)
        material.pop("authorization_id")
        authorization_id = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        authorization = replace(candidate, authorization_id=authorization_id)
        auth_payload = asdict(authorization)

        class FakeConnection:
            def __init__(self):
                self.inserted = None
            @contextmanager
            def transaction(self):
                yield
            def execute(self, query, params=None):
                if "SELECT id,status,coin_symbol,content_hash,remote_post_id,share_link FROM publication_attempts" in query:
                    return FakeCursor({"id": 41, "status": "SUBMITTING", "coin_symbol": "BTC", "content_hash": content_hash, "remote_post_id": None, "share_link": None})
                if "SELECT payload_json,quota_reservation_id,draft_id FROM publication_authorizations" in query:
                    return FakeCursor({"payload_json": auth_payload, "quota_reservation_id": "quota:btc:1", "draft_id": "draft:btc:1"})
                if "SELECT content,asset_id,content_hash,research_package_id,editorial_brief_id,approved_claim_ids_json FROM content_draft_versions" in query:
                    return FakeCursor({"content": content, "asset_id": "coingecko:bitcoin", "content_hash": content_hash, "research_package_id": "research:btc:1", "editorial_brief_id": "brief:btc:1", "approved_claim_ids_json": ["a" * 64]})
                if "SELECT event_id,research_package_id,payload_json FROM editorial_brief_versions" in query:
                    return FakeCursor({"event_id": "event:btc:1", "research_package_id": "research:btc:1", "payload_json": {"approved_claim_ids": ["a" * 64]}})
                if "SELECT reservation_id,status,authorization_id,attempt_id,symbol FROM publication_quota_reservations" in query:
                    return FakeCursor({"reservation_id": "quota:btc:1", "status": "SUBMITTING", "authorization_id": authorization_id, "attempt_id": 41, "symbol": "BTC"})
                if "INSERT INTO publication_acceptance_receipts" in query:
                    self.inserted = params
                    return FakeCursor(None)
                if "SELECT receipt_id,payload_json FROM publication_acceptance_receipts" in query:
                    return FakeCursor({"receipt_id": self.inserted[0], "payload_json": json.loads(self.inserted[-1])})
                raise AssertionError("unexpected SQL: " + query)
        class FakeCursor:
            def __init__(self, row): self.row = row
            def fetchone(self): return self.row

        connection = FakeConnection()
        store = object.__new__(PostgresPublicationStore)
        store.conn = connection
        with patch("layer1.editorial_strategy.editorial_brief_approved_claim_ids", return_value=("a" * 64,)):
            receipt = store.record_provider_acceptance_receipt(
                hashlib.sha256(b"idempotency:btc:1").hexdigest(), authorization_id=authorization_id,
                symbol="BTC", content_hash=content_hash, remote_post_id="remote-btc-1",
                share_link="https://www.binance.com/square/post/remote-btc-1",
                http_status=200, provider_code="000000", observed_at=now,
            )
        self.assertEqual(receipt["attempt_id"], 41)
        self.assertEqual(receipt["authorization_id"], authorization_id)
        self.assertEqual(receipt["remote_post_id"], "remote-btc-1")
        self.assertEqual(receipt["provider_code"], "000000")

    def test_postgres_receipt_recovery_rebuilds_post_and_finalizes_attempt_and_quota(self):
        import hashlib
        import json
        from contextlib import contextmanager
        from dataclasses import asdict, replace
        from datetime import datetime, timezone
        from layer1.publication_authorization import PublicationAuthorization, _draft_provenance_digest
        from layer1.publication_postgres import PostgresPublicationStore

        content = "exact persisted PostgreSQL recovery draft"
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        observed_at = "2026-11-28T12:00:00+00:00"
        idempotency_key = hashlib.sha256(b"pg-recovery-key").hexdigest()
        candidate = PublicationAuthorization(
            authorization_id="", symbol="BTC", asset_id="coingecko:bitcoin",
            draft_id="draft:btc:recovery", research_package_id="research:btc:recovery",
            editorial_brief_id="brief:btc:recovery", event_id="event:btc:recovery",
            approved_claim_ids=("a" * 64,),
            draft_provenance_hash=_draft_provenance_digest(
                "draft:btc:recovery", "coingecko:bitcoin", content_hash,
                "research:btc:recovery", "brief:btc:recovery", ("a" * 64,),
            ),
            content_hash=content_hash, image_hashes=(),
            eligibility_snapshot_at=observed_at, eligibility_max_age_seconds=300,
            event_state="NO_EVENT", evidence_status="VERIFIED",
            text_validation_status="PASS", visual_validation_status="NOT_REQUIRED",
            quota_reservation_id="quota:btc:recovery", repetition_hard_hours=12,
            duplicate_policy_passed=True, created_at=observed_at,
            expires_at="2026-11-28T12:01:00+00:00",
        )
        material = asdict(candidate); material.pop("authorization_id")
        authorization_id = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        authorization = replace(candidate, authorization_id=authorization_id)
        auth_payload = asdict(authorization)
        receipt_payload = {
            "idempotency_key": idempotency_key, "attempt_id": 41,
            "authorization_id": authorization_id, "symbol": "BTC",
            "content_hash": content_hash, "remote_post_id": "pg-recovery-post",
            "share_link": "https://www.binance.com/square/post/pg-recovery-post",
            "http_status": 200, "provider_code": "000000", "observed_at": observed_at,
        }
        receipt_id = hashlib.sha256(json.dumps(receipt_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        class FakeCursor:
            def __init__(self, row=None, rows=None): self.row, self.rows = row, rows or []
            def fetchone(self): return self.row
            def fetchall(self): return self.rows
        class FakeConnection:
            def __init__(self): self.statements=[]
            @contextmanager
            def transaction(self): yield
            def execute(self, query, params=None):
                self.statements.append(query)
                if "SELECT * FROM publication_acceptance_receipts" in query:
                    return FakeCursor({
                        "receipt_id": receipt_id, "attempt_id": 41,
                        "authorization_id": authorization_id, "symbol": "BTC",
                        "content_hash": content_hash, "remote_post_id": "pg-recovery-post",
                        "share_link": receipt_payload["share_link"], "http_status": 200,
                        "provider_code": "000000", "observed_at": datetime.fromisoformat(observed_at),
                        "payload_json": receipt_payload,
                    })
                if "SELECT * FROM publication_attempts" in query:
                    return FakeCursor({"id": 41, "idempotency_key": idempotency_key,
                        "status": "PUBLICATION_UNKNOWN", "coin_symbol": "BTC",
                        "content_hash": content_hash, "remote_post_id": None, "share_link": None})
                if "SELECT payload_json,draft_id,quota_reservation_id FROM publication_authorizations" in query:
                    return FakeCursor({"payload_json": auth_payload, "draft_id": "draft:btc:recovery",
                        "quota_reservation_id": "quota:btc:recovery"})
                if "SELECT content,asset_id,content_hash,research_package_id,editorial_brief_id,approved_claim_ids_json FROM content_draft_versions" in query:
                    return FakeCursor({"content": content, "asset_id": "coingecko:bitcoin",
                        "content_hash": content_hash, "research_package_id": "research:btc:recovery",
                        "editorial_brief_id": "brief:btc:recovery", "approved_claim_ids_json": ["a" * 64]})
                if "SELECT event_id,research_package_id,payload_json FROM editorial_brief_versions" in query:
                    return FakeCursor({"event_id": "event:btc:recovery", "research_package_id": "research:btc:recovery",
                        "payload_json": {"approved_claim_ids": ["a" * 64]}})
                if "SELECT reservation_id,status,authorization_id,attempt_id,symbol FROM publication_quota_reservations" in query:
                    return FakeCursor({"reservation_id": "quota:btc:recovery", "status": "PUBLICATION_UNKNOWN",
                        "authorization_id": authorization_id, "attempt_id": 41, "symbol": "BTC"})
                if "SELECT id,content,coin_symbol,metadata FROM posts" in query:
                    return FakeCursor(rows=[])
                if "INSERT INTO posts" in query:
                    return FakeCursor({"id": 99})
                if "UPDATE publication_attempts SET status='PUBLISHED_CONFIRMED'" in query:
                    return FakeCursor({"id": 41})
                if "UPDATE publication_quota_reservations SET status='PUBLISHED_CONFIRMED'" in query:
                    return FakeCursor({"reservation_id": "quota:btc:recovery"})
                raise AssertionError("unexpected SQL: " + query)

        connection = FakeConnection()
        store = object.__new__(PostgresPublicationStore); store.conn = connection
        with patch("layer1.editorial_strategy.editorial_brief_approved_claim_ids", return_value=("a" * 64,)):
            result = store.recover_publication_from_receipt(attempt_id=41)
        self.assertEqual(result["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(result["post_id"], 99)
        self.assertEqual(result["receipt_id"], receipt_id)
        self.assertTrue(any("UPDATE publication_attempts SET status='PUBLISHED_CONFIRMED'" in sql for sql in connection.statements))
        self.assertTrue(any("UPDATE publication_quota_reservations SET status='PUBLISHED_CONFIRMED'" in sql for sql in connection.statements))

    def test_publication_acceptance_receipt_migration_binds_exact_attempt_and_authorization(self):
        path = (Path(__file__).resolve().parents[1] / "layer1" / "migrations"
                / "publication_postgresql" / "0007_publication_acceptance_receipts.sql")
        source = path.read_text(encoding="utf-8").upper()
        self.assertIn("CREATE TABLE IF NOT EXISTS PUBLICATION_ACCEPTANCE_RECEIPTS", source)
        self.assertIn("ATTEMPT_ID BIGINT NOT NULL UNIQUE REFERENCES PUBLICATION_ATTEMPTS(ID)", source)
        self.assertIn("AUTHORIZATION_ID TEXT NOT NULL REFERENCES PUBLICATION_AUTHORIZATIONS(AUTHORIZATION_ID)", source)
        self.assertIn("PROVIDER_CODE = '000000'", source)
        self.assertIn("HTTP_STATUS BETWEEN 200 AND 299", source)
        self.assertIn("REMOTE_POST_ID TEXT NOT NULL UNIQUE", source)
        self.assertIn("PAYLOAD_JSON JSONB NOT NULL", source)
        self.assertNotRegex(source, r"DROP\s+(TABLE|COLUMN|INDEX)")
        self.assertNotIn("DELETE FROM", source)
        self.assertNotIn("TRUNCATE", source)

    def test_validation_chronology_migration_is_additive_and_preserves_legacy_ambiguity(self):
        path = (Path(__file__).resolve().parents[1] / "layer1" / "migrations"
                / "publication_postgresql" / "0005_validation_chronology.sql")
        source = path.read_text(encoding="utf-8")
        self.assertIn("ADD COLUMN IF NOT EXISTS validation_sequence BIGINT", source)
        self.assertIn("SET DEFAULT nextval('content_draft_validation_sequence_seq')", source)
        self.assertIn("SET DEFAULT nextval('visual_validation_sequence_seq')", source)
        self.assertIn("WHERE validation_sequence IS NOT NULL", source)
        self.assertNotRegex(source, r"UPDATE\s+(content_draft_validation_results|visual_validation_results)")
        self.assertNotIn("ctid", source.lower())

    def test_migration_is_additive_and_covers_publication_critical_records(self):
        path = Path(__file__).resolve().parents[1] / "layer1" / "migrations" / "publication_postgresql" / "0001_publication_storage.sql"
        sql = path.read_text(encoding="utf-8").upper()
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("TRUNCATE", sql)
        self.assertNotIn("DELETE FROM", sql)
        for table in (
            "LAYER1_EVENT_LIFECYCLE",
            "LAYER1_EVENT_REVISIONS",
            "LAYER1_EVENT_TRANSITIONS",
            "LAYER1_RESEARCH_PACKAGE_VERSIONS",
            "EDITORIAL_BRIEF_VERSIONS",
            "CONTENT_DRAFT_VERSIONS",
            "CONTENT_DRAFT_VALIDATION_RESULTS",
            "VISUAL_VALIDATION_RESULTS",
            "OPPORTUNITY_DECISIONS",
            "PUBLICATION_ATTEMPTS",
            "PUBLICATION_QUOTA_RESERVATIONS",
            "PUBLICATION_AUTHORIZATIONS",
            "PUBLICATION_RECONCILIATION_EVENTS",
        ):
            self.assertIn("CREATE TABLE IF NOT EXISTS " + table, sql)



    def test_additive_run_lease_migration_is_non_destructive(self):
        path = Path(__file__).resolve().parents[1] / "layer1" / "migrations" / "publication_postgresql" / "0003_layer1_run_lease.sql"
        self.assertTrue(path.exists(), "PostgreSQL run lease migration must be present")
        sql = path.read_text(encoding="utf-8").upper()
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("TRUNCATE", sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS LAYER1_RUNS", sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS LAYER1_RUN_LEASE", sql)

    def test_non_string_states_are_rejected_without_type_errors(self):
        from layer1.publication_postgres import validate_quota_transition, validate_attempt_transition

        self.assertFalse(validate_quota_transition(None, "RESERVED"))
        self.assertFalse(validate_quota_transition("RESERVED", None))
        self.assertFalse(validate_attempt_transition([], "SUBMITTING"))
        self.assertFalse(validate_attempt_transition("SUBMITTING", []))

    def test_store_requires_an_explicit_dsn_and_has_no_environment_fallback(self):
        from layer1.publication_postgres import PostgresPublicationStore

        with self.assertRaisesRegex(ValueError, "explicit PostgreSQL DSN"):
            PostgresPublicationStore("")


class MediaReceiptIntentBindingTests(unittest.TestCase):
    def test_media_receipt_cannot_be_persisted_without_a_fenced_upload_intent(self):
        from contextlib import contextmanager
        from layer1.publication_postgres import PostgresPublicationStore

        authorization_id = "a" * 64
        quota_id = "quota:receipt-without-intent"
        draft_hash = "b" * 64
        image_hash = "c" * 64
        image_url = "https://bin.bnbstatic.com/media/receipt.png"

        class Cursor:
            def __init__(self, row=None): self.row = row
            def fetchone(self): return self.row

        class Connection:
            def __init__(self): self.statements = []; self.rolled_back = False; self.inserted = None
            @contextmanager
            def transaction(self):
                try:
                    yield
                except Exception:
                    self.rolled_back = True
                    raise
            def execute(self, sql, params=None):
                self.statements.append((sql, params))
                if "pg_advisory_xact_lock" in sql:
                    return Cursor()
                if "SELECT quota_reservation_id,payload_json FROM publication_authorizations" in sql:
                    return Cursor({"quota_reservation_id": quota_id,
                                   "payload_json": {"content_hash": draft_hash, "image_hashes": [image_hash]}})
                if "SELECT 1 FROM image_generation_artifacts" in sql:
                    return Cursor({"present": 1})
                if "INSERT INTO publication_media_upload_receipts" in sql:
                    self.inserted = params
                    return Cursor({"receipt_id": params[0]})
                if "SELECT receipt_id,quota_reservation_id,draft_hash,image_url,uploaded_at FROM publication_media_upload_receipts" in sql:
                    return Cursor({"receipt_id": self.inserted[0],
                                   "quota_reservation_id": self.inserted[2], "draft_hash": self.inserted[3],
                                   "image_url": self.inserted[5], "uploaded_at": self.inserted[6]})
                if "SELECT state,owner_token,fencing_token FROM publication_media_upload_intents" in sql:
                    return Cursor(None)
                raise AssertionError("unexpected SQL: " + sql)

        connection = Connection()
        store = object.__new__(PostgresPublicationStore)
        store.conn = connection
        store.load_latest_visual_validation = lambda *_: {
            "status": "PASS", "validation_version": "visual-quality-v3",
        }
        with self.assertRaisesRegex(ValueError, "persisted upload intent"):
            store.save_media_upload_receipt(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=draft_hash, image_hash=image_hash, image_url=image_url,
                intent_owner_token="d" * 64, fencing_token=1,
            )
        self.assertTrue(connection.rolled_back)

if __name__ == "__main__":
    unittest.main()

import hashlib
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier


_TEST_PUBLICATION_DSN = os.environ.get("TEST_POSTGRES_DSN")


@unittest.skipUnless(_TEST_PUBLICATION_DSN, "TEST_POSTGRES_DSN is not configured")
class PublicationPostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.postgres_test_support import validate_postgres_test_target
        validate_postgres_test_target(
            _TEST_PUBLICATION_DSN, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip()
        )
        from layer1.publication_postgres import apply_publication_postgres_migrations
        apply_publication_postgres_migrations(_TEST_PUBLICATION_DSN)

    def setUp(self):
        from layer1.publication_postgres import PostgresPublicationStore
        self.store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
        self.attempt_ids = []
        self.reservation_ids = []
        self.analytics_ids = []

    def tearDown(self):
        with self.store.conn.transaction():
            if self.analytics_ids:
                self.store.conn.execute(
                    "DELETE FROM post_analytics WHERE id = ANY(%s)",
                    (self.analytics_ids,),
                )
            if self.attempt_ids:
                self.store.conn.execute(
                    "DELETE FROM publication_reconciliation_events WHERE attempt_id = ANY(%s)",
                    (self.attempt_ids,),
                )
            if self.reservation_ids:
                self.store.conn.execute(
                    "DELETE FROM publication_quota_reservations WHERE reservation_id = ANY(%s)",
                    (self.reservation_ids,),
                )
            if self.attempt_ids:
                self.store.conn.execute(
                    "DELETE FROM publication_attempts WHERE id = ANY(%s)",
                    (self.attempt_ids,),
                )
        self.store.close()

    def test_media_upload_backlog_monitor_executes_on_migrated_schema_in_read_only_session(self):
        import psycopg
        from psycopg.rows import dict_row
        from layer1.media_ticket_monitoring import monitor_media_upload_backlog

        conn = psycopg.connect(
            _TEST_PUBLICATION_DSN,
            connect_timeout=15,
            options="-c default_transaction_read_only=on",
            row_factory=dict_row,
            application_name="binance_media_monitoring_integration_test",
        )
        try:
            mode = conn.execute("SHOW default_transaction_read_only").fetchone()
            self.assertEqual(mode["default_transaction_read_only"], "on")
            metrics = monitor_media_upload_backlog(conn)
        finally:
            conn.close()

        self.assertEqual(
            set(metrics["state_counts"]),
            {"CLAIMED", "TICKET_ISSUED", "UPLOAD_IN_FLIGHT", "COMPLETED", "FAILED"},
        )
        self.assertGreaterEqual(metrics["pending_count"], 0)
        self.assertGreaterEqual(metrics["failed_count"], 0)
        self.assertGreaterEqual(metrics["expired_lease_count"], 0)
        self.assertGreaterEqual(metrics["unacknowledged_upload_count"], 0)

    def test_closed_connection_fails_closed_and_new_store_recovers_durable_quota(self):
        """A closed DB session cannot be reused; a new store sees committed quota."""
        from datetime import datetime, timezone
        import psycopg
        from layer1.publication_postgres import PostgresPublicationStore

        timestamp = datetime(2098, 6, 15, 12, 0, tzinfo=timezone.utc)
        reservation_id = self.store.reserve_daily_quota(
            symbol="RECOVERY", daily_limit=5, now=timestamp.isoformat(),
        )
        self.assertIsNotNone(reservation_id)
        self.reservation_ids.append(reservation_id)

        # Model a lost client connection deterministically. The managed test DB
        # rejected pg_terminate_backend for this session, so this does not claim
        # a server-side failover or backend-kill drill.
        self.store.conn.close()
        with self.assertRaises(psycopg.OperationalError):
            self.store.conn.execute("SELECT 1")

        self.store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
        recovered = self.store.conn.execute(
            "SELECT status, symbol FROM publication_quota_reservations WHERE reservation_id=%s",
            (reservation_id,),
        ).fetchone()
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["status"], "RESERVED")
        self.assertEqual(recovered["symbol"], "RECOVERY")

    def test_daily_quota_does_not_hide_unmirrored_reservations_behind_legacy_analytics(self):
        from datetime import datetime, timezone

        timestamp = datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc)
        for index in range(7):
            row = self.store.conn.execute(
                "INSERT INTO post_analytics (coin_symbol,created_at,remote_post_id) "
                "VALUES (%s,%s,NULL) RETURNING id",
                (f"LEGACY{index}", timestamp),
            ).fetchone()
            self.analytics_ids.append(row["id"])

        first = self.store.reserve_daily_quota(
            symbol="BTC", daily_limit=8, now=timestamp.isoformat(),
        )
        self.assertIsNotNone(first)
        self.reservation_ids.append(first)
        second = self.store.reserve_daily_quota(
            symbol="ETH", daily_limit=8, now=timestamp.isoformat(),
        )
        self.assertIsNone(second, "7 legacy analytics + 1 active reservation must exhaust an 8-post quota")

    def test_postgres_run_lease_serializes_competing_connections(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from layer1.foundation import AgentConfig, ConfigurationOrchestrator
        from layer1.publication_postgres import PostgresPublicationStore
        from layer1.publication_runtime import PostgresRunLease
        barrier = Barrier(2)
        contexts = [
            ConfigurationOrchestrator(AgentConfig(database_path="postgres-runtime-race.db")).create_context({"worker": i})
            for i in range(2)
        ]
        def contender(context):
            store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
            lease = PostgresRunLease(store)
            try:
                barrier.wait(timeout=10)
                lease.acquire(context)
                return ("ACQUIRED", context.run_id)
            except RuntimeError as exc:
                if "lease already held" not in str(exc):
                    raise
                return ("BLOCKED", context.run_id)
            finally:
                if lease.run_id:
                    lease.finish("INTERRUPTED", {"cleanup": True})
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(contender, contexts))
        self.assertEqual(sorted(result[0] for result in results), ["ACQUIRED", "BLOCKED"])
        self.assertIsNone(self.store.inspect_active_run_lease())
        run_ids = [context.run_id for context in contexts]
        with self.store.conn.transaction():
            self.store.conn.execute("DELETE FROM layer1_run_lease WHERE run_id = ANY(%s)", (run_ids,))
            self.store.conn.execute("DELETE FROM layer1_runs WHERE run_id = ANY(%s)", (run_ids,))

    def test_postgres_run_lease_requires_explicit_operator_recovery_after_crash(self):
        from layer1.foundation import AgentConfig, ConfigurationOrchestrator
        from layer1.publication_runtime import PostgresRunLease

        context = ConfigurationOrchestrator(
            AgentConfig(database_path="postgres-runtime-recovery.db"),
        ).create_context({"case": "operator-crash-recovery"})
        owner = PostgresRunLease(self.store)
        observer = PostgresRunLease(self.store)
        try:
            owner.acquire(context)
            with self.assertRaisesRegex(ValueError, "process termination confirmation"):
                observer.recover_interrupted(
                    context.run_id, process_termination_confirmed=False,
                    evidence="scheduler job verified terminated", recovered_by="integration-operator",
                )
            with self.assertRaisesRegex(ValueError, "expected run ID"):
                observer.recover_interrupted(
                    "wrong-run-id", process_termination_confirmed=True,
                    evidence="scheduler job verified terminated", recovered_by="integration-operator",
                )
            self.assertTrue(observer.recover_interrupted(
                context.run_id, process_termination_confirmed=True,
                evidence="scheduler job verified terminated", recovered_by="integration-operator",
            ))
            self.assertIsNone(observer.inspect_active())
            row = self.store.conn.execute(
                "SELECT status,summary_json FROM layer1_runs WHERE run_id=%s",
                (context.run_id,),
            ).fetchone()
            self.assertEqual(row["status"], "INTERRUPTED")
            self.assertEqual(
                row["summary_json"]["operator_recovery"]["recovered_by"],
                "integration-operator",
            )
        finally:
            with self.store.conn.transaction():
                self.store.conn.execute(
                    "DELETE FROM layer1_run_lease WHERE run_id=%s", (context.run_id,),
                )
                self.store.conn.execute(
                    "DELETE FROM layer1_runs WHERE run_id=%s", (context.run_id,),
                )

    def test_postgres_run_lease_crash_recovery_survives_fresh_process(self):
        import subprocess
        import sys
        import tempfile
        import time
        from pathlib import Path

        # A worker process acquires the lease and then remains alive. The test
        # kills that OS process rather than gracefully closing its DB adapter.
        worker_code = "\n".join((
            "import os, sys, time",
            "from pathlib import Path",
            "from layer1.foundation import AgentConfig, ConfigurationOrchestrator",
            "from layer1.publication_postgres import PostgresPublicationStore",
            "from layer1.publication_runtime import PostgresRunLease",
            "store = PostgresPublicationStore(os.environ['TEST_POSTGRES_DSN'])",
            "context = ConfigurationOrchestrator(AgentConfig(database_path='killed-worker.db')).create_context({'case': 'os-killed-run-owner'})",
            "lease = PostgresRunLease(store)",
            "lease.acquire(context)",
            "Path(sys.argv[1]).write_text(context.run_id)",
            "while True: time.sleep(60)",
        ))
        with tempfile.TemporaryDirectory(prefix="binance-run-lease-kill-") as ready_dir:
            ready_file = Path(ready_dir) / "worker-ready"
            worker = subprocess.Popen(
                [sys.executable, "-c", worker_code, str(ready_file)],
                cwd=str(Path(__file__).resolve().parents[1]),
                env=os.environ.copy(), stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True,
            )
            try:
                deadline = time.monotonic() + 30
                while not ready_file.exists() and worker.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not ready_file.exists():
                    error = worker.stderr.read() if worker.poll() is not None else "worker readiness timed out"
                    self.fail("lease-owning worker failed before readiness: " + error)
                run_id = ready_file.read_text().strip()
                self.assertTrue(run_id)
                worker.kill()
                worker.wait(timeout=10)
                self.assertNotEqual(worker.returncode, 0, "lease-owning worker was expected to be killed")
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=10)
                if worker.stderr:
                    worker.stderr.close()

        child = "\n".join((
            "import os, sys",
            "from layer1.foundation import AgentConfig, ConfigurationOrchestrator",
            "from layer1.publication_postgres import PostgresPublicationStore",
            "from layer1.publication_runtime import PostgresRunLease",
            "run_id = sys.argv[1]",
            "store = PostgresPublicationStore(os.environ['TEST_POSTGRES_DSN'])",
            "try:",
            "    lease = PostgresRunLease(store)",
            "    active = lease.inspect_active()",
            "    assert active and active['run_id'] == run_id and active['status'] == 'RUNNING'",
            "    context = ConfigurationOrchestrator(AgentConfig(database_path='recovery-child.db')).create_context({'case': 'overlap'})",
            "    try:",
            "        lease.acquire(context)",
            "    except RuntimeError as exc:",
            "        assert 'lease already held' in str(exc)",
            "    else:",
            "        raise AssertionError('fresh process bypassed the active run lease')",
            "    assert lease.recover_interrupted(run_id, process_termination_confirmed=True, evidence='isolated test confirmed lease owner process was SIGKILLed', recovered_by='fresh-process-test-operator')",
            "    assert lease.inspect_active() is None",
            "    row = store.conn.execute('SELECT status,summary_json FROM layer1_runs WHERE run_id=%s', (run_id,)).fetchone()",
            "    assert row['status'] == 'INTERRUPTED'",
            "    assert row['summary_json']['operator_recovery']['recovered_by'] == 'fresh-process-test-operator'",
            "finally:",
            "    store.close()",
        ))
        try:
            result = subprocess.run(
                [sys.executable, "-c", child, run_id],
                cwd=str(Path(__file__).resolve().parents[1]),
                env=os.environ.copy(), capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(self.store.inspect_active_run_lease())
            row = self.store.conn.execute(
                "SELECT status,summary_json FROM layer1_runs WHERE run_id=%s", (run_id,),
            ).fetchone()
            self.assertEqual(row["status"], "INTERRUPTED")
            self.assertEqual(
                row["summary_json"]["operator_recovery"]["recovered_by"],
                "fresh-process-test-operator",
            )
        finally:
            with self.store.conn.transaction():
                self.store.conn.execute("DELETE FROM layer1_run_lease WHERE run_id=%s", (run_id,))
                self.store.conn.execute("DELETE FROM layer1_runs WHERE run_id=%s", (run_id,))

    def test_postgres_open_transaction_is_rolled_back_after_worker_process_kill(self):
        import json
        import subprocess
        import sys
        import tempfile
        import time
        import uuid
        from pathlib import Path

        suffix = uuid.uuid4().hex
        uncommitted_run_id = "test-open-tx-uncommitted:" + suffix
        committed_run_id = "test-open-tx-committed:" + suffix
        config_hash = "a" * 64
        worker = None
        self.store.conn.execute(
            "INSERT INTO layer1_runs (run_id,started_at,finished_at,status,config_hash,summary_json) "
            "VALUES (%s,now(),now(),'SUCCEEDED',%s,%s::jsonb)",
            (committed_run_id, config_hash, json.dumps({"case": "committed-control"})),
        )
        worker_code = "\n".join((
            "import json, os, sys, time",
            "from pathlib import Path",
            "import psycopg",
            "dsn = os.environ['TEST_POSTGRES_DSN']",
            "run_id, ready = sys.argv[1], Path(sys.argv[2])",
            "conn = psycopg.connect(dsn, autocommit=True)",
            "backend_pid = conn.execute('SELECT pg_backend_pid()').fetchone()[0]",
            "with conn.transaction():",
            "    conn.execute(\"INSERT INTO layer1_runs (run_id,started_at,status,config_hash,summary_json) VALUES (%s,now(),'RUNNING',%s,%s::jsonb)\", (run_id, 'b'*64, json.dumps({'case':'uncommitted-crash-test'})))",
            "    conn.execute(\"INSERT INTO layer1_run_lease (lease_name,run_id,acquired_at) VALUES ('agent',%s,now())\", (run_id,))",
            "    ready.write_text(json.dumps({'backend_pid': backend_pid}), encoding='utf-8')",
            "    while True: time.sleep(60)",
        ))
        child_code = "\n".join((
            "import json, os, sys, time",
            "import psycopg",
            "backend_pid, missing_run, committed_run = sys.argv[1:]",
            "conn = psycopg.connect(os.environ['TEST_POSTGRES_DSN'], autocommit=True)",
            "try:",
            "    deadline = time.monotonic() + 30",
            "    while time.monotonic() < deadline:",
            "        active = conn.execute('SELECT 1 FROM pg_stat_activity WHERE pid=%s', (int(backend_pid),)).fetchone()",
            "        if active is None: break",
            "        time.sleep(0.1)",
            "    else: raise AssertionError('killed worker PostgreSQL backend remains active')",
            "    run = conn.execute('SELECT run_id FROM layer1_runs WHERE run_id=%s', (missing_run,)).fetchone()",
            "    lease = conn.execute('SELECT run_id FROM layer1_run_lease WHERE run_id=%s', (missing_run,)).fetchone()",
            "    assert run is None, 'uncommitted run row survived process death'",
            "    assert lease is None, 'uncommitted lease row survived process death'",
            "    committed = conn.execute('SELECT status,summary_json FROM layer1_runs WHERE run_id=%s', (committed_run,)).fetchone()",
            "    assert committed is not None and committed[0] == 'SUCCEEDED'",
            "    assert committed[1]['case'] == 'committed-control'",
            "    orphan_leases = conn.execute('SELECT count(*) FROM layer1_run_lease l LEFT JOIN layer1_runs r ON r.run_id=l.run_id WHERE r.run_id IS NULL').fetchone()[0]",
            "    assert orphan_leases == 0, 'orphaned run lease remains after transaction rollback'",
            "finally: conn.close()",
        ))
        try:
            with tempfile.TemporaryDirectory(prefix="binance-open-tx-kill-") as tmp:
                ready_path = Path(tmp) / "worker-ready.json"
                worker = subprocess.Popen(
                    [sys.executable, "-c", worker_code, uncommitted_run_id, str(ready_path)],
                    cwd=str(Path(__file__).resolve().parents[1]),
                    env=os.environ.copy(), stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, text=True,
                )
                deadline = time.monotonic() + 30
                while not ready_path.exists() and worker.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not ready_path.exists():
                    error = worker.stderr.read() if worker.poll() is not None else "worker readiness timed out"
                    self.fail("open-transaction worker failed before readiness: " + error)
                backend_pid = json.loads(ready_path.read_text(encoding="utf-8"))["backend_pid"]
                worker.kill()
                worker.wait(timeout=10)
                self.assertNotEqual(worker.returncode, 0, "open-transaction worker was expected to be killed")
                result = subprocess.run(
                    [sys.executable, "-c", child_code,
                     str(backend_pid), uncommitted_run_id, committed_run_id],
                    cwd=str(Path(__file__).resolve().parents[1]),
                    env=os.environ.copy(), capture_output=True, text=True, timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            if worker is not None and worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)
            if worker is not None and worker.stderr:
                worker.stderr.close()
            with self.store.conn.transaction():
                self.store.conn.execute("DELETE FROM layer1_run_lease WHERE run_id = ANY(%s)", ([uncommitted_run_id, committed_run_id],))
                self.store.conn.execute("DELETE FROM layer1_runs WHERE run_id = ANY(%s)", ([uncommitted_run_id, committed_run_id],))

    def test_postgres_run_lease_is_durable_and_fences_overlapping_runs(self):
        from layer1.foundation import AgentConfig, ConfigurationOrchestrator
        from layer1.publication_runtime import PostgresRunLease
        config = AgentConfig(database_path="postgres-runtime-lease-test.db")
        first_context = ConfigurationOrchestrator(config).create_context({"case": "first"})
        second_context = ConfigurationOrchestrator(config).create_context({"case": "second"})
        first = PostgresRunLease(self.store)
        second = PostgresRunLease(self.store)
        try:
            first.acquire(first_context)
            active = second.inspect_active()
            self.assertEqual(active["run_id"], first_context.run_id)
            self.assertEqual(active["status"], "RUNNING")
            with self.assertRaisesRegex(RuntimeError, "lease already held"):
                second.acquire(second_context)
            first.finish("SUCCEEDED", {"integration": "run-lease"})
            self.assertIsNone(second.inspect_active())
            row = self.store.conn.execute(
                "SELECT status,summary_json FROM layer1_runs WHERE run_id=%s",
                (first_context.run_id,),
            ).fetchone()
            self.assertEqual(row["status"], "SUCCEEDED")
            self.assertEqual(row["summary_json"]["integration"], "run-lease")
        finally:
            if first.run_id:
                first.finish("INTERRUPTED", {"cleanup": True})
            with self.store.conn.transaction():
                self.store.conn.execute("DELETE FROM layer1_run_lease WHERE run_id = ANY(%s)",
                                        ([first_context.run_id, second_context.run_id],))
                self.store.conn.execute("DELETE FROM layer1_runs WHERE run_id = ANY(%s)",
                                        ([first_context.run_id, second_context.run_id],))

    @staticmethod
    def _hash(label):
        return hashlib.sha256(label.encode("utf-8")).hexdigest()

    def _new_attempt(self, symbol="TEST"):
        key = "test-publication:" + uuid.uuid4().hex
        content_hash = self._hash(key)
        self.assertIsNone(self.store.begin_attempt(key, symbol, content_hash))
        row = self.store.conn.execute(
            "SELECT id FROM publication_attempts WHERE idempotency_key=%s", (key,)
        ).fetchone()
        self.attempt_ids.append(row["id"])
        return key, row["id"], content_hash

    def test_confirmed_publication_requires_and_preserves_remote_identity(self):
        key, attempt_id, _ = self._new_attempt("IDENTITY")
        with self.assertRaisesRegex(ValueError, "requires a remote post ID"):
            self.store.finish_attempt(key, "PUBLISHED_CONFIRMED")
        self.assertEqual(self.store.get_attempt(attempt_id)["status"], "SUBMITTING")

        remote_id = "verified-post-" + uuid.uuid4().hex
        share_link = "https://www.binance.com/square/post/" + remote_id
        self.store.finish_attempt(
            key, "PUBLISHED_CONFIRMED", post_id=remote_id, share_link=share_link,
        )
        with self.assertRaisesRegex(ValueError, "conflicts with the ID"):
            self.store.finish_attempt(
                key, "PUBLISHED_CONFIRMED", post_id="replacement-post-id",
            )
        with self.assertRaisesRegex(ValueError, "conflicts with the link"):
            self.store.finish_attempt(
                key, "PUBLISHED_CONFIRMED", post_id=remote_id,
                share_link="https://www.binance.com/square/post/different-post",
            )
        stored = self.store.get_attempt(attempt_id)
        self.assertEqual(stored["remote_post_id"], remote_id)
        self.assertEqual(stored["share_link"], share_link)

    def test_idempotency_key_is_bound_to_exact_symbol_and_content_hash(self):
        key, _, content_hash = self._new_attempt()
        existing = self.store.begin_attempt(key, "TEST", content_hash)
        self.assertIsInstance(existing, dict)
        with self.assertRaisesRegex(ValueError, "different publication content"):
            self.store.begin_attempt(key, "TEST", self._hash("different"))

    def test_same_symbol_competing_workers_cannot_create_two_pending_attempts(self):
        barrier = Barrier(2)
        symbol = "RACE" + uuid.uuid4().hex[:8].upper()

        def worker(index):
            from layer1.publication_postgres import PostgresPublicationStore
            store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
            key = f"race:{symbol}:{index}"
            try:
                barrier.wait()
                return store.begin_attempt(key, symbol, self._hash(key))
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, (1, 2)))
        rows = self.store.conn.execute(
            "SELECT id FROM publication_attempts WHERE coin_symbol=%s "
            "AND status IN ('SUBMITTING','PUBLICATION_UNKNOWN')",
            (symbol,),
        ).fetchall()
        self.attempt_ids.extend(row["id"] for row in rows)
        self.assertEqual(len(rows), 1)
        self.assertEqual(sum(result is None for result in results), 1)
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)

    def test_concurrent_daily_quota_reservations_obey_one_limit(self):
        barrier = Barrier(2)
        from datetime import date, timedelta
        timestamp = (date(2099, 1, 1) + timedelta(days=uuid.uuid4().int % 3000)).isoformat() + "T12:00:00+00:00"
        symbol = "Q" + uuid.uuid4().hex[:9].upper()

        def worker():
            from layer1.publication_postgres import PostgresPublicationStore
            store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
            try:
                barrier.wait()
                return store.reserve_daily_quota(symbol=symbol, daily_limit=1, now=timestamp)
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            reservations = list(pool.map(lambda _: worker(), range(2)))
        self.reservation_ids.extend(value for value in reservations if value)
        self.assertEqual(sum(value is not None for value in reservations), 1)

    def test_crash_left_submitting_attempt_can_be_reconciled_without_retry(self):
        key, attempt_id, _ = self._new_attempt("CRASH")
        from datetime import date, timedelta
        future_time = (date(2099, 1, 1) + timedelta(days=uuid.uuid4().int % 3000)).isoformat() + "T12:00:00+00:00"
        reservation = self.store.reserve_daily_quota(
            symbol="CRASH", daily_limit=1, now=future_time,
        )
        self.assertIsNotNone(reservation)
        self.reservation_ids.append(reservation)
        self.store.bind_attempt(reservation, attempt_id)
        self.store.mark_quota_status(reservation, "SUBMITTING")

        # Simulate process death while the durable attempt is still SUBMITTING.
        self.store.close()
        from layer1.publication_postgres import PostgresPublicationStore
        self.store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
        recovered = next(row for row in self.store.list_pending_attempts() if row["id"] == attempt_id)
        self.assertEqual(recovered["status"], "SUBMITTING")
        duplicate = self.store.begin_attempt(key, "CRASH", self._hash(key))
        self.assertEqual(duplicate["id"], attempt_id)
        self.assertEqual(duplicate["status"], "SUBMITTING")

        self.store.reconcile_attempt(
            attempt_id=attempt_id, new_status="FAILED_CONFIRMED",
            reconciled_by="integration-test", evidence="isolated test evidence: remote absence verified",
            note="crash recovery; operator verified no remote post exists",
        )
        attempt = self.store.conn.execute(
            "SELECT status FROM publication_attempts WHERE id=%s", (attempt_id,)
        ).fetchone()
        quota = self.store.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=%s", (reservation,)
        ).fetchone()
        audit = self.store.conn.execute(
            "SELECT prior_status,new_status FROM publication_reconciliation_events WHERE attempt_id=%s",
            (attempt_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "FAILED_CONFIRMED")
        self.assertEqual(quota["status"], "FAILED_CONFIRMED")
        self.assertEqual((audit["prior_status"], audit["new_status"]),
                         ("SUBMITTING", "FAILED_CONFIRMED"))

    def test_unknown_publication_attempt_and_quota_reconcile_in_fresh_process(self):
        import subprocess
        import sys
        from pathlib import Path
        from datetime import date, timedelta
        from layer1.publication_postgres import PostgresPublicationStore

        key, attempt_id, content_hash = self._new_attempt("PROCESSRECOVERY")
        future_time = (date(2099, 1, 1) + timedelta(days=uuid.uuid4().int % 3000)).isoformat() + "T12:00:00+00:00"
        reservation = self.store.reserve_daily_quota(
            symbol="PROCESSRECOVERY", daily_limit=1, now=future_time,
        )
        self.assertIsNotNone(reservation)
        self.reservation_ids.append(reservation)
        self.store.bind_attempt(reservation, attempt_id)
        self.store.mark_quota_status(reservation, "SUBMITTING")
        self.store.finish_attempt(key, "PUBLICATION_UNKNOWN", error="simulated process interruption")
        self.store.mark_quota_status(reservation, "PUBLICATION_UNKNOWN")
        self.store.close()

        remote_id = "process-recovery-" + uuid.uuid4().hex
        share_link = "https://www.binance.com/square/post/" + remote_id
        child = "\n".join((
            "import os, sys",
            "from layer1.publication_postgres import PostgresPublicationStore",
            "dsn = os.environ['TEST_POSTGRES_DSN']",
            "attempt_id, reservation, key, symbol, content_hash, remote_id, share_link = sys.argv[1:]",
            "attempt_id = int(attempt_id)",
            "store = PostgresPublicationStore(dsn)",
            "try:",
            "    attempt = store.get_attempt(attempt_id)",
            "    assert attempt['status'] == 'PUBLICATION_UNKNOWN'",
            "    pending = [item for item in store.list_pending_attempts() if item['id'] == attempt_id]",
            "    assert len(pending) == 1",
            "    duplicate = store.begin_attempt(key, symbol, content_hash)",
            "    assert duplicate['id'] == attempt_id and duplicate['status'] == 'PUBLICATION_UNKNOWN'",
            "    quota = store.conn.execute('SELECT status,attempt_id FROM publication_quota_reservations WHERE reservation_id=%s', (reservation,)).fetchone()",
            "    assert quota['status'] == 'PUBLICATION_UNKNOWN' and quota['attempt_id'] == attempt_id",
            "    store.reconcile_attempt(attempt_id=attempt_id, new_status='PUBLISHED_CONFIRMED', reconciled_by='fresh-process-test-operator', evidence='isolated test fixture confirms synthetic remote identity', note='fresh-process unknown-outcome reconciliation', remote_post_id=remote_id, share_link=share_link)",
            "    attempt = store.get_attempt(attempt_id)",
            "    quota = store.conn.execute('SELECT status FROM publication_quota_reservations WHERE reservation_id=%s', (reservation,)).fetchone()",
            "    audit = store.conn.execute('SELECT COUNT(*) AS n FROM publication_reconciliation_events WHERE attempt_id=%s', (attempt_id,)).fetchone()",
            "    assert attempt['status'] == 'PUBLISHED_CONFIRMED' and attempt['remote_post_id'] == remote_id and attempt['share_link'] == share_link",
            "    assert quota['status'] == 'PUBLISHED_CONFIRMED' and audit['n'] == 1",
            "finally:",
            "    store.close()",
        ))
        try:
            result = subprocess.run(
                [sys.executable, "-c", child, str(attempt_id), reservation, key,
                 "PROCESSRECOVERY", content_hash, remote_id, share_link],
                cwd=str(Path(__file__).resolve().parents[1]),
                env=os.environ.copy(), capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            self.store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)

        attempt = self.store.get_attempt(attempt_id)
        quota = self.store.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=%s",
            (reservation,),
        ).fetchone()
        audit = self.store.conn.execute(
            "SELECT COUNT(*) AS n FROM publication_reconciliation_events WHERE attempt_id=%s",
            (attempt_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(attempt["remote_post_id"], remote_id)
        self.assertEqual(quota["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(audit["n"], 1)

    def test_reconciliation_rejects_conflicting_known_remote_id_without_mutation(self):
        _, attempt_id, _ = self._new_attempt("CONFLICT")
        existing_id = "already-known-" + uuid.uuid4().hex
        self.store.conn.execute(
            "UPDATE publication_attempts SET remote_post_id=%s WHERE id=%s",
            (existing_id, attempt_id),
        )
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.store.reconcile_attempt(
                attempt_id=attempt_id, new_status="PUBLISHED_CONFIRMED",
                reconciled_by="integration-test", evidence="test evidence",
                note="attempt conflicting remote ID", remote_post_id="different-remote-id",
            )
        with self.assertRaisesRegex(ValueError, "remote post ID is already recorded"):
            self.store.reconcile_attempt(
                attempt_id=attempt_id, new_status="FAILED_CONFIRMED",
                reconciled_by="integration-test", evidence="test evidence",
                note="attempt contradictory failure confirmation",
            )
        attempt = self.store.get_attempt(attempt_id)
        self.assertEqual(attempt["status"], "SUBMITTING")
        self.assertEqual(attempt["remote_post_id"], existing_id)
        audit = self.store.conn.execute(
            "SELECT COUNT(*) AS n FROM publication_reconciliation_events WHERE attempt_id=%s",
            (attempt_id,),
        ).fetchone()
        self.assertEqual(audit["n"], 0)

    def test_unknown_attempt_reconciliation_updates_attempt_quota_and_audit_atomically(self):
        key, attempt_id, _ = self._new_attempt("RECON")
        from datetime import date, timedelta
        future_time = (date(2099, 1, 1) + timedelta(days=uuid.uuid4().int % 3000)).isoformat() + "T12:00:00+00:00"
        reservation = self.store.reserve_daily_quota(
            symbol="RECON", daily_limit=1, now=future_time,
        )
        self.assertIsNotNone(reservation)
        self.reservation_ids.append(reservation)
        self.store.bind_attempt(reservation, attempt_id)
        self.store.mark_quota_status(reservation, "SUBMITTING")
        self.store.finish_attempt(key, "PUBLICATION_UNKNOWN", error="test timeout")
        self.store.mark_quota_status(reservation, "PUBLICATION_UNKNOWN")

        # Simulate process death: close the connection and recover using a fresh
        # store instance. The pending record must survive and remain non-retryable.
        self.store.close()
        from layer1.publication_postgres import PostgresPublicationStore
        self.store = PostgresPublicationStore(_TEST_PUBLICATION_DSN)
        pending = self.store.list_pending_attempts()
        recovered = next(row for row in pending if row["id"] == attempt_id)
        self.assertEqual(recovered["status"], "PUBLICATION_UNKNOWN")
        duplicate = self.store.begin_attempt(key, "RECON", self._hash(key))
        self.assertEqual(duplicate["id"], attempt_id)
        self.assertEqual(duplicate["status"], "PUBLICATION_UNKNOWN")

        remote_id = "test-remote-" + uuid.uuid4().hex
        share_link = "https://www.binance.com/square/post/" + remote_id
        self.store.reconcile_attempt(
            attempt_id=attempt_id, new_status="PUBLISHED_CONFIRMED",
            reconciled_by="integration-test", evidence="isolated test evidence",
            note="confirmed by deterministic test fixture", remote_post_id=remote_id,
            share_link=share_link,
        )
        attempt = self.store.get_attempt(attempt_id)
        quota = self.store.conn.execute(
            "SELECT status FROM publication_quota_reservations WHERE reservation_id=%s",
            (reservation,),
        ).fetchone()
        audit = self.store.conn.execute(
            "SELECT COUNT(*) AS n FROM publication_reconciliation_events WHERE attempt_id=%s",
            (attempt_id,),
        ).fetchone()
        self.assertEqual(attempt["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(attempt["remote_post_id"], remote_id)
        self.assertEqual(attempt["share_link"], share_link)
        self.assertEqual(quota["status"], "PUBLISHED_CONFIRMED")
        self.assertEqual(audit["n"], 1)

class PublicationPostgresIdentityTests(unittest.TestCase):
    def test_validation_advisory_lock_scope_separates_text_and_image_pairs(self):
        from layer1.publication_postgres import validation_advisory_lock_key

        draft_hash = "a" * 64
        image_hash = "b" * 64
        self.assertEqual(
            validation_advisory_lock_key(draft_hash, None),
            "publication-validation:" + draft_hash + ":text",
        )
        self.assertEqual(
            validation_advisory_lock_key(draft_hash, image_hash),
            "publication-validation:" + draft_hash + ":" + image_hash,
        )
        self.assertNotEqual(
            validation_advisory_lock_key(draft_hash, None),
            validation_advisory_lock_key(draft_hash, image_hash),
        )

    def test_authorized_submission_guard_holds_event_lock_and_transaction_across_yield(self):
        from layer1.publication_postgres import PostgresPublicationStore
        from unittest.mock import patch

        class Transaction:
            def __init__(self, connection):
                self.connection = connection
            def __enter__(self):
                self.connection.depth += 1
            def __exit__(self, *args):
                self.connection.depth -= 1

        class Cursor:
            def fetchone(self):
                return {"payload_json": {"event_id": "event:guard-test"}}

        class Connection:
            depth = 0
            def __init__(self):
                self.statements = []
            def transaction(self):
                return Transaction(self)
            def execute(self, query, params):
                self.statements.append((query, params))
                return Cursor()

        store = object.__new__(PostgresPublicationStore)
        store.conn = Connection()
        with patch.object(store, "validate_authorized_attempt_before_submit") as validate:
            with store.authorized_submission_guard(
                authorization_id="a" * 64, idempotency_key="test-key",
                symbol="BTC", content_hash="b" * 64,
            ):
                self.assertEqual(store.conn.depth, 1)
                lock_keys = [params[0] for sql, params in store.conn.statements if "pg_advisory_xact_lock" in sql]
                self.assertEqual(lock_keys, ["publication-symbol:BTC", "event-lifecycle:event:guard-test"])
                validate.assert_called_once()
            self.assertEqual(store.conn.depth, 0)

    def test_attempt_completion_requires_remote_identity_and_prevents_terminal_identity_rewrite(self):
        from layer1.publication_postgres import validate_attempt_completion

        with self.assertRaisesRegex(ValueError, "requires a remote post ID"):
            validate_attempt_completion(
                current_status="SUBMITTING", target_status="PUBLISHED_CONFIRMED",
                existing_remote_id="", existing_share_link="", remote_post_id="", share_link="",
            )
        with self.assertRaisesRegex(ValueError, "cannot confirm failure while a remote post ID"):
            validate_attempt_completion(
                current_status="SUBMITTING", target_status="FAILED_CONFIRMED",
                existing_remote_id="", existing_share_link="", remote_post_id="unexpected-id", share_link="",
            )
        with self.assertRaisesRegex(ValueError, "conflicts with the ID"):
            validate_attempt_completion(
                current_status="PUBLISHED_CONFIRMED", target_status="PUBLISHED_CONFIRMED",
                existing_remote_id="original-id", existing_share_link="", remote_post_id="replacement-id", share_link="",
            )
        with self.assertRaisesRegex(ValueError, "conflicts with the link"):
            validate_attempt_completion(
                current_status="PUBLISHED_CONFIRMED", target_status="PUBLISHED_CONFIRMED",
                existing_remote_id="original-id", existing_share_link="https://www.binance.com/square/post/original-id",
                remote_post_id="original-id", share_link="https://www.binance.com/square/post/other-id",
            )
        self.assertTrue(validate_attempt_completion(
            current_status="SUBMITTING", target_status="PUBLISHED_CONFIRMED",
            existing_remote_id="", existing_share_link="", remote_post_id="post-123", share_link="",
        ))
        self.assertTrue(validate_attempt_completion(
            current_status="PUBLISHED_CONFIRMED", target_status="PUBLISHED_CONFIRMED",
            existing_remote_id="post-123", existing_share_link="", remote_post_id="post-123", share_link="",
        ))
        with self.assertRaisesRegex(ValueError, "conflicts with the ID"):
            validate_attempt_completion(
                current_status="PUBLICATION_UNKNOWN", target_status="PUBLICATION_UNKNOWN",
                existing_remote_id="accepted-id", existing_share_link="", remote_post_id="different-id", share_link="",
            )
        with self.assertRaisesRegex(ValueError, "share link must be an HTTPS Binance Square"):
            validate_attempt_completion(
                current_status="SUBMITTING", target_status="PUBLICATION_UNKNOWN",
                existing_remote_id="", existing_share_link="", remote_post_id="accepted-id",
                share_link="https://evil.example/square/post/accepted-id",
            )
        self.assertTrue(validate_attempt_completion(
            current_status="SUBMITTING", target_status="PUBLICATION_UNKNOWN",
            existing_remote_id="", existing_share_link="", remote_post_id="accepted-id",
            share_link="https://www.binance.com/square/post/accepted-id",
        ))

    def test_existing_idempotency_key_cannot_be_rebound_to_other_content(self):
        from layer1.publication_postgres import validate_attempt_identity

        existing = {"coin_symbol": "BTC", "content_hash": "a" * 64}
        self.assertTrue(validate_attempt_identity(existing, "btc", "a" * 64))
        with self.assertRaisesRegex(ValueError, "different publication content"):
            validate_attempt_identity(existing, "BTC", "b" * 64)
        with self.assertRaisesRegex(ValueError, "different publication content"):
            validate_attempt_identity(existing, "ETH", "a" * 64)


class PublicationPostgresResearchPackageTests(unittest.TestCase):
    def test_research_package_requires_valid_identity_and_timezone_cutoff(self):
        from layer1.publication_postgres import validate_research_package_input

        with self.assertRaisesRegex(ValueError, "research_key"):
            validate_research_package_input("", "a" * 64, "2026-01-01T00:00:00Z", {})
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            validate_research_package_input("asset:BTC", "bad", "2026-01-01T00:00:00Z", {})
        with self.assertRaisesRegex(ValueError, "timezone"):
            validate_research_package_input("asset:BTC", "a" * 64, "2026-01-01T00:00:00", {})
        with self.assertRaisesRegex(ValueError, "payload"):
            validate_research_package_input("asset:BTC", "a" * 64, "2026-01-01T00:00:00Z", [])

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_research_package_versions_are_append_only_and_idempotent(self):
        import hashlib
        import json
        import os
        import uuid
        from psycopg.conninfo import conninfo_to_dict
        from tests.postgres_test_support import validate_postgres_test_target
        from layer1.publication_postgres import PostgresPublicationStore

        dsn = os.environ["TEST_POSTGRES_DSN"]
        allowed_host = os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip()
        info = conninfo_to_dict(dsn)
        self.assertEqual(info.get("host"), allowed_host)
        self.assertEqual(info.get("dbname") or info.get("database"), "binance_onchain_test")
        validate_postgres_test_target(dsn, allowed_host)
        store = PostgresPublicationStore(dsn)
        key = "test-research:" + uuid.uuid4().hex
        payload1 = {"asset_id": "coingecko:bitcoin", "symbol": "BTC", "facts": ["verified"]}
        payload2 = {"asset_id": "coingecko:bitcoin", "symbol": "BTC", "facts": ["verified", "second"]}
        hash1 = hashlib.sha256(json.dumps(payload1, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        hash2 = hashlib.sha256(json.dumps(payload2, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            first = store.save_research_package(research_key=key, package_hash=hash1, cutoff_at="2026-11-15T00:00:00Z", payload=payload1)
            from psycopg.types.json import Jsonb
            tampered_payload = {"asset_id": "coingecko:bitcoin", "symbol": "BTC", "facts": ["tampered"]}
            store.conn.execute(
                "UPDATE layer1_research_package_versions SET payload_json=%s WHERE research_key=%s AND package_hash=%s",
                (Jsonb(tampered_payload), key, hash1),
            )
            with self.assertRaisesRegex(ValueError, "package hash"):
                store.load_latest_research_package(key)
            store.conn.execute(
                "UPDATE layer1_research_package_versions SET payload_json=%s WHERE research_key=%s AND package_hash=%s",
                (Jsonb(payload1), key, hash1),
            )
            replay = store.save_research_package(research_key=key, package_hash=hash1, cutoff_at="2026-11-15T00:00:00Z", payload=payload1)
            second = store.save_research_package(research_key=key, package_hash=hash2, cutoff_at="2026-11-15T01:00:00Z", payload=payload2)
            self.assertEqual(first["package_id"], replay["package_id"])
            self.assertEqual(first["version"], replay["version"])
            self.assertEqual((first["version"], second["version"]), (1, 2))
            self.assertEqual(store.load_latest_research_package(key)["payload"], payload2)
            with self.assertRaisesRegex(ValueError, "package hash"):
                store.save_research_package(research_key=key, package_hash=hash1, cutoff_at="2026-11-15T00:00:00Z", payload={"tampered": True})
        finally:
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (key,))
            store.close()


    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_research_editorial_draft_validation_image_and_opportunity_survive_fresh_process(self):
        import hashlib
        import json
        import os
        import subprocess
        import sys
        import uuid
        from pathlib import Path
        from layer1.opportunity import OpportunityDecision, _decision_digest
        from layer1.publication_postgres import PostgresPublicationStore

        dsn = os.environ["TEST_POSTGRES_DSN"]
        store = PostgresPublicationStore(dsn)
        suffix = uuid.uuid4().hex
        research_key = "test-process-recovery-research:" + suffix
        event_id = "test-process-recovery-event:" + suffix
        angle_id = "fresh-process-angle"
        research_payload = {"asset_id": "coingecko:bitcoin", "symbol": "BTC", "facts": ["persisted"]}
        research_hash = hashlib.sha256(json.dumps(research_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        brief_payload = {"headline": "Fresh process persistence", "claims": ["claim-1"]}
        brief_hash = hashlib.sha256(json.dumps(brief_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        content = "BTC market update backed by persisted evidence " + suffix
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        image_hash = hashlib.sha256(("image:" + suffix).encode()).hexdigest()
        prompt_hash = hashlib.sha256(("prompt:" + suffix).encode()).hexdigest()
        source_hash = hashlib.sha256(("source:" + suffix).encode()).hexdigest()
        decision_snapshot = json.dumps({"policy": {"version": "process-test-v1"}, "inputs": {"quality": 0.91}}, sort_keys=True, separators=(",", ":"))
        reasons = ("PROCESS_RESTART_TEST",)
        decision_id = _decision_digest(state="DEFER", score=None, reasons=reasons, policy_version="process-test-v1", input_snapshot_json=decision_snapshot)
        artifact_metadata = {
            "provider": "cloudflare_workers_ai", "model": "@cf/black-forest-labs/flux-2-klein-4b",
            "generated_at": "2026-11-18T00:00:00Z", "prompt_hash": prompt_hash,
            "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
            "source_image_hash": source_hash, "final_image_hash": image_hash,
            "draft_hash": content_hash, "asset_id": "coingecko:bitcoin", "symbol": "BTC",
            "dimensions": [1024, 1024], "request_id": "process-recovery-" + suffix,
        }
        try:
            research = store.save_research_package(research_key=research_key, package_hash=research_hash, cutoff_at="2026-11-18T00:00:00Z", payload=research_payload)
            brief = store.save_editorial_brief(event_id=event_id, angle_id=angle_id, research_package_id=research["package_id"], brief_hash=brief_hash, payload=brief_payload)
            draft = store.save_draft(content, asset_id="coingecko:bitcoin", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=["a" * 64])
            text_validation_id = store.save_text_validation(draft_hash=content_hash, status="PASS", reasons=["PROCESS_RESTART_TEST"], validation_version="content-verification-v2-claim-attribution", verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(content, reasons=("PROCESS_RESTART_TEST",), asset_id="coingecko:bitcoin", symbol="BTC"))
            visual_validation_id = store.save_visual_validation(draft_hash=content_hash, image_hash=image_hash, status="PASS", reasons=["legible"], validation_version="process-visual-v1")
            artifact_id = store.save_image_artifact(artifact_metadata, image_path="/tmp/fresh-process-image-fixture.png")
            decision = OpportunityDecision("DEFER", None, reasons, "process-test-v1", decision_id, decision_snapshot)
            store.save_opportunity_decision(research["package_id"], decision)
            draft_key = draft.draft_key
            store.close()

            child = "\n".join((
                "import os, sys",
                "from layer1.publication_postgres import PostgresPublicationStore",
                "store = PostgresPublicationStore(os.environ['TEST_POSTGRES_DSN'])",
                "research_key, event_id, angle_id, draft_key, content_hash, image_hash, decision_id, package_id, brief_id, draft_id, text_id, visual_id, artifact_id = sys.argv[1:]",
                "try:",
                "    research = store.load_latest_research_package(research_key)",
                "    brief = store.load_latest_editorial_brief(event_id, angle_id)",
                "    draft = store.load_latest_draft(draft_key)",
                "    text = store.load_latest_text_validation(content_hash)",
                "    visual = store.load_latest_visual_validation(content_hash, image_hash)",
                "    artifact = store.load_image_artifact(content_hash, image_hash)",
                "    decision = store.load_opportunity_decision(decision_id)",
                "    assert research and research['package_id'] == package_id and research['payload']['facts'] == ['persisted']",
                "    assert brief and brief['brief_id'] == brief_id and brief['payload']['headline'] == 'Fresh process persistence'",
                "    assert draft and draft['draft_id'] == draft_id and draft['content_hash'] == content_hash",
                "    assert text and text['validation_id'] == text_id and text['status'] == 'PASS'",
                "    assert visual and visual['validation_id'] == visual_id and visual['status'] == 'PASS'",
                "    assert artifact and artifact['artifact_id'] == artifact_id and artifact['metadata']['final_image_hash'] == image_hash",
                "    assert decision and decision['decision_id'] == decision_id and decision['research_package_id'] == package_id",
                "finally:",
                "    store.close()",
            ))
            result = subprocess.run(
                [sys.executable, "-c", child, research_key, event_id, angle_id, draft_key,
                 content_hash, image_hash, decision_id, research["package_id"], brief["brief_id"],
                 draft.draft_id, text_validation_id, visual_validation_id, artifact_id],
                cwd=str(Path(__file__).resolve().parents[1]), env=os.environ.copy(),
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            if store.conn.closed:
                store = PostgresPublicationStore(dsn)
            with store.conn.transaction():
                store.conn.execute("DELETE FROM content_draft_validation_results WHERE draft_hash=%s", (content_hash,))
                store.conn.execute("DELETE FROM visual_validation_results WHERE draft_hash=%s AND image_hash=%s", (content_hash, image_hash))
                store.conn.execute("DELETE FROM image_generation_artifacts WHERE draft_hash=%s AND image_hash=%s", (content_hash, image_hash))
                store.conn.execute("DELETE FROM opportunity_decisions WHERE research_package_id IN (SELECT package_id FROM layer1_research_package_versions WHERE research_key=%s)", (research_key,))
                store.conn.execute("DELETE FROM content_draft_versions WHERE editorial_brief_id IN (SELECT brief_id FROM editorial_brief_versions WHERE event_id=%s AND angle_id=%s)", (event_id, angle_id))
                store.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s AND angle_id=%s", (event_id, angle_id))
                store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()


class PublicationPostgresEditorialBriefTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_editorial_brief_is_versioned_idempotent_and_research_bound(self):
        import hashlib
        import json
        import os
        import uuid
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        research_key = "test-editorial-research:" + uuid.uuid4().hex
        event_id = "test-event:" + uuid.uuid4().hex
        angle_id = "test-angle"
        research_payload = {"symbol": "BTC", "source": "test-fixture"}
        research_hash = hashlib.sha256(json.dumps(research_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        brief_payload = {"headline": "Test angle", "claims": ["claim-1"]}
        brief_hash = hashlib.sha256(json.dumps(brief_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            research = store.save_research_package(research_key=research_key, package_hash=research_hash, cutoff_at="2026-11-15T00:00:00Z", payload=research_payload)
            first = store.save_editorial_brief(event_id=event_id, angle_id=angle_id, research_package_id=research["package_id"], brief_hash=brief_hash, payload=brief_payload)
            from psycopg.types.json import Jsonb
            tampered_brief = {"headline": "Tampered headline", "claims": ["claim-1"]}
            store.conn.execute(
                "UPDATE editorial_brief_versions SET payload_json=%s WHERE event_id=%s AND angle_id=%s AND brief_hash=%s",
                (Jsonb(tampered_brief), event_id, angle_id, brief_hash),
            )
            with self.assertRaisesRegex(ValueError, "brief hash"):
                store.load_latest_editorial_brief(event_id, angle_id)
            store.conn.execute(
                "UPDATE editorial_brief_versions SET payload_json=%s WHERE event_id=%s AND angle_id=%s AND brief_hash=%s",
                (Jsonb(brief_payload), event_id, angle_id, brief_hash),
            )
            replay = store.save_editorial_brief(event_id=event_id, angle_id=angle_id, research_package_id=research["package_id"], brief_hash=brief_hash, payload=brief_payload)
            self.assertEqual(first["brief_id"], replay["brief_id"])
            self.assertEqual(first["version"], 1)
            self.assertEqual(store.load_latest_editorial_brief(event_id, angle_id)["payload"], brief_payload)
            with self.assertRaisesRegex(ValueError, "brief hash"):
                store.save_editorial_brief(event_id=event_id, angle_id=angle_id, research_package_id=research["package_id"], brief_hash=brief_hash, payload={"tampered": True})
        finally:
            store.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s AND angle_id=%s", (event_id, angle_id))
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()


class PublicationPostgresDraftTests(unittest.TestCase):
    def test_draft_input_requires_canonical_asset_and_sha256_claim_ids(self):
        from layer1.publication_postgres import validate_draft_input

        with self.assertRaisesRegex(ValueError, "canonical asset"):
            validate_draft_input("content", "BTC", "research:1", "brief:1", ["a"*64])
        with self.assertRaisesRegex(ValueError, "SHA-256 claim IDs"):
            validate_draft_input("content", "coingecko:btc", "research:1", "brief:1", ["claim-id"])

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_draft_versions_are_append_only_idempotent_and_fk_bound(self):
        import hashlib, json, os, uuid
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        research_key = "test-draft-research:" + uuid.uuid4().hex
        event_id = "test-draft-event:" + uuid.uuid4().hex
        payload = {"symbol":"BTC", "source":"draft-test"}
        research_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            research = store.save_research_package(research_key=research_key, package_hash=research_hash, cutoff_at="2026-11-15T00:00:00Z", payload=payload)
            brief_payload = {"angle":"test"}
            brief_hash = hashlib.sha256(json.dumps(brief_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            brief = store.save_editorial_brief(event_id=event_id, angle_id="angle", research_package_id=research["package_id"], brief_hash=brief_hash, payload=brief_payload)
            claims = ["a"*64, "b"*64]
            first = store.save_draft("BTC market update", asset_id="coingecko:btc", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=claims)
            replay = store.save_draft("BTC market update", asset_id="coingecko:btc", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=claims)
            second = store.save_draft("BTC market update revised", asset_id="coingecko:btc", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=claims)
            self.assertEqual(first.draft_id, replay.draft_id)
            self.assertEqual((first.version, second.version), (1, 2))
            self.assertEqual(store.load_latest_draft(first.draft_key)["content"], "BTC market update revised")
            with self.assertRaisesRegex(ValueError, "immutable"):
                store.save_draft("BTC market update", asset_id="coingecko:btc", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=["c"*64])
        finally:
            store.conn.execute("DELETE FROM content_draft_versions WHERE editorial_brief_id IN (SELECT brief_id FROM editorial_brief_versions WHERE event_id=%s)", (event_id,))
            store.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_concurrent_draft_versions_are_serialized_without_lost_versions(self):
        import hashlib, json, os, uuid
        from concurrent.futures import ThreadPoolExecutor
        from layer1.publication_postgres import PostgresPublicationStore

        dsn = os.environ["TEST_POSTGRES_DSN"]
        research_key = "test-draft-race-research:" + uuid.uuid4().hex
        event_id = "test-draft-race-event:" + uuid.uuid4().hex
        payload = {"symbol": "BTC", "source": "draft-race-test"}
        research_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        stores = []
        cleanup = PostgresPublicationStore(dsn)
        try:
            research = cleanup.save_research_package(research_key=research_key, package_hash=research_hash, cutoff_at="2026-11-15T00:00:00Z", payload=payload)
            brief_payload = {"angle": "race"}
            brief_hash = hashlib.sha256(json.dumps(brief_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            brief = cleanup.save_editorial_brief(event_id=event_id, angle_id="angle", research_package_id=research["package_id"], brief_hash=brief_hash, payload=brief_payload)

            def save(content):
                store = PostgresPublicationStore(dsn)
                stores.append(store)
                return store.save_draft(content, asset_id="coingecko:btc", research_package_id=research["package_id"], editorial_brief_id=brief["brief_id"], approved_claim_ids=["d" * 64])

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(save, ("draft concurrent A", "draft concurrent B")))
            self.assertEqual(sorted(item.version for item in results), [1, 2])
            self.assertEqual(len({item.draft_id for item in results}), 2)
            latest = cleanup.load_latest_draft(results[0].draft_key)
            self.assertEqual(latest["version"], 2)
            self.assertIn(latest["content"], {"draft concurrent A", "draft concurrent B"})
        finally:
            for store in stores:
                store.close()
            cleanup.conn.execute("DELETE FROM content_draft_versions WHERE editorial_brief_id IN (SELECT brief_id FROM editorial_brief_versions WHERE event_id=%s)", (event_id,))
            cleanup.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s", (event_id,))
            cleanup.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            cleanup.close()

    def test_postgres_text_validation_store_rejects_caller_asserted_pass_before_database_access(self):
        from layer1.publication_postgres import PostgresPublicationStore
        store = object.__new__(PostgresPublicationStore)
        with self.assertRaisesRegex(ValueError, "verifier-issued content result"):
            store.save_text_validation(
                draft_hash="a" * 64, status="PASS", reasons=(),
                validation_version="caller-forged-v1",
            )

    def test_postgres_text_validation_rejects_claim_ids_that_differ_from_persisted_draft(self):
        from layer1.publication_postgres import PostgresPublicationStore
        from tests.evidence_fixtures import verifier_issued_content_result

        class Cursor:
            def fetchall(self):
                return [{"approved_claim_ids_json": ["a" * 64, "b" * 64]}]

        class Connection:
            def execute(self, query, params):
                self.query = query
                self.params = params
                return Cursor()

        store = object.__new__(PostgresPublicationStore)
        store.conn = Connection()
        content = "PostgreSQL claim provenance fixture"
        result = verifier_issued_content_result(content)
        with self.assertRaisesRegex(ValueError, "approved claim IDs do not match persisted draft"):
            store.save_text_validation(
                draft_hash=result.draft_hash, status="PASS", reasons=(),
                validation_version=result.validation_version, verification_result=result,
            )

    def test_validation_input_normalization_and_hashing(self):
        from layer1.publication_postgres import validate_validation_input

        text = validate_validation_input("a" * 64, None, "PASS", [" clear ", "clear"], "text-v1")
        self.assertEqual(text["reasons"], ["clear"])
        self.assertEqual(len(text["validation_id"]), 64)
        visual = validate_validation_input("a" * 64, "b" * 64, "NEEDS_REVISION", [], "visual-v1")
        self.assertEqual(visual["image_hash"], "b" * 64)
        for args in (("bad", None, "PASS", [], "v1"), ("a"*64, None, "UNKNOWN", [], "v1"), ("a"*64, None, "PASS", "reason", "v1"), ("a"*64, None, "PASS", [""], "v1")):
            with self.assertRaises(ValueError):
                validate_validation_input(*args)

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_text_and_visual_validation_are_idempotent_and_queryable(self):
        import os
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        import hashlib
        import json
        import uuid
        from layer1.editorial_strategy import editorial_brief_payload_hash
        validation_content = "PostgreSQL validation fixture"
        draft_hash, image_hash = hashlib.sha256(validation_content.encode()).hexdigest(), "f" * 64
        suffix = uuid.uuid4().hex
        research_key = "test-validation:" + suffix
        event_id = "event:validation:" + suffix
        research_payload = {"asset_id": "coingecko:bitcoin", "symbol": "BTC", "facts": ["verified"]}
        research_hash = hashlib.sha256(json.dumps(research_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            research = store.save_research_package(
                research_key=research_key, package_hash=research_hash,
                cutoff_at="2026-11-18T00:00:00Z", payload=research_payload,
            )
            brief_payload = {
                "event_id": event_id, "angle_id": "angle:validation",
                "research_package_id": research["package_id"],
                "research_question": "Validate exact claim provenance",
                "format": "MARKET_MOVEMENT_EXPLAINER", "angle": "Use verified claims",
                "audience": "readers", "tone": "cautious", "min_words": 20,
                "max_words": 120, "outline": ["Verified facts"],
                "approved_claim_ids": ["a" * 64], "prohibited_claims": [],
                "uncertainty_notes": [], "status": "READY", "policy_version": "test-v1",
            }
            brief_hash = editorial_brief_payload_hash(brief_payload)
            brief_payload["brief_hash"] = brief_hash
            brief = store.save_editorial_brief(
                event_id=event_id, angle_id="angle:validation",
                research_package_id=research["package_id"], brief_hash=brief_hash,
                payload=brief_payload,
            )
            draft = store.save_draft(
                validation_content, asset_id="coingecko:bitcoin",
                research_package_id=research["package_id"],
                editorial_brief_id=brief["brief_id"], approved_claim_ids=["a" * 64],
            )
            text_id = store.save_text_validation(draft_hash=draft_hash, status="PASS", reasons=["claim-backed"], validation_version="content-verification-v2-claim-attribution", verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(validation_content, reasons=("claim-backed",), asset_id="coingecko:bitcoin", symbol="BTC"))
            self.assertEqual(text_id, store.save_text_validation(draft_hash=draft_hash, status="PASS", reasons=["claim-backed"], validation_version="content-verification-v2-claim-attribution", verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(validation_content, reasons=("claim-backed",), asset_id="coingecko:bitcoin", symbol="BTC")))
            visual_id = store.save_visual_validation(draft_hash=draft_hash, image_hash=image_hash, status="PASS", reasons=["legible"], validation_version="visual-v1")
            self.assertEqual(visual_id, store.save_visual_validation(draft_hash=draft_hash, image_hash=image_hash, status="PASS", reasons=["legible"], validation_version="visual-v1"))
            self.assertEqual(store.load_latest_text_validation(draft_hash)["validation_id"], text_id)
            self.assertEqual(store.load_latest_visual_validation(draft_hash, image_hash)["validation_id"], visual_id)
            visual_created_at = store.conn.execute(
                "SELECT created_at FROM visual_validation_results WHERE validation_id=%s", (visual_id,),
            ).fetchone()["created_at"]
            later_visual_id = "b" * 64
            store.conn.execute(
                "INSERT INTO visual_validation_results "
                "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at) "
                "VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)",
                (later_visual_id, draft_hash, image_hash, "NEEDS_REVISION", '["later revision"]', "visual-v2", visual_created_at),
            )
            self.assertEqual(store.load_latest_visual_validation(draft_hash, image_hash)["status"], "NEEDS_REVISION")
            store.conn.execute("DELETE FROM visual_validation_results WHERE validation_id=%s", (later_visual_id,))
            legacy_hash = "d" * 64
            legacy_time = visual_created_at
            with store.conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO content_draft_validation_results "
                    "(validation_id,draft_hash,status,reasons_json,validation_version,created_at,validation_sequence) "
                    "VALUES (%s,%s,%s,%s::jsonb,%s,%s,NULL)",
                    [
                        ("c" * 64, legacy_hash, "PASS", "[]", "legacy-v1", legacy_time),
                        ("a" * 64, legacy_hash, "REJECT", '["legacy later"]', "legacy-v1", legacy_time),
                    ],
                )
            with self.assertRaisesRegex(ValueError, "chronology is ambiguous for legacy records"):
                store.load_latest_text_validation(legacy_hash)
            store.conn.execute("DELETE FROM content_draft_validation_results WHERE draft_hash=%s", (legacy_hash,))
            revised_id = store.save_text_validation(draft_hash=draft_hash, status="REJECT", reasons=["claim-backed"], validation_version="text-v2")
            self.assertNotEqual(revised_id, text_id)
            self.assertEqual(store.load_latest_text_validation(draft_hash)["status"], "REJECT")
        finally:
            store.conn.execute("DELETE FROM content_draft_validation_results WHERE draft_hash=%s", (draft_hash,))
            store.conn.execute("DELETE FROM visual_validation_results WHERE draft_hash=%s AND image_hash=%s", (draft_hash, image_hash))
            store.conn.execute("DELETE FROM content_draft_versions WHERE content_hash=%s", (draft_hash,))
            store.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()


class PublicationPostgresImageArtifactTests(unittest.TestCase):
    def test_image_artifact_input_rejects_unapproved_provider_and_bad_hashes(self):
        from layer1.publication_postgres import validate_image_artifact_input
        metadata = {
            "provider": "cloudflare_workers_ai", "model": "@cf/black-forest-labs/flux-2-klein-4b",
            "generated_at": "2026-11-15T00:00:00Z", "prompt_hash": "a"*64,
            "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
            "source_image_hash": "b"*64, "final_image_hash": "c"*64,
            "draft_hash": "d"*64, "asset_id": "coingecko:btc", "symbol": "BTC",
            "dimensions": [1024, 1024],
        }
        self.assertEqual(validate_image_artifact_input(metadata, "/tmp/test.png")["image_hash"], "c"*64)
        invalid = dict(metadata, provider="untrusted-provider")
        with self.assertRaisesRegex(ValueError, "provider/model"):
            validate_image_artifact_input(invalid, "/tmp/test.png")
        invalid = dict(metadata, prompt_hash="bad")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            validate_image_artifact_input(invalid, "/tmp/test.png")

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_image_artifact_persistence_is_idempotent_and_rejects_conflicts(self):
        import os
        from layer1.publication_postgres import PostgresPublicationStore
        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        metadata = {
            "provider": "cloudflare_workers_ai", "model": "@cf/black-forest-labs/flux-2-klein-4b",
            "generated_at": "2026-11-15T00:00:00Z", "prompt_hash": "a"*64,
            "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
            "source_image_hash": "b"*64, "final_image_hash": "c"*64,
            "draft_hash": "d"*64, "asset_id": "coingecko:btc", "symbol": "BTC",
            "dimensions": [1024, 1024], "request_id": "fixture-image-request",
        }
        try:
            first = store.save_image_artifact(metadata, image_path="/tmp/fixture-image.png")
            replay = store.save_image_artifact(metadata, image_path="/tmp/fixture-image.png")
            self.assertEqual(first, replay)
            self.assertEqual(store.load_image_artifact("d"*64, "c"*64)["artifact_id"], first)
            with self.assertRaisesRegex(ValueError, "immutable"):
                store.save_image_artifact(dict(metadata, request_id="tampered"), image_path="/tmp/fixture-image.png")
        finally:
            store.conn.execute("DELETE FROM image_generation_artifacts WHERE draft_hash=%s AND image_hash=%s", ("d"*64, "c"*64))
            store.close()


class PublicationPostgresOpportunityTests(unittest.TestCase):
    def test_opportunity_decision_input_validation_rejects_bad_identity(self):
        from layer1.publication_postgres import validate_opportunity_decision_input
        with self.assertRaisesRegex(ValueError, "research package"):
            validate_opportunity_decision_input("", None)
        with self.assertRaisesRegex(ValueError, "decision"):
            validate_opportunity_decision_input("package:1", object())

    def test_opportunity_decision_input_validation_rejects_malformed_v2_provenance(self):
        import json
        from layer1.opportunity import OpportunityDecision
        from layer1.publication_postgres import validate_opportunity_decision_input
        malformed = {
            "policy": None,
            "inputs": {
                "schema_version": 2,
                "asset_id": "coingecko:bitcoin",
                "decision_cutoff_at": "2026-11-21T12:00:00Z",
                "factor_assessments": [],
            },
        }
        decision = OpportunityDecision(
            "DEFER", None, ("PROVENANCE_MISSING",), "UNCONFIGURED",
            "a" * 64, json.dumps(malformed),
        )
        with self.assertRaisesRegex(ValueError, "all six factors"):
            validate_opportunity_decision_input("package:1", decision)

    def test_postgres_decision_loader_rejects_stored_digest_mismatch(self):
        from datetime import datetime, timezone
        from decimal import Decimal
        from layer1.opportunity import _decision_digest
        from layer1.publication_postgres import PostgresPublicationStore
        snapshot = {"policy": {"version": "legacy-v1"}, "inputs": {"factor": 0.9}}
        reasons = ["REPLAY_TEST"]
        decision_id = _decision_digest(
            state="DEFER", score=None, reasons=tuple(reasons),
            policy_version="legacy-v1",
            input_snapshot_json='{"inputs":{"factor":0.9},"policy":{"version":"legacy-v1"}}',
        )
        row = {
            "decision_id": decision_id, "research_package_id": "package:1",
            "state": "DEFER", "score": None, "reasons_json": reasons,
            "policy_version": "legacy-v1", "input_snapshot_json": snapshot,
            "created_at": datetime.now(timezone.utc),
        }

        class FakeConnection:
            def execute(self, query, params):
                return self
            def fetchone(self):
                return row

        store = object.__new__(PostgresPublicationStore)
        store.conn = FakeConnection()
        loaded = store.load_opportunity_decision(decision_id)
        self.assertEqual(loaded["decision_id"], decision_id)
        row["input_snapshot_json"] = {
            "policy": {"version": "legacy-v1"}, "inputs": {"factor": 0.8},
        }
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            store.load_opportunity_decision(decision_id)

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_postgres_opportunity_store_rejects_forged_proceed_on_save_and_load(self):
        import hashlib
        import json
        import os
        import uuid
        from layer1.opportunity import OpportunityDecision, _decision_digest
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        suffix = uuid.uuid4().hex
        research_key = "test-forged-proceed:" + suffix
        package_payload = {"asset_id": "coingecko:bitcoin", "fixture": suffix}
        package_hash = hashlib.sha256(
            json.dumps(package_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        snapshot = json.dumps(
            {"policy": None, "inputs": {"schema_version": 1, "fixture": suffix}},
            sort_keys=True, separators=(",", ":"),
        )
        reasons = ("SYNTHETIC_FORGED_PROCEED",)
        decision_id = _decision_digest(
            state="PROCEED", score=99.0, reasons=reasons,
            policy_version="UNCONFIGURED", input_snapshot_json=snapshot,
        )
        forged = OpportunityDecision(
            "PROCEED", 99.0, reasons, "UNCONFIGURED", decision_id, snapshot,
        )
        try:
            package = store.save_research_package(
                research_key=research_key, package_hash=package_hash,
                cutoff_at="2026-12-01T00:00:00Z", payload=package_payload,
            )
            with self.assertRaisesRegex(ValueError, "PROCEED persistence is disabled"):
                store.save_opportunity_decision(package["package_id"], forged)

            # Simulate a legacy/direct-SQL row: the historical schema still
            # admits PROCEED, so every application read path must reject it.
            store.conn.execute(
                "INSERT INTO opportunity_decisions "
                "(decision_id,research_package_id,state,score,reasons_json,policy_version,created_at,input_snapshot_json) "
                "VALUES (%s,%s,'PROCEED',99.0,%s::jsonb,%s,now(),%s::jsonb)",
                (decision_id, package["package_id"], json.dumps(list(reasons)),
                 "UNCONFIGURED", snapshot),
            )
            with self.assertRaisesRegex(ValueError, "PROCEED persistence is disabled"):
                store.load_opportunity_decision(decision_id)
        finally:
            store.conn.execute(
                "DELETE FROM opportunity_decisions WHERE research_package_id IN "
                "(SELECT package_id FROM layer1_research_package_versions WHERE research_key=%s)",
                (research_key,),
            )
            store.conn.execute(
                "DELETE FROM layer1_research_package_versions WHERE research_key=%s",
                (research_key,),
            )
            store.close()

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_versioned_factor_provenance_decision_roundtrips_in_postgres(self):
        import hashlib, json, os, uuid
        from layer1.opportunity import FACTOR_NAMES, OpportunityDecision, _decision_digest
        from layer1.publication_postgres import PostgresPublicationStore
        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        suffix = uuid.uuid4().hex
        research_key = "test-opportunity-v2:" + suffix
        asset_id = "coingecko:bitcoin"
        cutoff = "2026-11-21T12:00:00Z"
        factor_assessments = []
        for name in FACTOR_NAMES:
            factor_assessments.append({
                "factor_name": name, "assessment_status": "READY", "value": 72.5,
                "rubric_version": "fixture-only-unapproved-v1",
                "feature_pipeline_version": "fixture-pipeline-v1",
                "source_contract_version": "fixture-source-v1",
                "subfeatures": [{
                    "feature_key": name + ".fixture", "asset_id": asset_id,
                    "availability": "AVAILABLE", "raw_value": 10.0,
                    "normalized_value": 0.5, "unit": "fixture_unit",
                    "source_refs": ["evidence:" + name], "source_payload_hashes": ["a" * 64],
                    "provider_timestamp": "2026-11-21T11:59:00Z", "event_at": None,
                    "event_time_semantics": None, "published_at": "2026-11-21T11:58:00Z",
                    "updated_at": "2026-11-21T11:59:00Z", "observed_at": "2026-11-21T11:59:30Z",
                    "window_start_at": "2026-11-21T11:00:00Z", "window_end_at": "2026-11-21T11:59:00Z",
                    "transformation_id": "fixture-transform", "transformation_version": "1",
                    "baseline_id": "fixture-baseline", "baseline_version": "1",
                    "source_dependency_group": "fixture-source-family", "quality_flags": [],
                    "missing_reason": None,
                }],
                "reason_codes": [], "evaluated_at": cutoff, "decision_cutoff_at": cutoff,
            })
        snapshot_obj = {"policy": None, "inputs": {
            "schema_version": 2, "asset_id": asset_id,
            "decision_cutoff_at": cutoff, "factor_assessments": factor_assessments,
        }}
        snapshot = json.dumps(snapshot_obj, sort_keys=True, separators=(",", ":"))
        reasons = ("PROVENANCE_SCHEMA_ROUNDTRIP_TEST_ONLY",)
        decision_id = _decision_digest(
            state="DEFER", score=None, reasons=reasons,
            policy_version="UNCONFIGURED", input_snapshot_json=snapshot,
        )
        decision = OpportunityDecision("DEFER", None, reasons, "UNCONFIGURED", decision_id, snapshot)
        payload = {"asset_id": asset_id, "test": suffix}
        package_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            package = store.save_research_package(
                research_key=research_key, package_hash=package_hash,
                cutoff_at=cutoff, payload=payload,
            )
            import copy
            wrong_asset_snapshot = copy.deepcopy(snapshot_obj)
            wrong_asset_snapshot["inputs"]["asset_id"] = "coingecko:ethereum"
            for assessment in wrong_asset_snapshot["inputs"]["factor_assessments"]:
                for subfeature in assessment["subfeatures"]:
                    subfeature["asset_id"] = "coingecko:ethereum"
            wrong_asset_json = json.dumps(wrong_asset_snapshot, sort_keys=True, separators=(",", ":"))
            wrong_asset_id = _decision_digest(
                state="DEFER", score=None, reasons=reasons,
                policy_version="UNCONFIGURED", input_snapshot_json=wrong_asset_json,
            )
            wrong_asset_decision = OpportunityDecision(
                "DEFER", None, reasons, "UNCONFIGURED", wrong_asset_id, wrong_asset_json,
            )
            with self.assertRaisesRegex(ValueError, "asset identity"):
                store.save_opportunity_decision(package["package_id"], wrong_asset_decision)
            store.save_opportunity_decision(package["package_id"], decision)
            loaded = store.load_opportunity_decision(decision_id)
            self.assertEqual(loaded["input_snapshot"], snapshot_obj)
            self.assertEqual(loaded["state"], "DEFER")
        finally:
            store.conn.execute(
                "DELETE FROM opportunity_decisions WHERE research_package_id IN (SELECT package_id FROM layer1_research_package_versions WHERE research_key=%s)",
                (research_key,),
            )
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_opportunity_decision_is_research_bound_idempotent_and_immutable(self):
        import hashlib, json, os, uuid
        from layer1.opportunity import OpportunityDecision, _decision_digest
        from layer1.publication_postgres import PostgresPublicationStore
        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        research_key = "test-opportunity:" + uuid.uuid4().hex
        payload = {"asset_id": "coingecko:bitcoin", "facts": ["verified"]}
        package_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try:
            package = store.save_research_package(research_key=research_key, package_hash=package_hash, cutoff_at="2026-11-15T00:00:00Z", payload=payload)
            snapshot = json.dumps({"policy": {"version": "test-v1"}, "inputs": {"factor": 0.9}}, sort_keys=True, separators=(",", ":"))
            reasons = ("TEST_POLICY",)
            decision_id = _decision_digest(state="DEFER", score=None, reasons=reasons, policy_version="test-v1", input_snapshot_json=snapshot)
            decision = OpportunityDecision("DEFER", None, reasons, "test-v1", decision_id, snapshot)
            first = store.save_opportunity_decision(package["package_id"], decision)
            replay = store.save_opportunity_decision(package["package_id"], decision)
            self.assertEqual(first, replay)
            loaded = store.load_opportunity_decision(decision_id)
            self.assertEqual(loaded["research_package_id"], package["package_id"])
            self.assertEqual(loaded["input_snapshot"], json.loads(snapshot))
            store.conn.execute(
                "UPDATE opportunity_decisions SET input_snapshot_json=jsonb_set(input_snapshot_json,'{inputs,factor}','0.8'::jsonb) WHERE decision_id=%s",
                (decision_id,),
            )
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                store.load_opportunity_decision(decision_id)
            conflicting = OpportunityDecision("DEFER", 90.0, reasons, "test-v1", decision_id, snapshot)
            with self.assertRaisesRegex(ValueError, "digest|immutable"):
                store.save_opportunity_decision(package["package_id"], conflicting)
        finally:
            store.conn.execute("DELETE FROM opportunity_decisions WHERE research_package_id IN (SELECT package_id FROM layer1_research_package_versions WHERE research_key=%s)", (research_key,))
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s", (research_key,))
            store.close()


class PublicationPostgresAuthorizationTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_authorization_is_persisted_only_when_all_exact_provenance_is_present(self):
        import hashlib, json, os, subprocess, sys, uuid
        from datetime import datetime, timedelta, timezone
        from layer1.publication_postgres import PostgresPublicationStore
        from layer1.publication_runtime import PostgresPublicationAuthorizationEngine
        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        suffix = uuid.uuid4().hex
        research_key = "test-auth:" + suffix
        event_id = "test-auth-event:" + suffix
        now = datetime.now(timezone.utc).replace(microsecond=0)
        now_s = now.isoformat()
        symbol = "AUTH" + suffix[:8].upper()
        package_payload = {"asset_id":"coingecko:bitcoin","symbol":"BTC"}
        package_hash = hashlib.sha256(json.dumps(package_payload,sort_keys=True,separators=(",", ":")).encode()).hexdigest()
        from layer1.editorial_strategy import editorial_brief_payload_hash
        brief_payload = {
            "event_id": event_id, "angle_id": "auth-angle",
            "research_package_id": "PENDING_RESEARCH_PACKAGE_ID",
            "research_question": "Explain the verified BTC market context",
            "format": "MARKET_MOVEMENT_EXPLAINER", "angle": "Explain only approved BTC facts",
            "audience": "Binance Square readers", "tone": "analytical and cautious",
            "min_words": 20, "max_words": 120, "outline": ["State verified market facts"],
            "approved_claim_ids": ["e" * 64], "prohibited_claims": [],
            "uncertainty_notes": [], "status": "READY", "policy_version": "test-v1",
            "brief_id": "pending", "version": 0, "brief_hash": "0" * 64,
        }
        content = "BTC market update supported by verified source " + suffix + "."
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        claim_ids = ("e"*64,)
        reservation = None
        fixture_attempt_key = "test-authorized-attempt:" + suffix
        attempt_key = fixture_attempt_key
        extra_reservation = None
        extra_auth_id = None
        extra_attempt_key = None
        extra_validation_ids = []
        extra_visual_validation_ids = []
        extra_image_hash = None
        extra_content_hash = None
        try:
            package = store.save_research_package(research_key=research_key,package_hash=package_hash,cutoff_at=now_s,payload=package_payload)
            brief_payload["research_package_id"] = package["package_id"]
            brief_payload["brief_hash"] = editorial_brief_payload_hash(brief_payload)
            brief_payload["brief_id"] = brief_payload["brief_hash"]
            brief_hash = brief_payload["brief_hash"]
            brief = store.save_editorial_brief(event_id=event_id,angle_id="auth-angle",research_package_id=package["package_id"],brief_hash=brief_hash,payload=brief_payload)
            draft = store.save_draft(content,asset_id="coingecko:bitcoin",research_package_id=package["package_id"],editorial_brief_id=brief["brief_id"],approved_claim_ids=claim_ids)
            store.save_text_validation(draft_hash=content_hash,status="PASS",reasons=[],validation_version="content-verification-v2-claim-attribution",verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(content, asset_id="coingecko:bitcoin", symbol="BTC", approved_claim_ids=claim_ids))
            authorization_engine = PostgresPublicationAuthorizationEngine(store)
            reservation = authorization_engine.reserve_daily_quota(
                symbol=symbol, daily_limit=1, now=now_s,
            )
            self.assertIsNotNone(reservation)

            # A valid verifier-issued PASS for a draft containing a claim that
            # is not in the persisted READY brief must still be rejected by the
            # PostgreSQL authorization boundary.
            disallowed_content = "BTC update includes an unapproved claim " + suffix + "."
            extra_content_hash = hashlib.sha256(disallowed_content.encode()).hexdigest()
            disallowed_claim_ids = ("f" * 64,)
            store.save_draft(
                disallowed_content, asset_id="coingecko:bitcoin",
                research_package_id=package["package_id"],
                editorial_brief_id=brief["brief_id"],
                approved_claim_ids=disallowed_claim_ids,
            )
            store.save_text_validation(
                draft_hash=extra_content_hash, status="PASS", reasons=[],
                validation_version="content-verification-v2-claim-attribution",
                verification_result=__import__("tests.evidence_fixtures", fromlist=["verifier_issued_content_result"]).verifier_issued_content_result(
                    disallowed_content, asset_id="coingecko:bitcoin", symbol="BTC",
                    approved_claim_ids=disallowed_claim_ids,
                ),
            )
            with self.assertRaisesRegex(ValueError, "draft approved claims exceed the persisted editorial brief allowlist"):
                authorization_engine.authorize(
                    symbol=symbol + "X", asset_id="coingecko:bitcoin",
                    content=disallowed_content, image_hashes=[],
                    eligibility_snapshot_at=now_s, eligibility_max_age_seconds=300,
                    event_state="NO_EVENT", evidence_status="VERIFIED",
                    text_validation_status="PASS", visual_validation_status="NOT_REQUIRED",
                    quota_reservation_id=reservation, repetition_hard_hours=12,
                    now=now_s, ttl_seconds=60,
                )

            persisted_pass = store.load_latest_text_validation(content_hash)
            tied_validation_time = store.conn.execute(
                "SELECT created_at FROM content_draft_validation_results WHERE validation_id=%s",
                (persisted_pass["validation_id"],),
            ).fetchone()["created_at"]
            for later_status in ("REJECT", "NEEDS_REVISION"):
                later_id = uuid.uuid4().hex + uuid.uuid4().hex
                store.conn.execute(
                    "INSERT INTO content_draft_validation_results "
                    "(validation_id,draft_hash,status,reasons_json,validation_version,created_at) "
                    "VALUES (%s,%s,%s,%s::jsonb,%s,%s)",
                    (later_id, content_hash, later_status, '["later decision"]', "text-v2", tied_validation_time),
                )
                self.assertEqual(store.load_latest_text_validation(content_hash)["status"], later_status)
                with self.assertRaisesRegex(
                    ValueError,
                    "(latest persisted text validation is no longer PASS|persisted text validation is not PASS)",
                ):
                    authorization_engine.authorize(
                        symbol=symbol, asset_id="coingecko:bitcoin", content=content,
                        image_hashes=[], eligibility_snapshot_at=now_s,
                        eligibility_max_age_seconds=300, event_state="NO_EVENT",
                        evidence_status="VERIFIED", text_validation_status="PASS",
                        visual_validation_status="NOT_REQUIRED",
                        quota_reservation_id=reservation, repetition_hard_hours=12,
                        now=now_s, ttl_seconds=60,
                    )
                store.conn.execute(
                    "DELETE FROM content_draft_validation_results WHERE validation_id=%s",
                    (later_id,),
                )
            auth = authorization_engine.authorize(
                symbol=symbol, asset_id="coingecko:bitcoin", content=content,
                image_hashes=[], eligibility_snapshot_at=now_s,
                eligibility_max_age_seconds=300, event_state="NO_EVENT",
                evidence_status="VERIFIED", text_validation_status="PASS",
                visual_validation_status="NOT_REQUIRED",
                quota_reservation_id=reservation, repetition_hard_hours=12,
                now=now_s, ttl_seconds=60,
            )
            auth_id = auth.authorization_id
            store.conn.execute(
                "INSERT INTO posts(coin_symbol,content,created_at) VALUES (%s,%s,%s)",
                (symbol, "competing post", now - timedelta(hours=1)),
            )
            self.assertIn(
                "RECENT_POST_COOLDOWN",
                authorization_engine.validate_persisted_duplicate_policy(auth),
            )
            store.conn.execute("DELETE FROM posts WHERE coin_symbol=%s", (symbol,))
            self.assertEqual(store.save_publication_authorization(auth), auth_id)
            self.assertEqual(store.load_publication_authorization(auth_id)["draft_id"], draft.draft_id)

            # Verify the immutable authorization survives a genuinely separate
            # process and connection before the mocked publisher consumes it.
            store.close()
            child = "\n".join((
                "import os, sys",
                "from layer1.publication_authorization import PublicationAuthorization",
                "from layer1.publication_postgres import PostgresPublicationStore",
                "auth_id, draft_id, research_id, brief_id, content_hash, quota_id = sys.argv[1:]",
                "store = PostgresPublicationStore(os.environ['TEST_POSTGRES_DSN'])",
                "try:",
                "    payload = store.load_publication_authorization(auth_id)",
                "    assert payload and payload['draft_id'] == draft_id",
                "    authorization = PublicationAuthorization(**payload)",
                "    assert authorization.verify_integrity()",
                "    assert authorization.research_package_id == research_id",
                "    assert authorization.editorial_brief_id == brief_id",
                "    assert authorization.content_hash == content_hash",
                "    assert authorization.quota_reservation_id == quota_id",
                "finally:",
                "    store.close()",
            ))
            try:
                result = subprocess.run(
                    [sys.executable, "-c", child, auth_id, draft.draft_id,
                     package["package_id"], brief["brief_id"], content_hash, reservation],
                    cwd=str(Path(__file__).resolve().parents[1]), env=os.environ.copy(),
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])

            # Exercise the actual publisher against the disposable PostgreSQL ledger;
            # the Binance transport is replaced with a deterministic local response.
            import tempfile
            from dataclasses import replace as dc_replace
            from unittest.mock import patch
            import main

            class MockResponse:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *args): return False
                def read(self, size=-1):
                    body = json.dumps({"code":"000000","data":{"id":"pg-integration-post-1","shareLink":"https://www.binance.com/square/post/pg-integration-post-1"}}).encode()
                    return body if size < 0 else body[:size]

            with tempfile.TemporaryDirectory() as tmp:
                config = dc_replace(main.CONFIG, database_path=str(Path(tmp) / "publisher.sqlite"),
                                    dry_run=False, publisher_enabled=True,
                                    square_api_key="test-key-not-real")
                publisher = main.PostPublisher(config, postgres_store=store)
                # The integration test exercises persistence only; do not create a local post artifact.
                publisher._save_locally = lambda *args, **kwargs: None
                try:
                    with patch("main._open_binance_publish_no_redirect", return_value=MockResponse()) as transport:
                        result = publisher.publish({"symbol":symbol,"asset_id":"coingecko:bitcoin"}, content, authorization=auth, image_hashes=[])
                    self.assertEqual(result.status, "PUBLISHED_CONFIRMED", result.error)
                    self.assertEqual(result.post_id, "pg-integration-post-1")
                    self.assertIsNotNone(result.local_post_id)
                    post_row=store.conn.execute(
                        "SELECT id,coin_symbol,content,metadata FROM posts WHERE id=%s",
                        (result.local_post_id,),
                    ).fetchone()
                    self.assertEqual(post_row["coin_symbol"],symbol)
                    self.assertEqual(post_row["metadata"]["remote_post_id"],"pg-integration-post-1")
                    transport.assert_called_once()
                    attempt_key = publisher._idempotency_key(symbol, content, [])
                    attempt = store.conn.execute("SELECT id,status FROM publication_attempts WHERE idempotency_key=%s",(attempt_key,)).fetchone()
                    quota_state = store.conn.execute("SELECT status,attempt_id,authorization_id FROM publication_quota_reservations WHERE reservation_id=%s",(reservation,)).fetchone()
                    self.assertEqual((attempt["status"],quota_state["status"],quota_state["attempt_id"],quota_state["authorization_id"]),("PUBLISHED_CONFIRMED","PUBLISHED_CONFIRMED",attempt["id"],auth_id))
                    # A second invocation is fenced by the persisted terminal attempt.
                    with patch("main._open_binance_publish_no_redirect") as second_transport:
                        duplicate = publisher.publish({"symbol":symbol,"asset_id":"coingecko:bitcoin"}, content, authorization=auth, image_hashes=[])
                    self.assertEqual(duplicate.status, "DUPLICATE_BLOCKED")
                    second_transport.assert_not_called()
                    self.assertIsNone(publisher.db.conn)
                    self.assertFalse(Path(config.database_path).exists())
                finally:
                    publisher.db.close()

            # Reopen a fresh connection after the publisher lifecycle; close the prior
            # test handle explicitly so the fixture never leaks a connection.
            store.close()
            store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
            authorization_engine = PostgresPublicationAuthorizationEngine(store)

            # Revalidate the durable SUBMITTING attempt against the latest persisted
            # validation, even when the authorization originally captured PASS.
            final_symbol = "FINAL" + suffix[:8].upper()
            # Use a dedicated future quota day so unrelated disposable-DB fixtures
            # cannot exhaust today's shared daily limit.
            final_now = datetime(2099, 12, 30, 12, 0, tzinfo=timezone.utc)
            final_now_s = final_now.isoformat()
            extra_reservation = authorization_engine.reserve_daily_quota(
                symbol=final_symbol, daily_limit=1, now=final_now_s,
            )
            self.assertIsNotNone(extra_reservation)
            extra_image_hash = hashlib.sha256(("final-image:" + suffix).encode()).hexdigest()
            image_metadata = {
                "provider": "cloudflare_workers_ai",
                "model": "@cf/black-forest-labs/flux-2-klein-4b",
                "generated_at": final_now_s,
                "prompt_hash": "a" * 64,
                "generation_parameters": {"width": 1024, "height": 1024, "output_format": "PNG"},
                "source_image_hash": hashlib.sha256(("source-image:" + suffix).encode()).hexdigest(),
                "final_image_hash": extra_image_hash,
                "draft_hash": content_hash,
                "asset_id": "coingecko:bitcoin",
                "symbol": final_symbol,
                "dimensions": [1024, 1024],
                "request_id": "test-final-validation-gate:" + suffix,
            }
            store.save_image_artifact(
                image_metadata, image_path="/tmp/pg-final-validation-gate-" + suffix + ".png",
            )
            store.save_visual_validation(
                draft_hash=content_hash, image_hash=extra_image_hash, status="PASS",
                reasons=[], validation_version="visual-quality-v3",
            )
            visual_pass = store.load_latest_visual_validation(content_hash, extra_image_hash)
            tied_visual_time = visual_pass["created_at"]
            final_auth = authorization_engine.authorize(
                symbol=final_symbol, asset_id="coingecko:bitcoin", content=content,
                image_hashes=[extra_image_hash], eligibility_snapshot_at=final_now_s,
                eligibility_max_age_seconds=300, event_state="NO_EVENT",
                evidence_status="VERIFIED", text_validation_status="PASS",
                visual_validation_status="PASS",
                quota_reservation_id=extra_reservation, repetition_hard_hours=12,
                now=final_now_s, ttl_seconds=60,
            )
            extra_auth_id = final_auth.authorization_id
            store.save_publication_authorization(final_auth)
            extra_attempt_key = "test-final-validation-gate:" + suffix
            self.assertIsNone(store.begin_authorized_attempt(
                authorization_id=extra_auth_id, idempotency_key=extra_attempt_key,
                symbol=final_symbol, content_hash=content_hash,
            ))
            for later_status in ("REJECT", "NEEDS_REVISION"):
                later_id = uuid.uuid4().hex + uuid.uuid4().hex
                extra_validation_ids.append(later_id)
                store.conn.execute(
                    "INSERT INTO content_draft_validation_results "
                    "(validation_id,draft_hash,status,reasons_json,validation_version,created_at) "
                    "VALUES (%s,%s,%s,%s::jsonb,%s,%s)",
                    (later_id, content_hash, later_status, '["final gate regression"]',
                     "text-v2", tied_validation_time),
                )
                with self.assertRaisesRegex(
                    ValueError, "latest persisted text validation is no longer PASS",
                ):
                    store.validate_authorized_attempt_before_submit(
                        authorization_id=extra_auth_id, idempotency_key=extra_attempt_key,
                        symbol=final_symbol, content_hash=content_hash,
                    )
                store.conn.execute(
                    "DELETE FROM content_draft_validation_results WHERE validation_id=%s",
                    (later_id,),
                )
                extra_validation_ids.remove(later_id)
            for later_status in ("REJECT", "NEEDS_REVISION"):
                later_visual_id = uuid.uuid4().hex + uuid.uuid4().hex
                extra_visual_validation_ids.append(later_visual_id)
                store.conn.execute(
                    "INSERT INTO visual_validation_results "
                    "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at) "
                    "VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)",
                    (later_visual_id, content_hash, extra_image_hash, later_status,
                     '["final visual gate regression"]', "visual-quality-v3", tied_visual_time),
                )
                with self.assertRaisesRegex(
                    ValueError, "latest persisted image artifact/visual validation is not publishable",
                ):
                    store.validate_authorized_attempt_before_submit(
                        authorization_id=extra_auth_id, idempotency_key=extra_attempt_key,
                        symbol=final_symbol, content_hash=content_hash,
                    )
                store.conn.execute(
                    "DELETE FROM visual_validation_results WHERE validation_id=%s",
                    (later_visual_id,),
                )
                extra_visual_validation_ids.remove(later_visual_id)
        finally:
            if extra_validation_ids:
                store.conn.execute(
                    "DELETE FROM content_draft_validation_results WHERE validation_id = ANY(%s)",
                    (extra_validation_ids,),
                )
            if extra_auth_id:
                store.conn.execute(
                    "DELETE FROM publication_authorizations WHERE authorization_id=%s",
                    (extra_auth_id,),
                )
            if extra_visual_validation_ids:
                store.conn.execute(
                    "DELETE FROM visual_validation_results WHERE validation_id = ANY(%s)",
                    (extra_visual_validation_ids,),
                )
            if extra_image_hash:
                store.conn.execute(
                    "DELETE FROM visual_validation_results WHERE draft_hash=%s AND image_hash=%s",
                    (content_hash, extra_image_hash),
                )
                store.conn.execute(
                    "DELETE FROM image_generation_artifacts WHERE draft_hash=%s AND image_hash=%s",
                    (content_hash, extra_image_hash),
                )
            if extra_reservation:
                store.conn.execute(
                    "DELETE FROM publication_quota_reservations WHERE reservation_id=%s",
                    (extra_reservation,),
                )
            if extra_attempt_key:
                store.conn.execute(
                    "DELETE FROM publication_attempts WHERE idempotency_key=%s",
                    (extra_attempt_key,),
                )
            store.conn.execute(
                "DELETE FROM publication_acceptance_receipts WHERE attempt_id IN "
                "(SELECT id FROM publication_attempts WHERE idempotency_key = ANY(%s))",
                ([attempt_key, fixture_attempt_key],),
            )
            if reservation:
                store.conn.execute("DELETE FROM publication_authorizations WHERE quota_reservation_id=%s",(reservation,))
                store.conn.execute("DELETE FROM publication_quota_reservations WHERE reservation_id=%s",(reservation,))
            store.conn.execute(
                "DELETE FROM publication_attempts WHERE idempotency_key = ANY(%s)",
                ([attempt_key, fixture_attempt_key],),
            )
            store.conn.execute("DELETE FROM post_analytics WHERE remote_post_id=%s",("pg-integration-post-1",))
            store.conn.execute("DELETE FROM posts WHERE metadata->>'remote_post_id'=%s",("pg-integration-post-1",))
            store.conn.execute("DELETE FROM content_draft_validation_results WHERE draft_hash=%s",(content_hash,))
            if extra_content_hash:
                store.conn.execute("DELETE FROM content_draft_validation_results WHERE draft_hash=%s",(extra_content_hash,))
            store.conn.execute("DELETE FROM content_draft_versions WHERE editorial_brief_id IN (SELECT brief_id FROM editorial_brief_versions WHERE event_id=%s)",(event_id,))
            store.conn.execute("DELETE FROM editorial_brief_versions WHERE event_id=%s",(event_id,))
            store.conn.execute("DELETE FROM layer1_research_package_versions WHERE research_key=%s",(research_key,))
            store.close()


class PublicationPostgresEventLifecycleTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_runtime_event_snapshot_mirror_is_append_only_and_idempotent(self):
        import json
        import os
        import sqlite3
        import uuid
        from tests.postgres_test_support import validate_postgres_test_target
        from layer1.publication_postgres import PostgresPublicationStore, apply_publication_postgres_migrations

        dsn = os.environ["TEST_POSTGRES_DSN"]
        validate_postgres_test_target(dsn, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip())
        apply_publication_postgres_migrations(dsn)
        store = PostgresPublicationStore(dsn)
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        event_id = "runtime-event-mirror:" + uuid.uuid4().hex
        stamp = "2026-11-15T12:00:00+00:00"
        revision_hash = "a" * 64
        payload = {"title": "BTC listing", "body": "Source announcement body"}
        try:
            connection.executescript("""
                CREATE TABLE layer1_event_lifecycle (
                    event_id TEXT PRIMARY KEY, asset_id TEXT, source_id TEXT, event_type TEXT,
                    state TEXT, first_published_at TEXT, first_observed_at TEXT,
                    last_updated_at TEXT, effective_event_at TEXT, latest_revision_hash TEXT,
                    updated_at TEXT
                );
                CREATE TABLE layer1_event_revisions (
                    event_id TEXT, revision_hash TEXT, source_published_at TEXT,
                    source_updated_at TEXT, observed_at TEXT, evidence_ref TEXT, payload_json TEXT
                );
                CREATE TABLE layer1_event_transitions (
                    transition_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT,
                    from_state TEXT, to_state TEXT, reason_code TEXT,
                    evidence_refs_json TEXT, transitioned_at TEXT
                );
            """)
            connection.execute(
                "INSERT INTO layer1_event_lifecycle VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, "coingecko:bitcoin", "source-1", "listing", "UNDER_VERIFICATION",
                 stamp, stamp, stamp, stamp, revision_hash, stamp),
            )
            connection.execute(
                "INSERT INTO layer1_event_revisions VALUES (?,?,?,?,?,?,?)",
                (event_id, revision_hash, stamp, stamp, stamp, "evidence:source-1",
                 json.dumps(payload, sort_keys=True, separators=(",", ":"))),
            )
            connection.executemany(
                "INSERT INTO layer1_event_transitions (event_id,from_state,to_state,reason_code,evidence_refs_json,transitioned_at) VALUES (?,?,?,?,?,?)",
                [
                    (event_id, None, "DISCOVERED", "FIRST_SOURCE_OBSERVATION", '["evidence:source-1"]', stamp),
                    (event_id, "DISCOVERED", "UNDER_VERIFICATION", "AWAITING_EVIDENCE_VERIFICATION", '["evidence:source-1"]', stamp),
                ],
            )
            store.sync_event_lifecycle_snapshot(connection, event_id)
            store.sync_event_lifecycle_snapshot(connection, event_id)
            loaded = store.load_event_lifecycle(event_id)
            self.assertEqual(loaded["state"], "UNDER_VERIFICATION")
            self.assertEqual(len(loaded["revisions"]), 1)
            self.assertEqual([item["to_state"] for item in loaded["history"]], ["DISCOVERED", "UNDER_VERIFICATION"])
        finally:
            store.conn.execute("DELETE FROM layer1_event_transitions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_revisions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_lifecycle WHERE event_id=%s", (event_id,))
            connection.close()
            store.close()

    def test_low_level_postgres_lifecycle_rejects_unproven_resolution_and_withdrawal(self):
        from layer1.publication_postgres import PostgresPublicationStore, validate_event_lifecycle_input

        for target, prior in (("RESOLVED", "CONFIRMED"), ("WITHDRAWN", "CONFIRMED"),
                              ("RESOLVED", "DISPUTED"), ("WITHDRAWN", "DEVELOPING")):
            with self.subTest(target=target, prior=prior):
                with self.assertRaisesRegex(ValueError, "verifier-issued.*resolution.*withdrawal proof"):
                    validate_event_lifecycle_input(
                        "event:unproven", "coingecko:btc", "caller-controlled-source", "listing",
                        "a" * 64, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z",
                        "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", target, prior,
                        "CALLER_ASSERTED_TERMINAL_STATE", ["caller-controlled-evidence-ref"],
                    )
                # Exercise the public low-level PostgreSQL writer too. Validation
                # must reject before the method can touch a database connection.
                store = PostgresPublicationStore.__new__(PostgresPublicationStore)
                with self.assertRaisesRegex(ValueError, "verifier-issued.*resolution.*withdrawal proof"):
                    store.observe_event_lifecycle(
                        event_id="event:unproven", asset_id="coingecko:btc", source_id="caller-controlled-source",
                        event_type="listing", revision_hash="a" * 64,
                        first_published_at="2026-01-01T00:00:00Z", first_observed_at="2026-01-01T00:00:00Z",
                        last_updated_at="2026-01-01T00:00:00Z", effective_event_at="2026-01-01T00:00:00Z",
                        state=target, from_state=prior, reason_code="CALLER_ASSERTED_TERMINAL_STATE",
                        evidence_refs=["caller-controlled-evidence-ref"], payload={"title": "BTC listing"},
                    )

    def test_sqlite_snapshot_cannot_mirror_unproven_terminal_lifecycle_transitions(self):
        import json
        import sqlite3
        from layer1.publication_postgres import PostgresPublicationStore

        connection = sqlite3.connect(":memory:")
        connection.executescript("""
            CREATE TABLE layer1_event_lifecycle (
                event_id TEXT, asset_id TEXT, source_id TEXT, event_type TEXT, state TEXT,
                first_published_at TEXT, first_observed_at TEXT, last_updated_at TEXT,
                effective_event_at TEXT, latest_revision_hash TEXT, updated_at TEXT
            );
            CREATE TABLE layer1_event_revisions (
                event_id TEXT, revision_hash TEXT, source_published_at TEXT,
                source_updated_at TEXT, observed_at TEXT, evidence_ref TEXT, payload_json TEXT
            );
            CREATE TABLE layer1_event_transitions (
                transition_id INTEGER PRIMARY KEY, event_id TEXT, from_state TEXT,
                to_state TEXT, reason_code TEXT, evidence_refs_json TEXT, transitioned_at TEXT
            );
        """)
        stamp = "2026-01-01T00:00:00+00:00"
        event_id = "event:unproven-snapshot"
        connection.execute(
            "INSERT INTO layer1_event_lifecycle VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, "coingecko:btc", "source", "listing", "WITHDRAWN",
             stamp, stamp, stamp, stamp, "a" * 64, stamp),
        )
        connection.execute(
            "INSERT INTO layer1_event_revisions VALUES (?,?,?,?,?,?,?)",
            (event_id, "a" * 64, stamp, stamp, stamp, "caller-ref", json.dumps({"title": "BTC listing"})),
        )
        connection.executemany(
            "INSERT INTO layer1_event_transitions VALUES (?,?,?,?,?,?,?)",
            [
                (1, event_id, None, "DISCOVERED", "FIRST_SOURCE_OBSERVATION", '["source:1"]', stamp),
                (2, event_id, "DISCOVERED", "UNDER_VERIFICATION", "AWAITING_EVIDENCE_VERIFICATION", '["source:1"]', stamp),
                (3, event_id, "UNDER_VERIFICATION", "WITHDRAWN", "CALLER_ASSERTED_WITHDRAWAL", '["caller-ref"]', stamp),
            ],
        )
        # The guard must reject the snapshot before needing a PostgreSQL connection.
        store = PostgresPublicationStore.__new__(PostgresPublicationStore)
        try:
            with self.assertRaisesRegex(ValueError, "verifier-issued.*resolution.*withdrawal proof"):
                store.sync_event_lifecycle_snapshot(connection, event_id)
        finally:
            connection.close()

    def test_event_lifecycle_input_validation_is_deterministic(self):
        from layer1.publication_postgres import validate_event_lifecycle_input

        with self.assertRaisesRegex(ValueError, "event_id"):
            validate_event_lifecycle_input("", "coingecko:btc", "source", "listing", "a"*64, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "DISCOVERED", None, "FIRST_SOURCE_OBSERVATION", ["evidence:1"])
        with self.assertRaisesRegex(ValueError, "transition"):
            validate_event_lifecycle_input("event:1", "coingecko:btc", "source", "listing", "a"*64, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "BAD_STATE", None, "FIRST_SOURCE_OBSERVATION", ["evidence:1"])
        for state, prior in (([], None), ("DISCOVERED", [])):
            with self.assertRaisesRegex(ValueError, "state or transition"):
                validate_event_lifecycle_input("event:1", "coingecko:btc", "source", "listing", "a"*64, "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", state, prior, "FIRST_SOURCE_OBSERVATION", ["evidence:1"])

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_event_lifecycle_persists_revision_transition_and_duplicate_idempotently(self):
        import json, os, uuid
        from datetime import datetime, timezone
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        event_id = "test-event-lifecycle:" + uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        stamp = now.isoformat()
        revision = "a" * 64
        try:
            first = store.observe_event_lifecycle(event_id=event_id, asset_id="coingecko:btc", source_id="test-source", event_type="listing", revision_hash=revision, first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, state="DISCOVERED", from_state=None, reason_code="FIRST_SOURCE_OBSERVATION", evidence_refs=["evidence:test-1"], payload={"title":"BTC listing"})
            replay = store.observe_event_lifecycle(event_id=event_id, asset_id="coingecko:btc", source_id="test-source", event_type="listing", revision_hash=revision, first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, state="DISCOVERED", from_state=None, reason_code="FIRST_SOURCE_OBSERVATION", evidence_refs=["evidence:test-1"], payload={"title":"BTC listing"})
            second = store.observe_event_lifecycle(event_id=event_id, asset_id="coingecko:btc", source_id="test-source", event_type="listing", revision_hash="b"*64, first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, state="UNDER_VERIFICATION", from_state="DISCOVERED", reason_code="AWAITING_EVIDENCE_VERIFICATION", evidence_refs=["evidence:test-2"], payload={"title":"BTC listing updated"})
            self.assertEqual(first["event_id"], replay["event_id"])
            self.assertTrue(replay["replayed"])
            self.assertEqual(second["state"], "UNDER_VERIFICATION")
            loaded = store.load_event_lifecycle(event_id)
            self.assertEqual(loaded["latest_revision_hash"], "b"*64)
            self.assertEqual(len(loaded["revisions"]), 2)
            self.assertEqual([item["to_state"] for item in loaded["history"]], ["DISCOVERED", "UNDER_VERIFICATION"])
            with self.assertRaisesRegex(ValueError, "immutable"):
                store.observe_event_lifecycle(event_id=event_id, asset_id="coingecko:btc", source_id="test-source", event_type="listing", revision_hash=revision, first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, state="DISCOVERED", from_state=None, reason_code="FIRST_SOURCE_OBSERVATION", evidence_refs=["evidence:test-1"], payload={"tampered":True})
            with self.assertRaisesRegex(ValueError, "transition"):
                store.observe_event_lifecycle(event_id=event_id, asset_id="coingecko:btc", source_id="test-source", event_type="listing", revision_hash="c"*64, first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, state="CONFIRMED", from_state="DISCOVERED", reason_code="EVIDENCE_VERIFIED", evidence_refs=["evidence:test-3"], payload={"title":"BTC listing"})
        finally:
            store.conn.execute("DELETE FROM layer1_event_transitions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_revisions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_lifecycle WHERE event_id=%s", (event_id,))
            store.close()

    @unittest.skipUnless(__import__("os").environ.get("TEST_POSTGRES_DSN"), "TEST_POSTGRES_DSN is not configured")
    def test_concurrent_event_transitions_from_same_state_are_serialized(self):
        import os, uuid
        from datetime import datetime, timezone
        from threading import Barrier
        from concurrent.futures import ThreadPoolExecutor
        from layer1.publication_postgres import PostgresPublicationStore

        store = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
        event_id = "test-event-race:" + uuid.uuid4().hex
        stamp = datetime.now(timezone.utc).isoformat()
        base = dict(event_id=event_id, asset_id="coingecko:btc", source_id="test-race-source", event_type="listing", first_published_at=stamp, first_observed_at=stamp, last_updated_at=stamp, effective_event_at=stamp, evidence_refs=["evidence:race"], payload={"title":"BTC listing"})
        try:
            store.observe_event_lifecycle(**base, revision_hash="d"*64, state="DISCOVERED", from_state=None, reason_code="FIRST_SOURCE_OBSERVATION")
            barrier = Barrier(2)
            def transition(index):
                worker = PostgresPublicationStore(os.environ["TEST_POSTGRES_DSN"])
                try:
                    barrier.wait()
                    return worker.observe_event_lifecycle(**base, revision_hash=("e" if index == 1 else "f")*64, state="UNDER_VERIFICATION", from_state="DISCOVERED", reason_code="AWAITING_EVIDENCE_VERIFICATION")
                except ValueError as exc:
                    return exc
                finally:
                    worker.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(transition, (1, 2)))
            self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
            self.assertEqual(sum(isinstance(result, ValueError) for result in results), 1)
            loaded = store.load_event_lifecycle(event_id)
            self.assertEqual(loaded["state"], "UNDER_VERIFICATION")
            self.assertEqual(len(loaded["history"]), 2)
            self.assertEqual(len(loaded["revisions"]), 2)
        finally:
            store.conn.execute("DELETE FROM layer1_event_transitions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_revisions WHERE event_id=%s", (event_id,))
            store.conn.execute("DELETE FROM layer1_event_lifecycle WHERE event_id=%s", (event_id,))
            store.close()


@unittest.skipUnless(
    __import__("os").environ.get("TEST_POSTGRES_DSN"),
    "TEST_POSTGRES_DSN is not configured",
)
class PublicationPostgresReceiptRuntimeIntegrationTests(unittest.TestCase):
    """Exercise real receipt persistence/recovery on the guarded disposable DB."""

    def test_receipt_recovery_rebuilds_one_canonical_post_and_finalizes_quota(self):
        import hashlib
        import json
        import os
        import uuid
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from dataclasses import asdict, replace
        from datetime import datetime, timedelta, timezone

        from tests.postgres_test_support import validate_postgres_test_target
        from layer1.editorial_strategy import editorial_brief_payload_hash
        from layer1.publication_authorization import (
            PublicationAuthorization, _draft_provenance_digest,
        )
        from layer1.publication_postgres import (
            PostgresPublicationStore, verify_publication_postgres_migrations,
        )

        dsn = os.environ["TEST_POSTGRES_DSN"]
        validate_postgres_test_target(
            dsn, os.environ.get("TEST_POSTGRES_ALLOWED_HOST", "").strip()
        )
        verified = verify_publication_postgres_migrations(dsn)
        self.assertIn("0006_media_upload_receipts.sql", verified)
        self.assertIn("0007_publication_acceptance_receipts.sql", verified)
        self.assertIn("0008_media_upload_intents.sql", verified)
        self.assertIn("0009_durable_media_ticket_recovery.sql", verified)
        self.assertIn("0010_media_upload_terminal_failure.sql", verified)

        store = PostgresPublicationStore(dsn)
        conn = store.conn
        uid = uuid.uuid4().hex
        now = datetime.now(timezone.utc).replace(microsecond=0)
        stamp = now.isoformat()
        content = "Disposable PostgreSQL receipt recovery fixture " + uid
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        claim_id = hashlib.sha256(("claim:" + uid).encode()).hexdigest()
        image_hash = hashlib.sha256(("image:" + uid).encode()).hexdigest()
        failed_image_hash = hashlib.sha256(("failed-image:" + uid).encode()).hexdigest()
        symbol = "TST"
        research_key = "pg-receipt-runtime:" + uid
        research_id = "research:" + uid
        event_id = "event:" + uid
        brief_id = "brief:" + uid
        draft_id = "draft:" + uid
        quota_id = "quota:" + uid
        idempotency_key = hashlib.sha256(("idempotency:" + uid).encode()).hexdigest()
        remote_id = "pg-runtime-" + uid
        share_link = "https://www.binance.com/square/post/" + remote_id
        attempt_id = None
        post_id = None
        authorization_id = None
        try:
            brief_payload = {
                "event_id": event_id, "angle_id": "runtime-test",
                "research_package_id": research_id,
                "research_question": "Disposable integration test",
                "format": "analysis", "angle": "runtime validation",
                "audience": "test", "tone": "neutral",
                "min_words": 1, "max_words": 500, "outline": ["test"],
                "approved_claim_ids": [claim_id], "prohibited_claims": [],
                "uncertainty_notes": [], "status": "READY",
                "policy_version": "runtime-test-v1",
            }
            brief_payload["brief_hash"] = editorial_brief_payload_hash(brief_payload)
            brief_payload.update({"brief_id": brief_id, "version": 1})
            candidate = PublicationAuthorization(
                authorization_id="", symbol=symbol, asset_id="test:asset:" + uid,
                draft_id=draft_id, research_package_id=research_id,
                editorial_brief_id=brief_id, event_id=event_id,
                approved_claim_ids=(claim_id,),
                draft_provenance_hash=_draft_provenance_digest(
                    draft_id, "test:asset:" + uid, content_hash,
                    research_id, brief_id, (claim_id,),
                ),
                content_hash=content_hash, image_hashes=(image_hash, failed_image_hash),
                eligibility_snapshot_at=stamp, eligibility_max_age_seconds=600,
                event_state="NO_EVENT", evidence_status="VERIFIED",
                text_validation_status="PASS", visual_validation_status="PASS",
                quota_reservation_id=quota_id, repetition_hard_hours=12,
                duplicate_policy_passed=True, created_at=stamp,
                expires_at=(now + timedelta(minutes=10)).isoformat(),
            )
            material = asdict(candidate)
            material.pop("authorization_id")
            authorization_id = hashlib.sha256(
                json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            authorization = replace(candidate, authorization_id=authorization_id)
            auth_payload = asdict(authorization)

            with conn.transaction():
                conn.execute(
                    "INSERT INTO layer1_research_package_versions "
                    "(research_key,version,package_id,package_hash,cutoff_at,payload_json) "
                    "VALUES (%s,1,%s,%s,%s,%s::jsonb)",
                    (research_key, research_id, hashlib.sha256(uid.encode()).hexdigest(),
                     now, json.dumps({"runtime_fixture": True})),
                )
                conn.execute(
                    "INSERT INTO editorial_brief_versions "
                    "(event_id,angle_id,version,brief_id,research_package_id,brief_hash,payload_json) "
                    "VALUES (%s,'runtime-test',1,%s,%s,%s,%s::jsonb)",
                    (event_id, brief_id, research_id, brief_payload["brief_hash"],
                     json.dumps(brief_payload)),
                )
                conn.execute(
                    "INSERT INTO content_draft_versions "
                    "(draft_key,version,draft_id,asset_id,content_hash,research_package_id,"
                    "editorial_brief_id,approved_claim_ids_json,content) "
                    "VALUES (%s,1,%s,%s,%s,%s,%s,%s::jsonb,%s)",
                    ("draft-key:" + uid, draft_id, "test:asset:" + uid, content_hash,
                     research_id, brief_id, json.dumps([claim_id]), content),
                )
                conn.execute(
                    "INSERT INTO publication_quota_reservations "
                    "(reservation_id,day_utc,symbol,status,created_at,updated_at,authorization_id) "
                    "VALUES (%s,%s,%s,'RESERVED',%s,%s,%s)",
                    (quota_id, now.date(), symbol, now, now, authorization_id),
                )
                conn.execute(
                    "INSERT INTO publication_authorizations "
                    "(authorization_id,draft_id,research_package_id,editorial_brief_id,event_id,"
                    "asset_id,quota_reservation_id,payload_json,created_at,expires_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)",
                    (authorization_id, draft_id, research_id, brief_id, event_id,
                     "test:asset:" + uid, quota_id, json.dumps(auth_payload),
                     now, now + timedelta(minutes=10)),
                )
                conn.execute(
                    "INSERT INTO image_generation_artifacts "
                    "(artifact_id,draft_hash,image_hash,asset_id,symbol,provider,model,request_id,"
                    "generated_at,prompt_hash,generation_parameters_json,source_image_hash,image_path,metadata_json) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb)",
                    ("artifact:" + uid, content_hash, image_hash, "test:asset:" + uid, symbol,
                     "fixture-provider", "fixture-model", None, now,
                     hashlib.sha256(("prompt:" + uid).encode()).hexdigest(), "{}",
                     hashlib.sha256(("source:" + uid).encode()).hexdigest(),
                     "/tmp/disposable-fixture-image", "{}"),
                )
                conn.execute(
                    "INSERT INTO visual_validation_results "
                    "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at) "
                    "VALUES (%s,%s,%s,'PASS','[]'::jsonb,'visual-quality-v3',%s)",
                    ("visual:" + uid, content_hash, image_hash, now),
                )
                conn.execute(
                    "INSERT INTO image_generation_artifacts "
                    "(artifact_id,draft_hash,image_hash,asset_id,symbol,provider,model,request_id,"
                    "generated_at,prompt_hash,generation_parameters_json,source_image_hash,image_path,metadata_json) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb)",
                    ("artifact-failed:" + uid, content_hash, failed_image_hash, "test:asset:" + uid, symbol,
                     "fixture-provider", "fixture-model", None, now,
                     hashlib.sha256(("prompt-failed:" + uid).encode()).hexdigest(), "{}",
                     hashlib.sha256(("source-failed:" + uid).encode()).hexdigest(),
                     "/tmp/disposable-fixture-failed-image", "{}"),
                )
                conn.execute(
                    "INSERT INTO visual_validation_results "
                    "(validation_id,draft_hash,image_hash,status,reasons_json,validation_version,created_at) "
                    "VALUES (%s,%s,%s,'PASS','[]'::jsonb,'visual-quality-v3',%s)",
                    ("visual-failed:" + uid, content_hash, failed_image_hash, now),
                )
                attempt = conn.execute(
                    "INSERT INTO publication_attempts "
                    "(idempotency_key,coin_symbol,content_hash,status,created_at,updated_at) "
                    "VALUES (%s,%s,%s,'SUBMITTING',%s,%s) RETURNING id",
                    (idempotency_key, symbol, content_hash, now, now),
                ).fetchone()
                attempt_id = attempt["id"]
                conn.execute(
                    "UPDATE publication_quota_reservations "
                    "SET status='SUBMITTING',attempt_id=%s WHERE reservation_id=%s",
                    (attempt_id, quota_id),
                )

            with self.assertRaisesRegex(ValueError, "share link"):
                store.record_provider_acceptance_receipt(
                    idempotency_key, authorization_id=authorization_id, symbol=symbol,
                    content_hash=content_hash, remote_post_id=remote_id,
                    share_link="https://untrusted.example/square/post/" + remote_id,
                    http_status=200, provider_code="000000", observed_at=stamp,
                )
            receipt = store.record_provider_acceptance_receipt(
                idempotency_key, authorization_id=authorization_id, symbol=symbol,
                content_hash=content_hash, remote_post_id=remote_id,
                share_link=share_link, http_status=200, provider_code="000000",
                observed_at=stamp,
            )
            self.assertEqual(receipt["attempt_id"], attempt_id)

            with self.assertRaisesRegex(ValueError, "allowlisted Binance CDN"):
                store.save_media_upload_receipt(
                    authorization_id=authorization_id, quota_reservation_id=quota_id,
                    draft_hash=content_hash, image_hash=image_hash,
                    image_url="https://untrusted.example/fixture.png",
                )
            media_url = "https://bin.bnbstatic.com/disposable-fixture/" + uid + ".png"
            # Exercise the newly migrated durable ticket lifecycle against the
            # guarded disposable PostgreSQL database, without contacting Binance.
            from layer1.media_ticket_crypto import MediaTicketCipher
            owner_token = hashlib.sha256(("media-owner:" + uid).encode()).hexdigest()
            claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=content_hash, image_hash=image_hash, owner_token=owner_token,
                now=stamp, lease_seconds=120,
            )
            self.assertEqual(claim["status"], "CLAIMED")
            fence = claim["fencing_token"]
            cipher = MediaTicketCipher(b"m" * 32, key_id="integration-test-v1")
            plaintext_ticket = "disposable-file-ticket:" + uid
            envelope = cipher.encrypt(plaintext_ticket, identity={
                "authorization_id": authorization_id, "image_hash": image_hash,
            })
            self.assertTrue(store.save_media_upload_ticket(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=owner_token, fencing_token=fence,
                encrypted_ticket=envelope, key_id="integration-test-v1", now=stamp,
            ))
            ticket_state = conn.execute(
                "SELECT state,encrypted_ticket,ticket_key_id FROM publication_media_upload_intents "
                "WHERE authorization_id=%s AND image_hash=%s",
                (authorization_id,image_hash),
            ).fetchone()
            self.assertEqual(ticket_state["state"], "TICKET_ISSUED")
            self.assertEqual(ticket_state["ticket_key_id"], "integration-test-v1")
            self.assertEqual(ticket_state["encrypted_ticket"], envelope)
            self.assertNotIn(plaintext_ticket, str(ticket_state["encrypted_ticket"]))

            # TICKET_ISSUED is provably pre-PUT. After its lease expires, a
            # successor may fence the old owner, discard its unused ticket and
            # obtain a fresh presign. The old owner must not cross the PUT gate.
            original_owner_token, original_fence = owner_token, fence
            successor_owner_token = hashlib.sha256(("media-successor:" + uid).encode()).hexdigest()
            successor_claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=content_hash, image_hash=image_hash,
                owner_token=successor_owner_token,
                now=(now + timedelta(seconds=121)).isoformat(), lease_seconds=120,
            )
            self.assertEqual(successor_claim["status"], "CLAIMED")
            self.assertEqual(successor_claim["fencing_token"], original_fence + 1)
            reclaimed_state = conn.execute(
                "SELECT state,encrypted_ticket,ticket_key_id,ticket_issued_at,owner_token,fencing_token "
                "FROM publication_media_upload_intents WHERE authorization_id=%s AND image_hash=%s",
                (authorization_id,image_hash),
            ).fetchone()
            self.assertEqual(reclaimed_state["state"], "CLAIMED")
            self.assertIsNone(reclaimed_state["encrypted_ticket"])
            self.assertIsNone(reclaimed_state["ticket_key_id"])
            self.assertIsNone(reclaimed_state["ticket_issued_at"])
            self.assertEqual(reclaimed_state["owner_token"], successor_owner_token)
            self.assertEqual(reclaimed_state["fencing_token"], successor_claim["fencing_token"])
            self.assertFalse(store.mark_media_upload_started(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=original_owner_token, fencing_token=original_fence,
                now=(now + timedelta(seconds=122)).isoformat(),
            ))

            owner_token, fence = successor_owner_token, successor_claim["fencing_token"]
            plaintext_ticket = "replacement-disposable-file-ticket:" + uid
            envelope = cipher.encrypt(plaintext_ticket, identity={
                "authorization_id": authorization_id, "image_hash": image_hash,
            })
            self.assertTrue(store.save_media_upload_ticket(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=owner_token, fencing_token=fence,
                encrypted_ticket=envelope, key_id="integration-test-v1",
                now=(now + timedelta(seconds=122)).isoformat(),
            ))
            # A newer visual rejection after ticket issuance must block the
            # irreversible PUT transition. A fresh PASS may explicitly restore
            # eligibility, and the transition must then succeed.
            store.save_visual_validation(
                draft_hash=content_hash, image_hash=image_hash, status="REJECT",
                reasons=["late visual rejection before PUT"],
                validation_version="visual-quality-v3",
            )
            self.assertFalse(store.mark_media_upload_started(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=owner_token, fencing_token=fence,
                now=(now + timedelta(seconds=123)).isoformat(),
            ))
            store.save_visual_validation(
                draft_hash=content_hash, image_hash=image_hash, status="PASS",
                reasons=["fresh visual revalidation before PUT"],
                validation_version="visual-quality-v3",
            )
            self.assertTrue(store.mark_media_upload_started(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=owner_token, fencing_token=fence,
                now=(now + timedelta(seconds=124)).isoformat(),
            ))
            # Simulate a process crash after the storage PUT may have succeeded,
            # but before its durable acknowledgement transaction committed.
            # Recovery must still select the encrypted ticket for status-only
            # reconciliation and must not require put_acknowledged_at.
            unacknowledged = store.load_recoverable_media_uploads(limit=5)
            unacknowledged_row = next((row for row in unacknowledged
                                       if row["authorization_id"] == authorization_id
                                       and row["image_hash"] == image_hash), None)
            self.assertIsNotNone(unacknowledged_row)
            self.assertIsNone(unacknowledged_row["put_acknowledged_at"])
            self.assertEqual(cipher.decrypt(unacknowledged_row["encrypted_ticket"], identity={
                "authorization_id": authorization_id, "image_hash": image_hash,
            }), plaintext_ticket)

            from layer1.media_ticket_polling import MediaTicketPollResult
            from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

            class ScopedRecoveryStore:
                def load_recoverable_media_uploads(self, *, limit):
                    return [unacknowledged_row]
                def save_media_upload_receipt(self, **values):
                    return store.save_media_upload_receipt(**values)

            pending_result = reconcile_in_flight_media_uploads(
                store=ScopedRecoveryStore(), cipher=cipher, api_key="disposable-test-key",
                poll_fn=lambda *_: MediaTicketPollResult.pending(), limit=1,
            )
            self.assertEqual(pending_result, {
                "checked": 1, "completed": 0, "pending": 1, "failed": 0, "poll_errors": 0,
            })
            self.assertIsNone(store.load_media_upload_receipt(authorization_id, image_hash))

            self.assertTrue(store.mark_media_upload_put_acknowledged(
                authorization_id=authorization_id, image_hash=image_hash,
                owner_token=owner_token, fencing_token=fence,
                now=(now + timedelta(seconds=124)).isoformat(),
            ))
            recoverable = store.load_recoverable_media_uploads(limit=5)
            recovered_row = next((row for row in recoverable
                                  if row["authorization_id"] == authorization_id
                                  and row["image_hash"] == image_hash), None)
            self.assertIsNotNone(recovered_row)
            self.assertEqual(cipher.decrypt(recovered_row["encrypted_ticket"], identity={
                "authorization_id": authorization_id, "image_hash": image_hash,
            }), plaintext_ticket)
            completed_result = reconcile_in_flight_media_uploads(
                store=ScopedRecoveryStore(), cipher=cipher, api_key="disposable-test-key",
                poll_fn=lambda *_: MediaTicketPollResult.completed(media_url), limit=1,
            )
            self.assertEqual(completed_result, {
                "checked": 1, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 0,
            })
            media_receipt_id = store.load_media_upload_receipt(authorization_id, image_hash)["receipt_id"]
            final_intent = conn.execute(
                "SELECT state,put_acknowledged_at FROM publication_media_upload_intents "
                "WHERE authorization_id=%s AND image_hash=%s",
                (authorization_id,image_hash),
            ).fetchone()
            self.assertEqual(final_intent["state"], "COMPLETED")
            self.assertIsNotNone(final_intent["put_acknowledged_at"])
            loaded_media_receipt = store.load_media_upload_receipt(authorization_id, image_hash)
            self.assertEqual(loaded_media_receipt["receipt_id"], media_receipt_id)
            self.assertEqual(loaded_media_receipt["image_url"], media_url)
            replayed_receipt_id = store.save_media_upload_receipt(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=content_hash, image_hash=image_hash, image_url=media_url,
                intent_owner_token=owner_token, fencing_token=fence,
            )
            self.assertEqual(replayed_receipt_id, media_receipt_id)

            replay_barrier = Barrier(2)
            def replay_receipt_on_independent_connection(_):
                worker = PostgresPublicationStore(dsn)
                try:
                    replay_barrier.wait(timeout=15)
                    return worker.save_media_upload_receipt(
                        authorization_id=authorization_id, quota_reservation_id=quota_id,
                        draft_hash=content_hash, image_hash=image_hash, image_url=media_url,
                        intent_owner_token=owner_token, fencing_token=fence,
                    )
                finally:
                    worker.close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                concurrent_receipt_ids = list(pool.map(replay_receipt_on_independent_connection, range(2)))
            self.assertEqual(concurrent_receipt_ids, [media_receipt_id, media_receipt_id])

            # A provider-side terminal failure is fenced and persisted. The
            # encrypted ticket is cleared, but the prior storage PUT ack stays.
            failed_owner = hashlib.sha256(("failed-media-owner:" + uid).encode()).hexdigest()
            failed_claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=content_hash, image_hash=failed_image_hash,
                owner_token=failed_owner, now=(now + timedelta(seconds=130)).isoformat(),
                lease_seconds=120,
            )
            self.assertEqual(failed_claim["status"], "CLAIMED")
            failed_fence = failed_claim["fencing_token"]
            failed_envelope = cipher.encrypt("terminal-failure-ticket:" + uid, identity={
                "authorization_id": authorization_id, "image_hash": failed_image_hash,
            })
            self.assertTrue(store.save_media_upload_ticket(
                authorization_id=authorization_id, image_hash=failed_image_hash,
                owner_token=failed_owner, fencing_token=failed_fence,
                encrypted_ticket=failed_envelope, key_id="integration-test-v1",
                now=(now + timedelta(seconds=131)).isoformat(),
            ))
            self.assertTrue(store.mark_media_upload_started(
                authorization_id=authorization_id, image_hash=failed_image_hash,
                owner_token=failed_owner, fencing_token=failed_fence,
                now=(now + timedelta(seconds=132)).isoformat(),
            ))
            self.assertTrue(store.mark_media_upload_put_acknowledged(
                authorization_id=authorization_id, image_hash=failed_image_hash,
                owner_token=failed_owner, fencing_token=failed_fence,
                now=(now + timedelta(seconds=133)).isoformat(),
            ))
            failed_row = next(row for row in store.load_recoverable_media_uploads(limit=25)
                              if row["authorization_id"] == authorization_id
                              and row["image_hash"] == failed_image_hash)
            class FailedScopedRecoveryStore:
                def load_recoverable_media_uploads(self, *, limit):
                    return [failed_row]
                def mark_media_upload_failed(self, **values):
                    return store.mark_media_upload_failed(**values)
                def save_media_upload_receipt(self, **values):
                    return store.save_media_upload_receipt(**values)
            failed_recovery = reconcile_in_flight_media_uploads(
                store=FailedScopedRecoveryStore(), cipher=cipher, api_key="disposable-test-key",
                poll_fn=lambda *_: MediaTicketPollResult.failed("PROVIDER_REPORTED_FAILURE"), limit=1,
            )
            self.assertEqual(failed_recovery, {
                "checked": 1, "completed": 0, "pending": 0, "failed": 1, "poll_errors": 0,
            })
            failed_state = conn.execute(
                "SELECT state,failure_code,failed_at,encrypted_ticket,ticket_key_id,"
                "ticket_issued_at,put_acknowledged_at FROM publication_media_upload_intents "
                "WHERE authorization_id=%s AND image_hash=%s",
                (authorization_id,failed_image_hash),
            ).fetchone()
            self.assertEqual(failed_state["state"], "FAILED")
            self.assertEqual(failed_state["failure_code"], "PROVIDER_REPORTED_FAILURE")
            self.assertIsNotNone(failed_state["failed_at"])
            self.assertIsNone(failed_state["encrypted_ticket"])
            self.assertIsNone(failed_state["ticket_key_id"])
            self.assertIsNone(failed_state["ticket_issued_at"])
            self.assertIsNotNone(failed_state["put_acknowledged_at"])
            self.assertFalse(any(row["authorization_id"] == authorization_id
                                 and row["image_hash"] == failed_image_hash
                                 for row in store.load_recoverable_media_uploads(limit=25)))
            terminal_claim = store.claim_media_upload_intent(
                authorization_id=authorization_id, quota_reservation_id=quota_id,
                draft_hash=content_hash, image_hash=failed_image_hash,
                owner_token=hashlib.sha256(("retry-owner:" + uid).encode()).hexdigest(),
                now=(now + timedelta(hours=1)).isoformat(), lease_seconds=120,
            )
            self.assertEqual(terminal_claim["status"], "FAILED")
            with self.assertRaisesRegex(ValueError, "cannot finalize"):
                store.save_media_upload_receipt(
                    authorization_id=authorization_id, quota_reservation_id=quota_id,
                    draft_hash=content_hash, image_hash=failed_image_hash,
                    image_url="https://bin.bnbstatic.com/disposable-failed/" + uid + ".png",
                    intent_owner_token=failed_owner, fencing_token=failed_fence,
                )
            with self.assertRaisesRegex(ValueError, "immutable"):
                store.save_media_upload_receipt(
                    authorization_id=authorization_id, quota_reservation_id=quota_id,
                    draft_hash=content_hash, image_hash=image_hash,
                    image_url=media_url + "?substituted=1",
                )

            # Model a process interruption after receipt durability and after the
            # publisher marked the remote result unknown, but before posts insertion.
            with conn.transaction():
                conn.execute(
                    "UPDATE publication_attempts SET status='PUBLICATION_UNKNOWN',"
                    "remote_post_id=%s,share_link=%s,http_status=200 WHERE id=%s",
                    (remote_id, share_link, attempt_id),
                )
                conn.execute(
                    "UPDATE publication_quota_reservations SET status='PUBLICATION_UNKNOWN' "
                    "WHERE reservation_id=%s", (quota_id,),
                )

            stored_receipt_payload = {
                key: value for key, value in receipt.items() if key != "receipt_id"
            }
            with conn.transaction():
                conn.execute(
                    "UPDATE publication_acceptance_receipts "
                    "SET payload_json=jsonb_set(payload_json,'{provider_code}','\"999999\"'::jsonb) "
                    "WHERE attempt_id=%s",
                    (attempt_id,),
                )
            with self.assertRaisesRegex(ValueError, "integrity check failed"):
                store.recover_publication_from_receipt(attempt_id=attempt_id)
            with conn.transaction():
                conn.execute(
                    "UPDATE publication_acceptance_receipts SET payload_json=%s::jsonb "
                    "WHERE attempt_id=%s",
                    (json.dumps(stored_receipt_payload, sort_keys=True, separators=(",", ":")),
                     attempt_id),
                )

            class FailDuringQuotaFinalization:
                def __init__(self, delegate):
                    self.delegate = delegate

                def transaction(self):
                    return self.delegate.transaction()

                def execute(self, query, params=None):
                    if query.startswith(
                        "UPDATE publication_quota_reservations SET status='PUBLISHED_CONFIRMED'"
                    ):
                        raise RuntimeError("injected failure before quota finalization")
                    return self.delegate.execute(query, params)

            store.conn = FailDuringQuotaFinalization(conn)
            try:
                with self.assertRaisesRegex(RuntimeError, "injected failure"):
                    store.recover_publication_from_receipt(attempt_id=attempt_id)
            finally:
                store.conn = conn
            rolled_back = conn.execute(
                "SELECT a.status,q.status AS quota_status FROM publication_attempts a "
                "JOIN publication_quota_reservations q ON q.attempt_id=a.id WHERE a.id=%s",
                (attempt_id,),
            ).fetchone()
            self.assertEqual(
                (rolled_back["status"], rolled_back["quota_status"]),
                ("PUBLICATION_UNKNOWN", "PUBLICATION_UNKNOWN"),
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM posts WHERE metadata->>'remote_post_id'=%s",
                    (remote_id,),
                ).fetchone()["n"],
                0,
            )

            barrier = Barrier(2)

            def recover_on_independent_connection(_):
                worker = PostgresPublicationStore(dsn)
                try:
                    barrier.wait(timeout=15)
                    return worker.recover_publication_from_receipt(attempt_id=attempt_id)
                finally:
                    worker.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                concurrent_results = list(pool.map(recover_on_independent_connection, range(2)))
            recovered = concurrent_results[0]
            repeated = store.recover_publication_from_receipt(attempt_id=attempt_id)
            self.assertEqual(recovered["status"], "PUBLISHED_CONFIRMED")
            self.assertEqual(concurrent_results[1]["post_id"], recovered["post_id"])
            self.assertEqual(repeated["post_id"], recovered["post_id"])
            post_id = recovered["post_id"]

            # Model a restart after the canonical post committed but before the
            # attempt/quota terminal transitions were durably finalized.
            with conn.transaction():
                conn.execute(
                    "UPDATE publication_attempts SET status='PUBLICATION_UNKNOWN' WHERE id=%s",
                    (attempt_id,),
                )
                conn.execute(
                    "UPDATE publication_quota_reservations SET status='PUBLICATION_UNKNOWN' "
                    "WHERE reservation_id=%s", (quota_id,),
                )
            existing_post_recovery = store.recover_publication_from_receipt(
                attempt_id=attempt_id
            )
            self.assertEqual(existing_post_recovery["post_id"], post_id)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM posts WHERE metadata->>'remote_post_id'=%s",
                    (remote_id,),
                ).fetchone()["n"],
                1,
            )

            state = conn.execute(
                "SELECT a.status,a.remote_post_id,q.status AS quota_status,"
                "p.content,p.coin_symbol FROM publication_attempts a "
                "JOIN publication_quota_reservations q ON q.attempt_id=a.id "
                "JOIN posts p ON p.id=%s WHERE a.id=%s",
                (post_id, attempt_id),
            ).fetchone()
            self.assertEqual(
                (state["status"], state["quota_status"], state["remote_post_id"],
                 state["content"], state["coin_symbol"]),
                ("PUBLISHED_CONFIRMED", "PUBLISHED_CONFIRMED", remote_id, content, symbol),
            )
            canonical_count = conn.execute(
                "SELECT COUNT(*) AS n FROM posts WHERE metadata->>'remote_post_id'=%s",
                (remote_id,),
            ).fetchone()["n"]
            self.assertEqual(canonical_count, 1)
        finally:
            try:
                with conn.transaction():
                    if authorization_id:
                        # One authorization owns both the completed and terminal-failed
                        # image intents created by this fixture; clean every child first.
                        conn.execute(
                            "DELETE FROM publication_media_upload_receipts WHERE authorization_id=%s",
                            (authorization_id,),
                        )
                        conn.execute(
                            "DELETE FROM publication_media_upload_intents WHERE authorization_id=%s",
                            (authorization_id,),
                        )
                    conn.execute(
                        "DELETE FROM image_generation_artifacts WHERE draft_hash=%s AND image_hash IN (%s,%s)",
                        (content_hash, image_hash, failed_image_hash),
                    )
                    conn.execute(
                        "DELETE FROM visual_validation_results WHERE draft_hash=%s AND image_hash IN (%s,%s)",
                        (content_hash, image_hash, failed_image_hash),
                    )
                    if attempt_id:
                        conn.execute(
                            "DELETE FROM publication_acceptance_receipts WHERE attempt_id=%s",
                            (attempt_id,),
                        )
                    conn.execute(
                        "DELETE FROM posts WHERE metadata->>'remote_post_id'=%s", (remote_id,)
                    )
                    if authorization_id:
                        conn.execute(
                            "DELETE FROM publication_authorizations WHERE authorization_id=%s",
                            (authorization_id,),
                        )
                    conn.execute(
                        "DELETE FROM publication_quota_reservations WHERE reservation_id=%s",
                        (quota_id,),
                    )
                    if attempt_id:
                        conn.execute("DELETE FROM publication_attempts WHERE id=%s", (attempt_id,))
                    conn.execute(
                        "DELETE FROM content_draft_versions WHERE draft_id=%s", (draft_id,)
                    )
                    conn.execute(
                        "DELETE FROM editorial_brief_versions WHERE brief_id=%s", (brief_id,)
                    )
                    conn.execute(
                        "DELETE FROM layer1_research_package_versions WHERE package_id=%s",
                        (research_id,),
                    )
            finally:
                store.close()


class PublicationMigrationRoleForwardingTests(unittest.TestCase):
    def test_publication_migration_runner_forwards_the_dedicated_migration_role(self):
        from unittest.mock import ANY, patch
        from layer1.publication_postgres import apply_publication_postgres_migrations

        dsn = "postgresql://migration-user:secret@example.invalid/db"
        with patch(
            "layer1.onchain_postgres.apply_postgres_migrations",
            return_value=("0005_example.sql",),
        ) as apply:
            result = apply_publication_postgres_migrations(
                dsn, migration_role="binance_publisher_migrator",
            )

        self.assertEqual(result, ("0005_example.sql",))
        apply.assert_called_once_with(
            dsn, migrations_dir=ANY, migration_role="binance_publisher_migrator",
        )
