import unittest

from layer1.media_upload_receipts import validate_media_upload_receipt


class MediaUploadReceiptTests(unittest.TestCase):
    def test_receipt_binds_exact_authorization_image_url_and_timestamp(self):
        values = {
            "authorization_id": "a" * 64,
            "quota_reservation_id": "quota:1",
            "draft_hash": "b" * 64,
            "image_hash": "c" * 64,
            "image_url": "https://bin.bnbstatic.com/media/image.png",
            "uploaded_at": "2026-11-28T00:00:00Z",
        }
        receipt = validate_media_upload_receipt(**values)
        self.assertEqual(receipt["image_url"], values["image_url"])
        self.assertEqual(receipt["uploaded_at"], "2026-11-28T00:00:00+00:00")
        self.assertEqual(len(receipt["receipt_id"]), 64)
        self.assertEqual(validate_media_upload_receipt(**values)["receipt_id"], receipt["receipt_id"])

    def test_receipt_rejects_untrusted_hosts_and_malformed_identity(self):
        base = {
            "authorization_id": "a" * 64, "quota_reservation_id": "quota:1",
            "draft_hash": "b" * 64, "image_hash": "c" * 64,
            "image_url": "https://bin.bnbstatic.com/image",
            "uploaded_at": "2026-11-28T00:00:00Z",
        }
        for url in (
            "http://bin.bnbstatic.com/image",
            "https://bin.bnbstatic.com.attacker.example/image",
            "https://evil.example/image",
            "https://user@bin.bnbstatic.com/image",
            "https://bin.bnbstatic.com:444/image",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_media_upload_receipt(**{**base, "image_url": url})
        with self.assertRaisesRegex(ValueError, "authorization ID"):
            validate_media_upload_receipt(**{**base, "authorization_id": "bad"})
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            validate_media_upload_receipt(**{**base, "uploaded_at": "2026-11-28T00:00:00"})


if __name__ == "__main__":
    unittest.main()


class MediaTicketEncryptionTests(unittest.TestCase):
    def test_encrypts_and_decrypts_ticket_with_bound_identity(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher

        key = base64.b64encode(b"t" * 32).decode("ascii")
        cipher = MediaTicketCipher.from_base64_key(key, key_id="test-key-1")
        identity = {"authorization_id": "a" * 64, "image_hash": "b" * 64}
        envelope = cipher.encrypt("provider-file-ticket", identity=identity)

        self.assertNotIn("provider-file-ticket", str(envelope))
        self.assertEqual(cipher.decrypt(envelope, identity=identity), "provider-file-ticket")
        with self.assertRaisesRegex(ValueError, "identity"):
            cipher.decrypt(envelope, identity={"authorization_id": "c" * 64, "image_hash": "b" * 64})

    def test_rejects_malformed_or_wrong_key_envelopes(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher

        first = MediaTicketCipher.from_base64_key(base64.b64encode(b"a" * 32).decode(), key_id="key-a")
        second = MediaTicketCipher.from_base64_key(base64.b64encode(b"b" * 32).decode(), key_id="key-b")
        envelope = first.encrypt("secret-ticket", identity={"authorization_id": "a" * 64, "image_hash": "b" * 64})
        with self.assertRaisesRegex(ValueError, "key ID"):
            second.decrypt(envelope, identity={"authorization_id": "a" * 64, "image_hash": "b" * 64})
        with self.assertRaises(ValueError):
            first.decrypt({**envelope, "ciphertext": "not-base64!"}, identity={"authorization_id": "a" * 64, "image_hash": "b" * 64})

    def test_environment_key_must_be_exact_32_byte_base64(self):
        from layer1.media_ticket_crypto import media_ticket_cipher_from_env

        with self.assertRaisesRegex(ValueError, "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY"):
            media_ticket_cipher_from_env({})
        with self.assertRaises(ValueError):
            media_ticket_cipher_from_env({"BINANCE_MEDIA_TICKET_ENCRYPTION_KEY": "not-a-valid-key"})
        import base64
        cipher = media_ticket_cipher_from_env({
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY": base64.b64encode(b"k" * 32).decode(),
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID": "",
        })
        self.assertEqual(cipher.key_id, "media-ticket-v1")


class MediaTicketPersistenceContractTests(unittest.TestCase):
    def test_postgres_media_intent_contract_has_ticket_issue_and_put_ack_methods(self):
        from layer1.publication_postgres import PostgresPublicationStore

        self.assertTrue(callable(getattr(PostgresPublicationStore, "save_media_upload_ticket", None)))
        self.assertTrue(callable(getattr(PostgresPublicationStore, "mark_media_upload_failed", None)))
        self.assertTrue(callable(getattr(PostgresPublicationStore, "mark_media_upload_put_acknowledged", None)))
        self.assertTrue(callable(getattr(PostgresPublicationStore, "load_recoverable_media_uploads", None)))

    def test_media_upload_migration_adds_encrypted_ticket_state_without_plaintext_columns(self):
        from pathlib import Path

        migration = Path("layer1/migrations/publication_postgresql/0009_durable_media_ticket_recovery.sql").read_text()
        self.assertIn("TICKET_ISSUED", migration)
        self.assertIn("encrypted_ticket", migration)
        self.assertIn("put_acknowledged_at", migration)
        self.assertNotIn("presigned_url TEXT", migration)
        self.assertNotIn("file_ticket TEXT", migration)


class MediaTicketRecoveryTests(unittest.TestCase):
    def test_recovery_polls_persisted_ticket_even_when_put_ack_was_not_committed_and_finalizes_confirmed_receipt(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"r" * 32).decode(), key_id="recovery-key")
        identity = {"authorization_id": "a" * 64, "image_hash": "b" * 64}
        envelope = cipher.encrypt("opaque-ticket", identity=identity)
        row = {
            **identity, "quota_reservation_id": "quota:1", "draft_hash": "c" * 64,
            "owner_token": "d" * 64, "fencing_token": 4,
            "encrypted_ticket": envelope, "key_id": "recovery-key",
            "put_acknowledged_at": None,
        }
        class Store:
            def load_recoverable_media_uploads(self, *, limit):
                self.limit = limit
                return [row]
            def save_media_upload_receipt(self, **values):
                self.receipt = values
        store = Store(); calls = []
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=cipher, api_key="api-key", limit=3,
            poll_fn=lambda key, ticket: calls.append((key, ticket)) or "https://bin.bnbstatic.com/recovered.png",
        )
        self.assertEqual(result, {"checked": 1, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 0})
        self.assertEqual(calls, [("api-key", "opaque-ticket")])
        self.assertEqual(store.limit, 3)
        self.assertEqual(store.receipt["fencing_token"], 4)
        self.assertEqual(store.receipt["image_url"], "https://bin.bnbstatic.com/recovered.png")

    def test_recovery_pending_ticket_does_not_write_receipt_or_repeat_put(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"s" * 32).decode(), key_id="recovery-key")
        identity = {"authorization_id": "e" * 64, "image_hash": "f" * 64}
        row = {**identity, "quota_reservation_id": "quota:2", "draft_hash": "1" * 64,
               "owner_token": "2" * 64, "fencing_token": 1,
               "encrypted_ticket": cipher.encrypt("pending-ticket", identity=identity)}
        class Store:
            def load_recoverable_media_uploads(self, *, limit): return [row]
            def save_media_upload_receipt(self, **values): self.fail = True
        store = Store(); calls = []
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=cipher, api_key="api-key",
            poll_fn=lambda key, ticket: calls.append(ticket) or None,
        )
        self.assertEqual(result["pending"], 1)
        self.assertEqual(calls, ["pending-ticket"])
        self.assertFalse(hasattr(store, "fail"))

    def test_decryption_error_is_counted_and_later_ticket_is_still_reconciled(self):
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        rows = [
            {"authorization_id": "a" * 64, "image_hash": "1" * 64,
             "quota_reservation_id": "quota:bad", "draft_hash": "b" * 64,
             "owner_token": "c" * 64, "fencing_token": 1, "encrypted_ticket": {"bad": True}},
            {"authorization_id": "d" * 64, "image_hash": "2" * 64,
             "quota_reservation_id": "quota:good", "draft_hash": "e" * 64,
             "owner_token": "f" * 64, "fencing_token": 2, "encrypted_ticket": {"good": True}},
        ]

        class Cipher:
            def decrypt(self, envelope, *, identity):
                if envelope.get("bad"):
                    raise ValueError("ticket key unavailable")
                return "good-ticket"

        class Store:
            def load_recoverable_media_uploads(self, *, limit):
                return rows
            def save_media_upload_receipt(self, **values):
                self.receipt = values

        store = Store()
        polled = []
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=Cipher(), api_key="api-key", limit=5,
            poll_fn=lambda key, ticket: polled.append(ticket) or "https://bin.bnbstatic.com/good.png",
        )

        self.assertEqual(result, {
            "checked": 2, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 1,
        })
        self.assertEqual(polled, ["good-ticket"])
        self.assertEqual(store.receipt["authorization_id"], "d" * 64)

    def test_receipt_persistence_error_is_counted_and_later_ticket_is_still_reconciled(self):
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        rows = [
            {"authorization_id": "a" * 64, "image_hash": "1" * 64,
             "quota_reservation_id": "quota:first", "draft_hash": "b" * 64,
             "owner_token": "c" * 64, "fencing_token": 1, "encrypted_ticket": {"ticket": "first"}},
            {"authorization_id": "d" * 64, "image_hash": "2" * 64,
             "quota_reservation_id": "quota:second", "draft_hash": "e" * 64,
             "owner_token": "f" * 64, "fencing_token": 2, "encrypted_ticket": {"ticket": "second"}},
        ]

        class Cipher:
            def decrypt(self, envelope, *, identity):
                return envelope["ticket"]

        class Store:
            def load_recoverable_media_uploads(self, *, limit):
                return rows
            def save_media_upload_receipt(self, **values):
                if values["authorization_id"] == "a" * 64:
                    raise RuntimeError("receipt persistence unavailable")
                self.receipts = getattr(self, "receipts", []) + [values]

        store = Store()
        polled = []
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=Cipher(), api_key="api-key", limit=5,
            poll_fn=lambda key, ticket: polled.append(ticket) or "https://bin.bnbstatic.com/ok.png",
        )

        self.assertEqual(result, {
            "checked": 2, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 1,
        })
        self.assertEqual(polled, ["first", "second"])
        self.assertEqual(len(store.receipts), 1)
        self.assertEqual(store.receipts[0]["authorization_id"], "d" * 64)

    def test_key_id_mismatch_is_counted_and_later_ticket_is_still_reconciled(self):
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        rows = [
            {"authorization_id": "a" * 64, "image_hash": "1" * 64,
             "quota_reservation_id": "quota:old", "draft_hash": "b" * 64,
             "owner_token": "c" * 64, "fencing_token": 1,
             "encrypted_ticket": {"key_id": "old-key"}, "key_id": "database-old-key"},
            {"authorization_id": "d" * 64, "image_hash": "2" * 64,
             "quota_reservation_id": "quota:active", "draft_hash": "e" * 64,
             "owner_token": "f" * 64, "fencing_token": 2,
             "encrypted_ticket": {"key_id": "active-key"}, "key_id": "active-key"},
        ]

        class Cipher:
            def decrypt(self, envelope, *, identity):
                return "ticket-" + envelope["key_id"]

        class Store:
            def load_recoverable_media_uploads(self, *, limit):
                return rows
            def save_media_upload_receipt(self, **values):
                self.receipt = values

        store = Store()
        polled = []
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=Cipher(), api_key="api-key", limit=5,
            poll_fn=lambda key, ticket: polled.append(ticket) or "https://bin.bnbstatic.com/active.png",
        )

        self.assertEqual(result, {
            "checked": 2, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 1,
        })
        self.assertEqual(polled, ["ticket-active-key"])
        self.assertEqual(store.receipt["authorization_id"], "d" * 64)


class PostgresMediaTicketSqlContractTests(unittest.TestCase):
    class Cursor:
        def __init__(self, row=None, rows=None): self.row, self.rows = row, rows or []
        def fetchone(self): return self.row
        def fetchall(self): return self.rows
    class Connection:
        def __init__(self, cursor=None): self.cursor=cursor or PostgresMediaTicketSqlContractTests.Cursor({"authorization_id":"a"*64}) ; self.calls=[]
        def transaction(self):
            from contextlib import nullcontext
            return nullcontext()
        def execute(self, query, params=None): self.calls.append((query,params)); return self.cursor

    def test_ticket_persistence_requires_claimed_owner_and_stores_only_envelope(self):
        from layer1.publication_postgres import PostgresPublicationStore
        store=object.__new__(PostgresPublicationStore); store.conn=self.Connection()
        envelope={"version":1,"algorithm":"AES-256-GCM","key_id":"key-1","nonce":"bm9uY2U=","ciphertext":"Y2lwaGVydGV4dA=="}
        result=store.save_media_upload_ticket(authorization_id="a"*64,image_hash="b"*64,
            owner_token="c"*64,fencing_token=2,encrypted_ticket=envelope,key_id="key-1")
        query,params=store.conn.calls[0]
        self.assertTrue(result); self.assertIn("state='CLAIMED'",query); self.assertIn("state='TICKET_ISSUED'",query)
        self.assertNotIn("secret-ticket",str(params)); self.assertIn("AES-256-GCM",str(params))

    def test_put_start_transition_requires_ticket_issued_state(self):
        from layer1.publication_postgres import PostgresPublicationStore
        store=object.__new__(PostgresPublicationStore); store.conn=self.Connection()
        result=store.mark_media_upload_started(authorization_id="a"*64,image_hash="b"*64,owner_token="c"*64,fencing_token=2)
        query,_=store.conn.calls[0]
        self.assertTrue(result); self.assertIn("state='TICKET_ISSUED'",query); self.assertIn("encrypted_ticket IS NOT NULL",query)

    def test_recovery_query_includes_unacknowledged_puts_for_status_reconciliation(self):
        from layer1.publication_postgres import PostgresPublicationStore
        envelope={"version":1,"algorithm":"AES-256-GCM","key_id":"key-1","nonce":"bm9uY2U=","ciphertext":"Y2lwaGVydGV4dA=="}
        row={"authorization_id":"a"*64,"image_hash":"b"*64,"quota_reservation_id":"q",
             "draft_hash":"c"*64,"owner_token":"d"*64,"fencing_token":3,
             "encrypted_ticket":envelope,"ticket_key_id":"key-1","ticket_issued_at":"2026-11-29T00:00:00+00:00",
             "put_acknowledged_at":None}
        store=object.__new__(PostgresPublicationStore); store.conn=self.Connection(self.Cursor(rows=[row]))
        rows=store.load_recoverable_media_uploads(limit=5)
        query,params=store.conn.calls[0]
        self.assertEqual(len(rows),1); self.assertNotIn("put_acknowledged_at IS NOT NULL",query)
        self.assertIsNone(rows[0]["put_acknowledged_at"])
        self.assertIn("state='UPLOAD_IN_FLIGHT'",query); self.assertEqual(params,(5,))

    def test_recoverable_query_preserves_malformed_ticket_for_per_row_error_handling(self):
        from layer1.publication_postgres import PostgresPublicationStore

        rows = [
            {"authorization_id": "a" * 64, "image_hash": "b" * 64,
             "quota_reservation_id": "quota:bad", "draft_hash": "c" * 64,
             "owner_token": "d" * 64, "fencing_token": 1,
             "encrypted_ticket": "not-json", "ticket_key_id": "old-key",
             "ticket_issued_at": "2026-11-29T00:00:00+00:00", "put_acknowledged_at": None},
            {"authorization_id": "e" * 64, "image_hash": "f" * 64,
             "quota_reservation_id": "quota:good", "draft_hash": "1" * 64,
             "owner_token": "2" * 64, "fencing_token": 2,
             "encrypted_ticket": {"version": 1, "algorithm": "AES-256-GCM", "key_id": "active-key"},
             "ticket_key_id": "active-key",
             "ticket_issued_at": "2026-11-29T00:00:00+00:00", "put_acknowledged_at": None},
        ]
        store = object.__new__(PostgresPublicationStore)
        store.conn = self.Connection(self.Cursor(rows=rows))

        recovered = store.load_recoverable_media_uploads(limit=5)

        self.assertEqual(len(recovered), 2)
        self.assertEqual(recovered[0]["encrypted_ticket"], "not-json")
        self.assertEqual(recovered[0]["key_id"], "old-key")
        self.assertEqual(recovered[1]["encrypted_ticket"]["key_id"], "active-key")


class MediaRecoveryWorkflowContractTests(unittest.TestCase):
    def test_recovery_workflow_uses_immutable_actions_and_no_persisted_checkout_token(self):
        import re
        from pathlib import Path

        workflow = Path('.github/workflows/media-upload-recovery.yml').read_text()
        action_refs = re.findall(r'^\s+uses:\s+([^\s]+)$', workflow, flags=re.MULTILINE)
        self.assertEqual(len(action_refs), 2)
        self.assertTrue(all(re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}', ref)
                            for ref in action_refs), action_refs)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('permissions:\n  contents: read', workflow)
        self.assertIn('MEDIA_RECOVERY_ENABLED: ${{ vars.MEDIA_RECOVERY_ENABLED }}', workflow)
        self.assertIn('POSTGRES_ALLOWED_HOST: ${{ vars.POSTGRES_ALLOWED_HOST }}', workflow)
        self.assertIn('python scripts/recover_media_upload_tickets.py --limit 5', workflow)

    def test_recovery_script_uses_the_short_budget_status_poller(self):
        from pathlib import Path

        script = Path('scripts/recover_media_upload_tickets.py').read_text()
        self.assertIn('poll_fn=ImageUploader().poll_media_upload_ticket_for_recovery', script)

    def test_recovery_runtime_declares_image_engine_import_dependency(self):
        from pathlib import Path

        requirements = Path('requirements-onchain-postgres.txt').read_text()
        self.assertRegex(requirements, r'(?m)^Pillow(?:[<=>!~].*)?$')
        self.assertIn('-r requirements-announcement-importer.txt', requirements)

class MediaTicketKeyringTests(unittest.TestCase):
    def test_keyring_encrypts_with_active_key_and_decrypts_previous_key(self):
        import base64
        import json
        from layer1.media_ticket_crypto import media_ticket_cipher_from_env

        old = base64.b64encode(b"o" * 32).decode("ascii")
        new = base64.b64encode(b"n" * 32).decode("ascii")
        old_cipher = media_ticket_cipher_from_env({
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY": old,
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID": "key-2026-01",
        })
        identity = {"authorization_id": "a" * 64, "image_hash": "b" * 64}
        old_envelope = old_cipher.encrypt("old-ticket", identity=identity)
        keyring = media_ticket_cipher_from_env({
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS": json.dumps({
                "key-2026-01": old, "key-2026-02": new,
            }),
            "BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID": "key-2026-02",
        })
        new_envelope = keyring.encrypt("new-ticket", identity=identity)
        self.assertEqual(new_envelope["key_id"], "key-2026-02")
        self.assertEqual(keyring.decrypt(old_envelope, identity=identity), "old-ticket")
        self.assertEqual(keyring.decrypt(new_envelope, identity=identity), "new-ticket")

    def test_keyring_fails_closed_for_unknown_key_and_invalid_configuration(self):
        import base64
        import json
        from layer1.media_ticket_crypto import media_ticket_cipher_from_env

        key = base64.b64encode(b"z" * 32).decode("ascii")
        identity = {"authorization_id": "a" * 64, "image_hash": "b" * 64}
        cipher = media_ticket_cipher_from_env({
            "BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS": json.dumps({"known": key}),
            "BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID": "known",
        })
        envelope = {"version": 1, "algorithm": "AES-256-GCM", "key_id": "retired", "nonce": "AA==", "ciphertext": "AA=="}
        with self.assertRaisesRegex(ValueError, "unknown"):
            cipher.decrypt(envelope, identity=identity)
        with self.assertRaisesRegex(ValueError, "active"):
            media_ticket_cipher_from_env({
                "BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS": json.dumps({"known": key}),
                "BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID": "missing",
            })
        with self.assertRaises(ValueError):
            media_ticket_cipher_from_env({
                "BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS": json.dumps({"known": "bad"}),
                "BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID": "known",
            })
