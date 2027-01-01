import base64
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import main

from image_engine import (
    CloudflareImageArtifact, CloudflareWorkersAIImageGenerator, ImageComposer,
    ImageIntelligenceEngine, ImageUploader, should_generate_image,
    should_upload_image, upload_authorized_image,
)
from layer1.visual_quality import VisualQualityEngine


class FakeResponse:
    status = 200

    def __init__(self, body, content_type="application/json"):
        self.body = body
        self.headers = {"Content-Type": content_type, "cf-ray": "test-ray-123"}

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def png_bytes():
    import io
    output = io.BytesIO()
    Image.new("RGB", (512, 512), "navy").save(output, format="PNG")
    return output.getvalue()


class CloudflareWorkersAIImageGeneratorTests(unittest.TestCase):
    def test_media_upload_requires_valid_authorization_for_exact_draft_and_image(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:test"
            content_hash = "c" * 64

            def __init__(self, valid=True, reasons=()):
                self.valid = valid
                self.reasons = reasons
                self.checked = False

            def verify_integrity(self):
                return self.valid

            def validate_for_submission(self, **kwargs):
                self.checked = True
                self.kwargs = kwargs
                return self.reasons

        calls = []
        receipts = []
        auth = Authorization()
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(png_bytes())
            image_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
            url = upload_authorized_image(
                authorization=auth, dry_run=False, image_path=str(image_path),
                api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                content="verified content", image_hashes=[image_hash],
                visual_validation_check=lambda draft_hash, checked_hash: True,
                media_receipt_store=lambda **values: receipts.append(values),
                media_receipt_loader=lambda authorization_id, image_hash: None,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
                publisher_enabled=True,
                upload_fn=lambda path, key: calls.append((Path(path).read_bytes(), key))
                or "https://bin.bnbstatic.com/image",
            )
            self.assertEqual(url, "https://bin.bnbstatic.com/image")
            self.assertTrue(auth.checked)
            self.assertEqual(auth.kwargs["image_hashes"], [image_hash])
            self.assertEqual(calls, [(png_bytes(), "test-key")])
            self.assertEqual(receipts[0]["authorization_id"], auth.authorization_id)
            self.assertEqual(receipts[0]["image_hash"], image_hash)

    def test_media_upload_rechecks_latest_visual_validation_before_external_side_effect(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:url-validation"
            content_hash = "c" * 64

            def verify_integrity(self):
                return True

            def validate_for_submission(self, **kwargs):
                return ()

        approved_bytes = b"approved-image"
        image_hash = hashlib.sha256(approved_bytes).hexdigest()
        upload_calls = []
        validation_checks = []
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(approved_bytes)

            def latest_visual_validation(draft_hash, checked_image_hash):
                validation_checks.append((draft_hash, checked_image_hash))
                return False  # a newer persisted REJECT superseded authorization-time PASS

            with self.assertRaisesRegex(ValueError, "latest persisted visual validation is not current PASS"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False,
                    publisher_enabled=True, image_path=str(image_path),
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="verified content", image_hashes=[image_hash],
                    visual_validation_check=latest_visual_validation,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=lambda authorization_id, image_hash: None,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: upload_calls.append(path)
                    or "https://bin.bnbstatic.com/image",
                )
        self.assertEqual(len(validation_checks), 1)
        self.assertEqual(validation_checks[0][1], image_hash)
        self.assertEqual(upload_calls, [])

    def test_media_upload_uses_verified_snapshot_if_source_changes_during_upload(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:test"
            content_hash = "c" * 64

            def verify_integrity(self):
                return True

            def validate_for_submission(self, **kwargs):
                return ()

        approved_bytes = b"approved-image"
        image_hash = hashlib.sha256(approved_bytes).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(approved_bytes)
            uploaded_bytes = []

            def upload(snapshot_path, api_key):
                image_path.write_bytes(b"replaced-after-check")
                uploaded_bytes.append(Path(snapshot_path).read_bytes())
                return "https://bin.bnbstatic.com/image"

            result = upload_authorized_image(
                authorization=Authorization(), dry_run=False,
                publisher_enabled=True, image_path=str(image_path),
                api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                content="verified content", image_hashes=[image_hash],
                visual_validation_check=lambda draft_hash, checked_hash: True,
                media_receipt_store=lambda **values: None,
                media_receipt_loader=lambda authorization_id, image_hash: None,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
                upload_fn=upload,
            )
            self.assertEqual(result, "https://bin.bnbstatic.com/image")
            self.assertEqual(uploaded_bytes, [approved_bytes])

    def test_media_upload_rejects_oversized_replacement_before_upload(self):
        class Authorization:
            def verify_integrity(self):
                return True

            def validate_for_submission(self, **kwargs):
                return ()

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "oversized.png"
            with image_path.open("wb") as handle:
                handle.truncate(10 * 1024 * 1024 + 1)
            upload_calls = []
            with self.assertRaisesRegex(ValueError, "authorized image file exceeds the 10 MiB limit"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False,
                    publisher_enabled=True, image_path=str(image_path),
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="verified content", image_hashes=["a" * 64],
                    visual_validation_check=lambda draft_hash, checked_hash: True,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=lambda authorization_id, image_hash: None,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: upload_calls.append(path)
                    or "https://bin.bnbstatic.com/image",
                )
            self.assertEqual(upload_calls, [])

    def test_media_upload_rejects_file_replaced_after_authorization_hashing(self):
        class Authorization:
            image_hashes = (hashlib.sha256(b"approved-image").hexdigest(),)

            def verify_integrity(self):
                return True

            def validate_for_submission(self, **kwargs):
                return ()

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(b"tampered-image")
            upload_calls = []
            with self.assertRaisesRegex(ValueError, "image file bytes do not match the authorized image hash"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False,
                    publisher_enabled=True, image_path=str(image_path),
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="verified content",
                    image_hashes=[hashlib.sha256(b"approved-image").hexdigest()],
                    visual_validation_check=lambda draft_hash, checked_hash: True,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=lambda authorization_id, image_hash: None,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: upload_calls.append(Path(path).read_bytes())
                    or "https://bin.bnbstatic.com/image",
                )
            self.assertEqual(upload_calls, [])

    def test_legacy_github_repository_upload_paths_are_disabled_without_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_cwd = os.getcwd()
            try:
                os.chdir(directory)
                image_path = Path(directory) / "image.png"
                image_path.write_bytes(png_bytes())
                uploader = ImageUploader()
                with patch.dict(os.environ, {
                    "GH_TOKEN": "test-github-token",
                    "GITHUB_TOKEN": "",
                    "GITHUB_REPOSITORY": "owner/repo",
                    "GITHUB_ACTIONS": "true",
                    "GITHUB_REF": "refs/heads/main",
                }, clear=False), patch("subprocess.run") as git_run, patch(
                    "image_engine._open_without_redirect"
                ) as api_open, patch("image_engine.urllib.request.urlopen") as unsafe_open:
                    self.assertIsNone(uploader.binance_square_upload(image_path))
                    self.assertEqual(uploader.upload(image_path), (None, False))
                    self.assertIsNone(uploader._github_api_upload(image_path))
                    self.assertIsNone(uploader._git_push_image(image_path))
                    git_run.assert_not_called()
                    api_open.assert_not_called()
                    unsafe_open.assert_not_called()
                self.assertFalse((Path(directory) / "images" / "image.png").exists())
            finally:
                os.chdir(previous_cwd)

    def test_binance_media_transport_refuses_http_redirects(self):
        from urllib.request import Request
        from image_engine import _NoRedirectHandler
        handler = _NoRedirectHandler()
        request = Request("https://bucket.s3.amazonaws.com/object.png?sig=opaque")
        self.assertIsNone(handler.redirect_request(
            request, None, 307, "Temporary Redirect", {}, "https://evil.example/object.png",
        ))

    def test_binance_presigned_storage_url_allowlist_rejects_ssrf_targets(self):
        valid = (
            "https://bucket.s3.amazonaws.com/object.png?X-Amz-Signature=opaque",
            "https://bucket.s3.ap-southeast-1.amazonaws.com/object.png?X-Amz-Signature=opaque",
            "https://storage.binance.com/object.png?signature=opaque",
        )
        invalid = (
            "http://bucket.s3.amazonaws.com/object.png?sig=x",
            "https://attacker.amazonaws.com/object.png?sig=x",
            "https://evil.example/object.png?sig=x",
            "https://127.0.0.1/object.png?sig=x",
            "https://user:pass@bucket.s3.amazonaws.com/object.png?sig=x",
            "https://bucket.s3.amazonaws.com:8443/object.png?sig=x",
            "https://bucket.s3.amazonaws.com/object.png",
        )
        for value in valid:
            with self.subTest(value=value):
                self.assertTrue(ImageUploader._is_allowed_presigned_upload_url(value))
        for value in invalid:
            with self.subTest(value=value):
                self.assertFalse(ImageUploader._is_allowed_presigned_upload_url(value))

    def test_presigned_binary_upload_rejects_oversized_file_before_network(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "oversized.png"
            with image_path.open("wb") as handle:
                handle.truncate(10 * 1024 * 1024 + 1)
            uploader = ImageUploader()
            with patch("image_engine._open_without_redirect") as opener:
                self.assertFalse(uploader._upload_to_presigned_url(
                    image_path, "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                ))
            opener.assert_not_called()

    def test_presigned_binary_upload_accepts_only_http_200_or_201(self):
        class UploadResponse:
            def __init__(self, status):
                self.status = status
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(png_bytes())
            uploader = ImageUploader()
            for status in (200, 201):
                with self.subTest(status=status):
                    with patch("image_engine._open_without_redirect", return_value=UploadResponse(status)):
                        self.assertTrue(uploader._upload_to_presigned_url(
                            image_path, "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                        ))
            for status in (202, 204, 302, 400, 500):
                with self.subTest(status=status):
                    with patch("image_engine._open_without_redirect", return_value=UploadResponse(status)):
                        self.assertFalse(uploader._upload_to_presigned_url(
                            image_path, "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                        ))

    def test_binance_media_pipeline_polls_only_after_confirmed_storage_put(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(png_bytes())
            uploader = ImageUploader()
            order = []
            with patch.object(uploader, "_request_presigned_url", side_effect=lambda *args: order.append("presign") or {
                "presignedUrl": "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                "fileTicket": "ticket-123",
            }), patch.object(uploader, "_upload_to_presigned_url", side_effect=lambda *args: order.append("put") or True), patch.object(
                uploader, "_poll_image_status", side_effect=lambda *args: order.append("poll") or "https://bin.bnbstatic.com/image/123.png",
            ):
                result = uploader.binance_media_upload(image_path, "test-square-key")
            self.assertEqual(result, "https://bin.bnbstatic.com/image/123.png")
            self.assertEqual(order, ["presign", "put", "poll"])

    def test_binance_media_pipeline_never_polls_after_unconfirmed_storage_put(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(png_bytes())
            uploader = ImageUploader()
            with patch.object(uploader, "_request_presigned_url", return_value={
                "presignedUrl": "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                "fileTicket": "ticket-123",
            }), patch.object(uploader, "_upload_to_presigned_url", return_value=False), patch.object(
                uploader, "_poll_image_status",
            ) as poll:
                result = uploader.binance_media_upload(image_path, "test-square-key")
            self.assertIsNone(result)
            poll.assert_not_called()

    def test_recovery_ticket_poll_has_a_bounded_three_attempt_budget(self):
        uploader = ImageUploader()
        with patch.object(uploader, "_poll_image_status", return_value=None) as poll:
            result = uploader.poll_media_upload_ticket_for_recovery("test-square-key", "ticket-123")
        self.assertIsNone(result)
        poll.assert_called_once_with(
            "test-square-key", "ticket-123", max_retries=3, poll_interval=3, detailed=True,
        )

    def test_final_media_url_must_be_binance_cdn_host(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:url-validation"
            content_hash = "c" * 64

            def verify_integrity(self):
                return True
            def validate_for_submission(self, **kwargs):
                return ()
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(png_bytes())
            image_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "allowlisted Binance CDN"):
                upload_authorized_image(
                    publisher_enabled=True,
                    authorization=Authorization(), dry_run=False,
                    image_path=str(image_path), api_key="test-key",
                    symbol="ABC", asset_id="coingecko:abc", content="verified",
                    image_hashes=[image_hash],
                    visual_validation_check=lambda draft_hash, checked_hash: True,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=lambda authorization_id, image_hash: None,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: "https://evil.example/image.png",
                )

    def test_media_upload_fails_closed_without_authorization_or_on_hash_mismatch(self):
        calls = []
        upload = lambda path, key: calls.append((path, key)) or "https://binance.example/image"
        with self.assertRaisesRegex(ValueError, "authorization is required"):
            upload_authorized_image(
                authorization=None, dry_run=False, image_path="/tmp/image.png",
                api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                content="content", image_hashes=["a" * 64], upload_fn=upload,
                media_receipt_loader=lambda authorization_id, image_hash: None,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
            publisher_enabled=True,
            )
        class RejectedAuthorization:
            def verify_integrity(self):
                return True
            def validate_for_submission(self, **kwargs):
                return ("IMAGE_ARTIFACT_CHANGED",)
        with self.assertRaisesRegex(ValueError, "IMAGE_ARTIFACT_CHANGED"):
            upload_authorized_image(
            publisher_enabled=True,
                authorization=RejectedAuthorization(), dry_run=False,
                image_path="/tmp/image.png", api_key="test-key",
                symbol="ABC", asset_id="coingecko:abc", content="content",
                image_hashes=["b" * 64], upload_fn=upload,
                media_receipt_loader=lambda authorization_id, image_hash: None,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
            )
        self.assertEqual(calls, [])

    def test_media_upload_is_forbidden_in_dry_run(self):
        self.assertFalse(should_upload_image(dry_run=True, image_path="/tmp/image.png"))
        self.assertFalse(should_upload_image(dry_run=False, image_path=None))
        self.assertFalse(should_upload_image(dry_run=False, image_path=""))
        self.assertTrue(should_upload_image(dry_run=False, image_path="/tmp/image.png"))

    def test_image_generation_is_skipped_in_dry_run(self):
        self.assertFalse(should_generate_image(dry_run=True))
        self.assertTrue(should_generate_image(dry_run=False))

    def test_dry_run_pipeline_does_not_instantiate_image_composer(self):
        config = SimpleNamespace(dry_run=True)
        with patch("main.ImageComposer") as composer_class:
            result = main._generate_post_image_for_run(
                config, {"symbol": "ABC"}, "verified draft",
            )
        self.assertIsNone(result)
        composer_class.assert_not_called()

    def test_live_pipeline_generates_image_through_composer(self):
        config = SimpleNamespace(dry_run=False)
        expected_path = Path("/tmp/authorized-live-image.png")
        with patch("main.ImageComposer") as composer_class:
            composer_class.return_value.generate_post_image.return_value = expected_path
            result = main._generate_post_image_for_run(
                config, {"symbol": "ABC"}, "verified draft",
            )
        self.assertEqual(result, expected_path)
        composer_class.return_value.generate_post_image.assert_called_once_with(
            coin={"symbol": "ABC"}, draft_content="verified draft",
        )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name) / "generated.png"
        self.image_bytes = png_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def generator(self, opener):
        return CloudflareWorkersAIImageGenerator(
            api_token="test-token", account_id="81d020cda41d9d2ac3b1af88fbe286f4",
            opener=opener,
        )

    def test_default_workers_ai_transport_rejects_redirects(self):
        with patch("image_engine._open_without_redirect", return_value=FakeResponse(self.image_bytes, "image/png")) as safe_open, patch(
            "image_engine.urllib.request.urlopen", side_effect=AssertionError("redirect-following transport used"),
        ):
            generator = CloudflareWorkersAIImageGenerator(
                api_token="test-token", account_id="81d020cda41d9d2ac3b1af88fbe286f4",
            )
            generator.generate("bounded test prompt", self.output)
        safe_open.assert_called_once()

    def test_multipart_direct_workers_ai_request_and_decodable_image(self):
        captured = {}

        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = request.data
            captured["timeout"] = timeout
            payload = json.dumps({
                "success": True,
                "result": {"image": base64.b64encode(self.image_bytes).decode("ascii")},
            }).encode()
            return FakeResponse(payload)

        result = self.generator(opener).generate(
            "Abstract crypto network illustration; no text or data.",
            self.output, width=512, height=512,
        )
        self.assertEqual(result.model, "@cf/black-forest-labs/flux-2-klein-4b")
        self.assertEqual(result.content_hash, hashlib.sha256(self.image_bytes).hexdigest())
        self.assertEqual((result.width, result.height), (512, 512))
        self.assertEqual(result.request_id, "test-ray-123")
        self.assertTrue(self.output.exists())
        self.assertIn("/ai/run/@cf/black-forest-labs/flux-2-klein-4b", captured["url"])
        self.assertIn("Bearer test-token", captured["headers"]["Authorization"])
        self.assertIn("multipart/form-data; boundary=", captured["headers"]["Content-type"])
        self.assertIn(b'name="prompt"', captured["body"])
        self.assertIn(b'name="width"', captured["body"])
        self.assertIn(b'name="height"', captured["body"])

    def test_limited_response_reader_enforces_size_before_returning_body(self):
        from image_engine import _read_limited_response
        read_sizes = []

        class Response:
            def read(self, size=-1):
                read_sizes.append(size)
                return b"x" * size

        with self.assertRaisesRegex(ValueError, "response body exceeds the 16-byte limit"):
            _read_limited_response(Response(), max_bytes=16)
        self.assertEqual(read_sizes, [17])

    def test_workers_ai_response_body_is_read_with_a_hard_size_limit(self):
        read_sizes = []

        class OversizedResponse(FakeResponse):
            def read(self, size=-1):
                read_sizes.append(size)
                if size < 0:
                    return b"x" * (20 * 1024 * 1024 + 1)
                return b"x" * min(size, 20 * 1024 * 1024 + 1)

        with self.assertRaisesRegex(ValueError, "oversized image data"):
            self.generator(lambda request, timeout: OversizedResponse(b"unused", "image/png")).generate(
                "prompt", self.output, width=512, height=512,
            )
        self.assertEqual(read_sizes, [20 * 1024 * 1024 + 1])
        self.assertFalse(self.output.exists())

    def test_oversized_decoded_image_is_rejected_before_pixel_loading(self):
        with patch("image_engine.MAX_DECODED_IMAGE_PIXELS", 100, create=True), patch.object(
            Image.Image, "load", side_effect=AssertionError("pixel decode must not run"),
        ):
            with self.assertRaisesRegex(ValueError, "pixel count"):
                self.generator(
                    lambda request, timeout: FakeResponse(self.image_bytes, "image/png")
                ).generate("prompt", self.output, width=512, height=512)
        self.assertFalse(self.output.exists())

    def test_missing_credentials_fail_before_network(self):
        generator = CloudflareWorkersAIImageGenerator(api_token="", account_id="")
        with patch("image_engine.urllib.request.urlopen") as opener:
            with self.assertRaisesRegex(ValueError, "credentials"):
                generator.generate("prompt", self.output)
        opener.assert_not_called()

    def test_api_failure_is_not_reported_as_image_success(self):
        payload = json.dumps({"success": False, "errors": [{"message": "model unavailable"}]}).encode()
        with self.assertRaisesRegex(RuntimeError, "Workers AI inference failed"):
            self.generator(lambda request, timeout: FakeResponse(payload)).generate("prompt", self.output)
        self.assertFalse(self.output.exists())

    def test_malformed_base64_is_rejected(self):
        payload = json.dumps({"success": True, "result": {"image": "not-base64!"}}).encode()
        with self.assertRaisesRegex(ValueError, "base64"):
            self.generator(lambda request, timeout: FakeResponse(payload)).generate("prompt", self.output)
        self.assertFalse(self.output.exists())

    def test_corrupt_image_bytes_are_rejected(self):
        payload = json.dumps({"success": True, "result": {
            "image": base64.b64encode(b"not-an-image").decode("ascii"),
        }}).encode()
        with self.assertRaisesRegex(ValueError, "decodable"):
            self.generator(lambda request, timeout: FakeResponse(payload)).generate("prompt", self.output)
        self.assertFalse(self.output.exists())


    def test_unsupported_image_format_is_rejected_before_verify_or_decode(self):
        class UnsupportedImage:
            format = "TIFF"
            size = (512, 512)

            def __init__(self):
                self.verify_calls = 0
                self.load_calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def verify(self):
                self.verify_calls += 1

            def load(self):
                self.load_calls += 1

        unsupported = UnsupportedImage()
        with patch("image_engine.Image.open", return_value=unsupported):
            with self.assertRaisesRegex(ValueError, "decodable image"):
                self.generator(
                    lambda request, timeout: FakeResponse(b"unsupported", "image/tiff")
                ).generate("prompt", self.output, width=512, height=512)
        self.assertEqual(unsupported.verify_calls, 0)
        self.assertEqual(unsupported.load_calls, 0)
        self.assertFalse(self.output.exists())

    def test_generated_image_format_must_match_output_extension(self):
        mismatch = Path(self.tmp.name) / "generated.jpg"
        with self.assertRaisesRegex(ValueError, "format does not match output extension"):
            self.generator(
                lambda request, timeout: FakeResponse(self.image_bytes, "image/png")
            ).generate("prompt", mismatch, width=512, height=512)
        self.assertFalse(mismatch.exists())

    def test_non_json_binary_image_response_is_supported(self):
        result = self.generator(
            lambda request, timeout: FakeResponse(self.image_bytes, "image/png")
        ).generate("prompt", self.output, width=512, height=512)
        self.assertEqual(result.format, "PNG")
        self.assertTrue(self.output.exists())


    def test_image_composer_uses_generic_ai_background_and_exact_draft_pair(self):
        import os
        old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            with patch("image_engine.CloudflareWorkersAIImageGenerator") as generator_class:
                def generate(prompt, output_path, width, height):
                    Image.new("RGB", (1024, 1024), "midnightblue").save(output_path, format="PNG")
                    return CloudflareImageArtifact(
                        path=Path(output_path), model=CloudflareWorkersAIImageGenerator.DEFAULT_MODEL,
                        content_hash=hashlib.sha256(Path(output_path).read_bytes()).hexdigest(),
                        byte_length=Path(output_path).stat().st_size, width=1024, height=1024,
                        format="PNG", request_id="cf-ray-compose",
                        generated_at="2026-11-14T00:00:00+00:00",
                    )
                generator_class.return_value.generate.side_effect = generate
                composer = ImageComposer()
                draft = "$ABC market update. #ABC #Write2Earn"
                path = composer.generate_post_image({
                    "symbol": "ABC", "asset_id": "coingecko:abc",
                    "price": 999999, "change_24h": 88, "turnover_ratio_pct": 12,
                    "entry": 100, "target1": 200, "stop": 50,
                }, draft_content=draft)
                self.assertIsNotNone(path)
                prompt = generator_class.return_value.generate.call_args.args[0]
                self.assertNotIn("ABC", prompt)
                self.assertNotIn("999999", prompt)
                self.assertNotIn("100", prompt)
                result = VisualQualityEngine().validate(
                    path, draft_content=draft, symbol="ABC", asset_id="coingecko:abc",
                )
                self.assertEqual(result.status, "PASS")
        finally:
            os.chdir(old_cwd)

    def test_dimensions_are_bounded_to_official_model_limits(self):
        with self.assertRaisesRegex(ValueError, "dimensions"):
            self.generator(lambda request, timeout: self.fail("must not call")).generate(
                "prompt", self.output, width=128, height=512,
            )
        with self.assertRaisesRegex(ValueError, "256 and 1920"):
            self.generator(lambda request, timeout: self.fail("must not call")).generate(
                "prompt", self.output, width=1921, height=512,
            )

    def test_legacy_renderer_never_invents_chart_history_when_history_is_missing(self):
        engine = ImageIntelligenceEngine()
        with patch.object(engine, "_draw_candlestick_chart") as draw_chart:
            image = engine._render_image(
                symbol="ABC", price=1.0, change=2.0, turnover_ratio_pct=1.2,
                market_cap=0, headline="MARKET UPDATE", reasons=["Evidence-backed update"],
                setup={"entry": "1", "target1": "2", "target2": "3", "stop": "0.5"},
                is_bullish=True, primary_color=(20, 180, 120), dim_color=(20, 40, 60),
                coin_history=None,
            )
        self.assertEqual(image.size, (1080, 1350))
        draw_chart.assert_not_called()


    def test_publisher_disabled_blocks_media_upload_before_authorization_or_network(self):
        calls = []
        with self.assertRaisesRegex(ValueError, "PUBLISHER_ENABLED"):
            upload_authorized_image(
                authorization=None, dry_run=False, publisher_enabled=False,
                image_path="/tmp/image.png", api_key="test-key",
                symbol="ABC", asset_id="coingecko:abc", content="content",
                image_hashes=["a" * 64],
                media_receipt_loader=lambda authorization_id, image_hash: None,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
                upload_fn=lambda path, key: calls.append((path, key)) or "https://bin.bnbstatic.com/image",
            )
        self.assertEqual(calls, [])


    def test_media_upload_reuses_exact_persisted_receipt_without_reuploading(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:recovery"
            content_hash = "c" * 64

            def verify_integrity(self):
                return True

            def validate_for_submission(self, **kwargs):
                return ()

        approved_bytes = b"approved-image-for-recovery"
        image_hash = hashlib.sha256(approved_bytes).hexdigest()
        existing_receipt = {
            "authorization_id": Authorization.authorization_id,
            "quota_reservation_id": Authorization.quota_reservation_id,
            "draft_hash": Authorization.content_hash,
            "image_hash": image_hash,
            "image_url": "https://bin.bnbstatic.com/media/recovered-image.png",
            "uploaded_at": "2026-11-28T12:00:00+00:00",
        }
        from layer1.media_upload_receipts import validate_media_upload_receipt
        existing_receipt = validate_media_upload_receipt(**existing_receipt)
        upload_calls = []
        receipt_writes = []
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(approved_bytes)
            result = upload_authorized_image(
                authorization=Authorization(), dry_run=False,
                publisher_enabled=True, image_path=str(image_path),
                api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                content="verified content", image_hashes=[image_hash],
                visual_validation_check=lambda draft_hash, checked_hash: True,
                media_receipt_store=lambda **values: receipt_writes.append(values),
                media_receipt_loader=lambda authorization_id, checked_hash: existing_receipt,
                media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                media_intent_start=lambda **values: True,
                upload_fn=lambda path, key: upload_calls.append(path)
                or "https://bin.bnbstatic.com/unexpected-new-upload.png",
            )
        self.assertEqual(result, existing_receipt["image_url"])
        self.assertEqual(upload_calls, [])
        self.assertEqual(receipt_writes, [])


    def test_media_upload_fails_closed_when_existing_receipt_identity_differs(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:exact"
            content_hash = "c" * 64
            def verify_integrity(self): return True
            def validate_for_submission(self, **kwargs): return ()

        approved_bytes = b"exact-authorized-image"
        image_hash = hashlib.sha256(approved_bytes).hexdigest()
        from layer1.media_upload_receipts import validate_media_upload_receipt
        wrong_receipt = validate_media_upload_receipt(
            authorization_id="d" * 64,
            quota_reservation_id=Authorization.quota_reservation_id,
            draft_hash=Authorization.content_hash, image_hash=image_hash,
            image_url="https://bin.bnbstatic.com/media/wrong-auth.png",
            uploaded_at="2026-11-28T12:00:00+00:00",
        )
        upload_calls = []
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(approved_bytes)
            with self.assertRaisesRegex(ValueError, "persisted media upload receipt"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False,
                    publisher_enabled=True, image_path=str(image_path),
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="verified content", image_hashes=[image_hash],
                    visual_validation_check=lambda draft_hash, checked_hash: True,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=lambda authorization_id, checked_hash: wrong_receipt,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: upload_calls.append(path)
                    or "https://bin.bnbstatic.com/should-not-upload.png",
                )
        self.assertEqual(upload_calls, [])

    def test_media_upload_fails_closed_when_receipt_recovery_store_is_unavailable(self):
        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:lookup"
            content_hash = "c" * 64
            def verify_integrity(self): return True
            def validate_for_submission(self, **kwargs): return ()

        approved_bytes = b"receipt-lookup-unavailable"
        image_hash = hashlib.sha256(approved_bytes).hexdigest()
        upload_calls = []
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "image.png"
            image_path.write_bytes(approved_bytes)
            def unavailable_loader(*args):
                raise OSError("synthetic local receipt store outage")
            with self.assertRaisesRegex(ValueError, "receipt recovery is unavailable"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False,
                    publisher_enabled=True, image_path=str(image_path),
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="verified content", image_hashes=[image_hash],
                    visual_validation_check=lambda draft_hash, checked_hash: True,
                    media_receipt_store=lambda **values: None,
                    media_receipt_loader=unavailable_loader,
                    media_intent_claim=lambda **values: {"status": "CLAIMED", "fencing_token": 1},
                    media_intent_start=lambda **values: True,
                    upload_fn=lambda path, key: upload_calls.append(path)
                    or "https://bin.bnbstatic.com/should-not-upload.png",
                )
        self.assertEqual(upload_calls, [])



class DurableMediaTicketLifecycleTests(unittest.TestCase):
    def test_staged_upload_persists_encrypted_ticket_before_put_and_ack_before_poll(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher

        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:staged"
            content_hash = "c" * 64
            def verify_integrity(self): return True
            def validate_for_submission(self, **kwargs): return ()

        image_bytes = png_bytes()
        image_hash = hashlib.sha256(image_bytes).hexdigest()
        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"z" * 32).decode(), key_id="test-key")
        events, saved, receipts = [], [], []
        def save_ticket(**values):
            saved.append(values)
            events.append("persist-ticket")
            return True
        def mark_started(**values):
            events.append("mark-put-in-flight")
            return True
        def put(path, url):
            events.append("put")
            self.assertEqual(Path(path).read_bytes(), image_bytes)
            return True
        def ack(**values):
            events.append("ack-put")
            return True
        def poll(key, ticket):
            events.append("poll")
            self.assertEqual(ticket, "opaque-provider-ticket")
            return "https://bin.bnbstatic.com/media/staged.png"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approved.png"
            path.write_bytes(image_bytes)
            result = upload_authorized_image(
                authorization=Authorization(), dry_run=False, publisher_enabled=True,
                image_path=str(path), api_key="test-api-key", symbol="ABC",
                asset_id="coingecko:abc", content="authorized text", image_hashes=[image_hash],
                visual_validation_check=lambda *_: True,
                media_receipt_store=lambda **values: receipts.append(values),
                media_receipt_loader=lambda *_: None,
                media_intent_claim=lambda **_: {"status":"CLAIMED","fencing_token":7},
                media_intent_start=mark_started, media_ticket_cipher=cipher,
                media_ticket_store=save_ticket, media_intent_put_ack=ack,
                presign_fn=lambda *_: {"presigned_url":"https://s3.us-east-1.amazonaws.com/bucket/object?sig=x", "file_ticket":"opaque-provider-ticket"},
                put_fn=put, poll_fn=poll, upload_fn=lambda *_: self.fail("legacy uploader must not run"),
            )
        self.assertEqual(result, "https://bin.bnbstatic.com/media/staged.png")
        self.assertEqual(events, ["persist-ticket", "mark-put-in-flight", "put", "ack-put", "poll"])
        self.assertEqual(len(saved), 1)
        self.assertNotIn("opaque-provider-ticket", str(saved[0]["encrypted_ticket"]))
        self.assertEqual(receipts[0]["image_hash"], image_hash)

    def test_staged_upload_never_puts_when_encrypted_ticket_persistence_fails(self):
        import base64
        from layer1.media_ticket_crypto import MediaTicketCipher
        class Authorization:
            authorization_id = "d" * 64; quota_reservation_id = "quota:no-put"; content_hash = "e" * 64
            def verify_integrity(self): return True
            def validate_for_submission(self, **kwargs): return ()
        image_bytes = png_bytes(); image_hash = hashlib.sha256(image_bytes).hexdigest()
        cipher = MediaTicketCipher.from_base64_key(base64.b64encode(b"q" * 32).decode(), key_id="test-key")
        puts = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approved.png"; path.write_bytes(image_bytes)
            with self.assertRaisesRegex(ValueError, "ticket persistence"):
                upload_authorized_image(
                    authorization=Authorization(), dry_run=False, publisher_enabled=True,
                    image_path=str(path), api_key="test-api-key", symbol="ABC", asset_id="coingecko:abc",
                    content="authorized text", image_hashes=[image_hash], visual_validation_check=lambda *_: True,
                    media_receipt_store=lambda **_: None, media_receipt_loader=lambda *_: None,
                    media_intent_claim=lambda **_: {"status":"CLAIMED","fencing_token":1},
                    media_intent_start=lambda **_: self.fail("PUT state must not advance"),
                    media_ticket_cipher=cipher, media_ticket_store=lambda **_: False,
                    media_intent_put_ack=lambda **_: True, presign_fn=lambda *_: {
                        "presigned_url":"https://s3.us-east-1.amazonaws.com/bucket/object?sig=x",
                        "file_ticket":"ticket"}, put_fn=lambda *_: puts.append(True) or True,
                    poll_fn=lambda *_: None, upload_fn=lambda *_: None,
                )
        self.assertEqual(puts, [])

class ProductionMediaUploadWiringTests(unittest.TestCase):
    def test_production_media_upload_passes_all_durable_staged_callbacks(self):
        captured = {}
        from layer1.publication_postgres import PostgresPublicationStore
        store = object.__new__(PostgresPublicationStore)
        store.load_latest_visual_validation = lambda *args: {
            "status": "PASS", "validation_version": "visual-quality-v3",
        }
        uploader = SimpleNamespace(
            binance_media_upload=lambda *args: None,
            request_media_upload_ticket=lambda *args: None,
            put_media_upload=lambda *args: True,
            poll_media_upload_ticket=lambda *args: None,
        )
        cipher = object()

        def capture_upload(**kwargs):
            captured.update(kwargs)
            return "https://bin.bnbstatic.com/test.png"

        with patch.object(main, "ImageUploader", return_value=uploader), \
             patch("image_engine.upload_authorized_image", side_effect=capture_upload), \
             patch("layer1.media_ticket_crypto.media_ticket_cipher_from_env", return_value=cipher):
            result = main._upload_persisted_authorized_image(
                publisher=SimpleNamespace(postgres_store=store),
                authorization=object(), image_path="/tmp/approved.png",
                api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                content="authorized draft", image_hashes=["a" * 64],
                dry_run=False, publisher_enabled=True,
            )

        self.assertEqual(result, "https://bin.bnbstatic.com/test.png")
        self.assertTrue(captured["visual_validation_check"]("draft-hash", "image-hash"))
        for key in (
            "media_receipt_store", "media_receipt_loader", "media_intent_claim",
            "media_intent_start", "media_ticket_store", "media_intent_put_ack",
        ):
            self.assertIs(captured[key].__self__, store)
        self.assertIs(captured["media_ticket_cipher"], cipher)
        self.assertIs(captured["presign_fn"], uploader.request_media_upload_ticket)
        self.assertIs(captured["put_fn"], uploader.put_media_upload)
        self.assertIs(captured["poll_fn"], uploader.poll_media_upload_ticket)
        self.assertIs(captured["upload_fn"], uploader.binance_media_upload)

    def test_production_media_upload_refuses_missing_postgres_store_before_key_or_uploader_setup(self):
        with patch.object(main, "ImageUploader") as uploader, \
             patch("layer1.media_ticket_crypto.media_ticket_cipher_from_env") as cipher:
            with self.assertRaisesRegex(RuntimeError, "durable PostgreSQL media receipt and intent store"):
                main._upload_persisted_authorized_image(
                    publisher=SimpleNamespace(postgres_store=None),
                    authorization=object(), image_path="/tmp/approved.png",
                    api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                    content="authorized draft", image_hashes=["a" * 64],
                    dry_run=False, publisher_enabled=True,
                )
        uploader.assert_not_called()
        cipher.assert_not_called()

class MediaPostgresFailurePropagationTests(unittest.TestCase):
    def test_postgres_connection_errors_from_durable_media_callbacks_are_not_sanitized(self):
        import hashlib
        import psycopg
        from image_engine import upload_authorized_image

        class Authorization:
            authorization_id = "a" * 64
            quota_reservation_id = "quota:connection-loss"
            content_hash = "b" * 64
            def verify_integrity(self): return True
            def validate_for_submission(self, **kwargs): return ()

        class Cipher:
            key_id = "test-key"
            def encrypt(self, ticket, *, identity):
                return {"key_id": self.key_id, "ciphertext": "opaque"}

        payload = b"authorized-media-for-db-failure-test"
        image_hash = hashlib.sha256(payload).hexdigest()
        put_calls = []
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "authorized.png"
            image_path.write_bytes(payload)
            for failure_point in (
                "visual_validation_check", "media_receipt_loader", "media_intent_claim",
                "media_ticket_store", "media_intent_start",
            ):
                with self.subTest(failure_point=failure_point):
                    error = psycopg.OperationalError("synthetic PostgreSQL connection loss")
                    def fail(*args, **kwargs): raise error
                    callbacks = {
                        "visual_validation_check": lambda *args: True,
                        "media_receipt_loader": lambda *args: None,
                        "media_intent_claim": lambda **kwargs: {"status": "CLAIMED", "fencing_token": 1},
                        "media_ticket_store": lambda **kwargs: True,
                        "media_intent_start": lambda **kwargs: True,
                    }
                    callbacks[failure_point] = fail
                    with self.assertRaises(psycopg.OperationalError) as raised:
                        upload_authorized_image(
                            authorization=Authorization(), dry_run=False,
                            publisher_enabled=True, image_path=str(image_path),
                            api_key="test-key", symbol="ABC", asset_id="coingecko:abc",
                            content="authorized content", image_hashes=[image_hash],
                            upload_fn=lambda *args: "https://bin.bnbstatic.com/legacy.png",
                            visual_validation_check=callbacks["visual_validation_check"],
                            media_receipt_store=lambda **kwargs: None,
                            media_receipt_loader=callbacks["media_receipt_loader"],
                            media_intent_claim=callbacks["media_intent_claim"],
                            media_intent_start=callbacks["media_intent_start"],
                            media_ticket_cipher=Cipher(),
                            media_ticket_store=callbacks["media_ticket_store"],
                            media_intent_put_ack=lambda **kwargs: True,
                            presign_fn=lambda *args: {
                                "presigned_url": "https://bucket.s3.amazonaws.com/object.png?sig=opaque",
                                "file_ticket": "opaque-ticket",
                            },
                            put_fn=lambda *args: put_calls.append(args) or True,
                            poll_fn=lambda *args: "https://bin.bnbstatic.com/processed.png",
                        )
                    self.assertIs(raised.exception, error)
        self.assertEqual(put_calls, [])

if __name__ == "__main__":
    unittest.main()
