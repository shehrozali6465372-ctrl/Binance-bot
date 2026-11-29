import io
import json
import unittest
from unittest.mock import patch


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def response(payload):
    return FakeResponse(json.dumps(payload).encode("utf-8"))


class MediaTicketPollOutcomeTests(unittest.TestCase):
    def setUp(self):
        from image_engine import ImageUploader
        self.uploader = object.__new__(ImageUploader)

    def test_provider_status_two_is_terminal_failure_not_pending(self):
        from layer1.media_ticket_polling import MediaTicketPollResult
        payload = {"code": "000000", "data": {"status": 2, "failedReason": "provider rejected media"}}
        with patch("image_engine._open_without_redirect", return_value=response(payload)) as opener:
            result = self.uploader.poll_media_upload_ticket_for_recovery("key", "ticket")
        self.assertEqual(result, MediaTicketPollResult.failed("PROVIDER_REPORTED_FAILURE"))
        self.assertEqual(opener.call_count, 1)

    def test_processing_status_exhaustion_is_pending(self):
        from layer1.media_ticket_polling import MediaTicketPollResult
        pending_payload = {"code": "000000", "data": {"status": 0}}
        with patch("image_engine._open_without_redirect", side_effect=lambda *_args, **_kwargs: response(pending_payload)) as opener:
            with patch("time.sleep") as sleep:
                result = self.uploader.poll_media_upload_ticket_for_recovery("key", "ticket")
        self.assertEqual(result, MediaTicketPollResult.pending("POLL_BUDGET_EXHAUSTED"))
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_transport_errors_are_distinguished_from_pending(self):
        import urllib.error
        from layer1.media_ticket_polling import MediaTicketPollResult
        error = urllib.error.URLError("offline")
        with patch("image_engine._open_without_redirect", side_effect=error) as opener:
            with patch("time.sleep"):
                result = self.uploader.poll_media_upload_ticket_for_recovery("key", "ticket")
        self.assertEqual(result, MediaTicketPollResult.error("POLL_REQUEST_FAILED"))
        self.assertEqual(opener.call_count, 3)

    def test_invalid_recovery_ticket_is_reported_without_network_access(self):
        from layer1.media_ticket_polling import MediaTicketPollResult
        with patch("image_engine._open_without_redirect") as opener:
            result = self.uploader.poll_media_upload_ticket_for_recovery("key", " " )
        self.assertEqual(result, MediaTicketPollResult.error("INVALID_TICKET"))
        opener.assert_not_called()

    def test_legacy_upload_poller_keeps_optional_string_contract(self):
        payload = {"code": "000000", "data": {"status": 2, "failedReason": "provider rejected"}}
        with patch("image_engine._open_without_redirect", return_value=response(payload)):
            result = self.uploader._poll_image_status("key", "ticket", max_retries=3, poll_interval=0)
        self.assertIsNone(result)

    def test_success_requires_and_returns_provider_image_url(self):
        from layer1.media_ticket_polling import MediaTicketPollResult
        payload = {"code": "000000", "data": {"status": 1, "imageUrl": "https://bin.bnbstatic.com/image.png"}}
        with patch("image_engine._open_without_redirect", return_value=response(payload)):
            result = self.uploader.poll_media_upload_ticket_for_recovery("key", "ticket")
        self.assertEqual(result, MediaTicketPollResult.completed("https://bin.bnbstatic.com/image.png"))

    def test_success_without_image_url_is_a_poll_error(self):
        from layer1.media_ticket_polling import MediaTicketPollResult
        payload = {"code": "000000", "data": {"status": 1, "imageUrl": ""}}
        with patch("image_engine._open_without_redirect", return_value=response(payload)):
            result = self.uploader.poll_media_upload_ticket_for_recovery("key", "ticket")
        self.assertEqual(result, MediaTicketPollResult.error("SUCCESS_RESPONSE_MISSING_IMAGE_URL"))

    def test_recovery_counts_failed_pending_and_transport_errors_without_receipts(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        from layer1.media_ticket_polling import MediaTicketPollResult
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"z" * 32).decode(), key_id="poll-key")
        rows = []
        for index in range(3):
            identity = {"authorization_id": str(index + 1) * 64, "image_hash": str(index + 4) * 64}
            rows.append({**identity, "quota_reservation_id": f"quota:{index}", "draft_hash": str(index + 7) * 64,
                         "owner_token": str(index + 1) * 64, "fencing_token": index + 1,
                         "encrypted_ticket": cipher.encrypt(f"ticket:{index}", identity=identity)})

        class Store:
            def __init__(self): self.failed_intents = []
            def load_recoverable_media_uploads(self, *, limit):
                return rows
            def mark_media_upload_failed(self, **values):
                self.failed_intents.append(values)
                return True
            def save_media_upload_receipt(self, **values):
                self.fail("non-completed poll result must not write a receipt")

        outcomes = iter((
            MediaTicketPollResult.failed("PROVIDER_REPORTED_FAILURE"),
            MediaTicketPollResult.pending("POLL_BUDGET_EXHAUSTED"),
            MediaTicketPollResult.error("POLL_REQUEST_FAILED"),
        ))
        store = Store()
        result = reconcile_in_flight_media_uploads(
            store=store, cipher=cipher, api_key="key", poll_fn=lambda *_: next(outcomes),
        )
        self.assertEqual(result, {"checked": 3, "completed": 0, "pending": 1, "failed": 1, "poll_errors": 1})
        self.assertEqual(store.failed_intents[0]["failure_code"], "PROVIDER_REPORTED_FAILURE")
        self.assertEqual(store.failed_intents[0]["fencing_token"], 1)

    def test_terminal_failure_fence_conflict_is_not_reported_as_persisted_failure(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        from layer1.media_ticket_polling import MediaTicketPollResult
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads
        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"x" * 32).decode(), key_id="poll-key")
        identity = {"authorization_id":"a"*64,"image_hash":"b"*64}
        row = {**identity,"quota_reservation_id":"quota:conflict","draft_hash":"c"*64,
               "owner_token":"d"*64,"fencing_token":4,
               "encrypted_ticket":cipher.encrypt("ticket:conflict",identity=identity)}
        class Store:
            def load_recoverable_media_uploads(self, *, limit): return [row]
            def mark_media_upload_failed(self, **values): return False
            def save_media_upload_receipt(self, **values): self.fail("failed ticket cannot write a receipt")
        result = reconcile_in_flight_media_uploads(
            store=Store(),cipher=cipher,api_key="key",
            poll_fn=lambda *_:MediaTicketPollResult.failed(),
        )
        self.assertEqual(result,{"checked":1,"completed":0,"pending":0,"failed":0,"poll_errors":1})

    def test_poll_exception_is_counted_and_does_not_abort_other_tickets(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        from layer1.media_ticket_polling import MediaTicketPollResult
        from layer1.media_ticket_recovery import reconcile_in_flight_media_uploads

        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"y" * 32).decode(), key_id="poll-key")
        rows = []
        for index in range(2):
            identity = {"authorization_id": str(index + 1) * 64, "image_hash": str(index + 3) * 64}
            rows.append({**identity, "quota_reservation_id": f"quota:{index}", "draft_hash": str(index + 5) * 64,
                         "owner_token": str(index + 1) * 64, "fencing_token": index + 1,
                         "encrypted_ticket": cipher.encrypt(f"ticket:{index}", identity=identity)})

        class Store:
            def load_recoverable_media_uploads(self, *, limit):
                return rows
            def mark_media_upload_failed(self, **values):
                return True
            def save_media_upload_receipt(self, **values):
                self.receipt = values

        calls = []
        def poll(*_):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("temporary network failure")
            return MediaTicketPollResult.completed("https://bin.bnbstatic.com/image.png")

        store = Store()
        result = reconcile_in_flight_media_uploads(store=store, cipher=cipher, api_key="key", poll_fn=poll)
        self.assertEqual(result, {"checked": 2, "completed": 1, "pending": 0, "failed": 0, "poll_errors": 1})
        self.assertEqual(len(calls), 2)
        self.assertEqual(store.receipt["image_url"], "https://bin.bnbstatic.com/image.png")

    def test_recovery_script_fails_job_on_terminal_or_poll_error(self):
        from scripts.recover_media_upload_tickets import recovery_result_exit_code
        self.assertEqual(recovery_result_exit_code({"failed": 0, "poll_errors": 0}), 0)
        self.assertEqual(recovery_result_exit_code({"failed": 1, "poll_errors": 0}), 1)
        self.assertEqual(recovery_result_exit_code({"failed": 0, "poll_errors": 1}), 1)


if __name__ == "__main__":
    unittest.main()
