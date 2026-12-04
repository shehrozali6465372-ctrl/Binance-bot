"""Backblaze B2 S3-compatible evidence storage and age envelope keys.

No AWS services are used. Evidence is AES-256-GCM encrypted in the application;
per-object AES keys are wrapped to an age recipient before persistence. The age
identity is supplied only to the restore-capable key-provider process.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

_MAX_OBJECT_BYTES = 8 * 1024 * 1024 + 65535 + 128


class AgeEvidenceKeyProvider:
    def __init__(self, *, key_id: str, recipient: str, identity_file: str,
                 restore_identity_files: dict[str, str] | None = None,
                 age_binary: str = "age", timeout_seconds: int = 10):
        if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id or "") is None:
            raise ValueError("B2 evidence logical key ID is invalid")
        if not isinstance(recipient, str) or not recipient.startswith("age1") or len(recipient) < 30:
            raise ValueError("B2 evidence age recipient is invalid")
        if not isinstance(identity_file, str) or not identity_file.strip():
            raise ValueError("B2 evidence age identity file is required")
        import stat

        def validate_identity(path: str) -> str:
            try:
                if not isinstance(path, str) or not path.strip():
                    raise ValueError
                identity_stat = os.stat(path, follow_symlinks=False)
                if (not stat.S_ISREG(identity_stat.st_mode)
                        or stat.S_IMODE(identity_stat.st_mode) & 0o077):
                    raise ValueError
                return os.path.abspath(path)
            except Exception:
                raise ValueError("B2 evidence age restore identity must be a regular owner-only file (0600)") from None

        active_identity = validate_identity(identity_file)
        if restore_identity_files is None:
            restore_identity_files = {}
        if not isinstance(restore_identity_files, dict):
            raise ValueError("B2 evidence age restore identity map is invalid")
        identities = {key_id: active_identity}
        for restore_key_id, restore_path in restore_identity_files.items():
            if (not isinstance(restore_key_id, str)
                    or re.fullmatch(r"[A-Za-z0-9._-]{1,64}", restore_key_id) is None
                    or restore_key_id == key_id):
                raise ValueError("B2 evidence age restore identity key ID is invalid")
            identities[restore_key_id] = validate_identity(restore_path)
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 60:
            raise ValueError("age command timeout is invalid")
        binary = shutil.which(age_binary)
        if not binary:
            raise ValueError("age executable is required for B2 evidence encryption")
        self.active_key_id = key_id
        self._recipient = recipient
        self._identity_file = active_identity
        self._restore_identity_files = identities
        self._age = binary
        self._timeout = timeout_seconds

    def create_key(self, *, encryption_context: dict) -> tuple[str, bytes, bytes]:
        self._validate_context(encryption_context)
        key = os.urandom(32)
        try:
            result = subprocess.run(
                [self._age, "--encrypt", "--recipient", self._recipient],
                input=key, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=self._timeout, check=False,
            )
            wrapped = result.stdout
            if result.returncode != 0 or not wrapped or len(wrapped) > 65535:
                raise ValueError
            return self.active_key_id, key, wrapped
        except Exception:
            raise ValueError("age failed to wrap the evidence data key") from None

    def get_key(self, key_id: str, *, wrapped_key: bytes | None = None,
                encryption_context: dict | None = None) -> bytes | None:
        self._validate_context(encryption_context)
        identity_file = self._restore_identity_files.get(key_id)
        if identity_file is None or not isinstance(wrapped_key, bytes) or not wrapped_key or len(wrapped_key) > 65535:
            raise ValueError("B2 evidence wrapped-key identity is invalid")
        try:
            result = subprocess.run(
                [self._age, "--decrypt", "--identity", identity_file],
                input=wrapped_key, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=self._timeout, check=False,
            )
            if result.returncode != 0 or len(result.stdout) != 32:
                raise ValueError
            return result.stdout
        except Exception:
            raise ValueError("age failed to unwrap the evidence data key") from None

    @staticmethod
    def _validate_context(value):
        if (not isinstance(value, dict) or not value
                or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v
                       for k, v in value.items())):
            raise ValueError("B2 evidence encryption context is invalid")


class B2ImmutableEvidenceObjectStore:
    """B2 S3-compatible private bucket adapter with Object Lock retention."""
    def __init__(self, s3_client, *, bucket: str, retention_days: int,
                 retention_mode: str, endpoint_url: str):
        if not callable(getattr(s3_client, "put_object", None)) or not callable(getattr(s3_client, "get_object", None)):
            raise ValueError("B2 S3-compatible client is invalid")
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("B2 evidence bucket is required")
        if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 1 <= retention_days <= 3000:
            raise ValueError("B2 evidence retention days must be between 1 and 3000")
        if retention_mode not in {"GOVERNANCE", "COMPLIANCE"}:
            raise ValueError("B2 evidence retention mode is invalid")
        if not isinstance(endpoint_url, str) or not re.fullmatch(r"https://s3\.[a-z0-9-]+\.backblazeb2\.com", endpoint_url):
            raise ValueError("B2 S3 endpoint must be the official regional HTTPS endpoint")
        self._s3, self._bucket = s3_client, bucket
        self._retention_days, self._retention_mode = retention_days, retention_mode
        self._endpoint_url = endpoint_url
        self._bucket_validated = False

    def validate_bucket_configuration(self) -> bool:
        versioning = getattr(self._s3, "get_bucket_versioning", None)
        object_lock = getattr(self._s3, "get_object_lock_configuration", None)
        if not callable(versioning) or not callable(object_lock):
            raise ValueError("B2 bucket versioning and Object Lock cannot be verified")
        try:
            versioning_state = versioning(Bucket=self._bucket)
            lock_state = object_lock(Bucket=self._bucket).get("ObjectLockConfiguration", {})
            if versioning_state.get("Status") != "Enabled" or lock_state.get("ObjectLockEnabled") != "Enabled":
                raise ValueError
        except Exception:
            self._bucket_validated = False
            raise ValueError("B2 evidence bucket must have versioning and Object Lock enabled") from None
        self._bucket_validated = True
        return True

    def put_if_absent(self, object_id: str, payload: bytes) -> bool:
        if not self._bucket_validated:
            raise ValueError("B2 bucket Object Lock/versioning preflight is required")
        if re.fullmatch(r"[a-f0-9]{64}", object_id or "") is None or not isinstance(payload, bytes) or not payload or len(payload) > _MAX_OBJECT_BYTES:
            raise ValueError("B2 evidence object identity or payload is invalid")
        now = datetime.now(timezone.utc)
        args = {
            "Bucket": self._bucket, "Key": f"evidence/v1/{object_id[:2]}/{object_id}",
            "Body": payload, "ContentType": "application/octet-stream", "ContentLength": len(payload),
            "ChecksumAlgorithm": "SHA256",
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(payload).digest()).decode("ascii"),
            "IfNoneMatch": "*", "ObjectLockMode": self._retention_mode,
            "ObjectLockRetainUntilDate": now + timedelta(days=self._retention_days),
        }
        try:
            self._s3.put_object(**args)
            return True
        except Exception as exc:
            response = getattr(exc, "response", None)
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode") if isinstance(response, dict) else None
            if error.get("Code") in {"PreconditionFailed", "412"} or status == 412:
                return False
            raise ValueError("B2 immutable evidence write failed; conditional-write support must be confirmed") from None

    def get_retention(self, object_id: str) -> dict:
        if re.fullmatch(r"[a-f0-9]{64}", object_id or "") is None:
            raise ValueError("B2 evidence object identity is invalid")
        getter = getattr(self._s3, "get_object_retention", None)
        if not callable(getter):
            raise ValueError("B2 immutable evidence retention readback is unavailable")
        try:
            response = getter(
                Bucket=self._bucket,
                Key=f"evidence/v1/{object_id[:2]}/{object_id}",
            )
            retention = response.get("Retention", {}) if isinstance(response, dict) else {}
            mode = retention.get("Mode")
            retain_until = retention.get("RetainUntilDate")
            if (mode != self._retention_mode
                    or not isinstance(retain_until, datetime)
                    or retain_until.tzinfo is None
                    or retain_until < datetime.now(timezone.utc) + timedelta(days=self._retention_days) - timedelta(minutes=5)):
                raise ValueError
            return {"mode": mode, "retain_until": retain_until}
        except Exception:
            raise ValueError("B2 immutable evidence retention readback failed") from None

    def get(self, object_id: str) -> bytes:
        if re.fullmatch(r"[a-f0-9]{64}", object_id or "") is None:
            raise ValueError("B2 evidence object identity is invalid")
        try:
            result = self._s3.get_object(Bucket=self._bucket, Key=f"evidence/v1/{object_id[:2]}/{object_id}")
            body, length = result.get("Body"), result.get("ContentLength")
            if isinstance(length, bool) or not isinstance(length, int) or not 1 <= length <= _MAX_OBJECT_BYTES or not callable(getattr(body, "read", None)):
                raise ValueError
            payload = body.read(_MAX_OBJECT_BYTES + 1)
            if not isinstance(payload, bytes) or not payload or len(payload) > _MAX_OBJECT_BYTES or len(payload) != length:
                raise ValueError
            return payload
        except Exception:
            raise ValueError("B2 immutable evidence read failed") from None


def build_b2_evidence_store_from_env(environ=None, *, s3_client=None):
    import os
    source = os.environ if environ is None else environ
    endpoint = str(source.get("B2_EVIDENCE_S3_ENDPOINT", "")).strip().rstrip("/")
    bucket = str(source.get("B2_EVIDENCE_BUCKET", "")).strip()
    key_id = str(source.get("B2_EVIDENCE_KEY_ID", "")).strip()
    recipient = str(source.get("B2_EVIDENCE_AGE_RECIPIENT", "")).strip()
    identity_file = str(source.get("B2_EVIDENCE_AGE_IDENTITY_FILE", "")).strip()
    restore_raw = str(source.get("B2_EVIDENCE_AGE_RESTORE_IDENTITIES_JSON", "{}")).strip()
    retention_raw = str(source.get("B2_EVIDENCE_RETENTION_DAYS", "")).strip()
    mode = str(source.get("B2_EVIDENCE_RETENTION_MODE", "")).strip().upper()
    access_id = str(source.get("B2_EVIDENCE_APPLICATION_KEY_ID", "")).strip()
    secret = str(source.get("B2_EVIDENCE_APPLICATION_KEY", "")).strip()
    if not all((endpoint, bucket, key_id, recipient, identity_file, retention_raw, mode, access_id, secret)):
        raise ValueError("B2 evidence endpoint, bucket, key, age identity, retention and credentials are required")
    if len(restore_raw.encode("utf-8")) > 65536:
        raise ValueError("B2 evidence age restore identity JSON exceeds 64 KiB")

    def reject_duplicate_restore_ids(pairs):
        result = {}
        for restore_key_id, restore_path in pairs:
            if restore_key_id in result:
                raise ValueError("B2 evidence age restore identity JSON contains a duplicate key ID")
            result[restore_key_id] = restore_path
        return result

    try:
        restore_identity_files = json.loads(restore_raw, object_pairs_hook=reject_duplicate_restore_ids)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("B2 evidence age restore identity JSON is invalid") from None
    if not isinstance(restore_identity_files, dict):
        raise ValueError("B2 evidence age restore identity JSON must be an object")
    if len(restore_identity_files) > 32:
        raise ValueError("B2 evidence age restore identity JSON exceeds 32 retained keys")
    if re.fullmatch(r"[1-9][0-9]{0,4}", retention_raw) is None:
        raise ValueError("B2 evidence retention days must be an explicit positive integer")
    try:
        if s3_client is None:
            import boto3
            from botocore.config import Config
            s3_client = boto3.client(
                "s3", endpoint_url=endpoint, region_name=endpoint.split(".")[1],
                aws_access_key_id=access_id, aws_secret_access_key=secret,
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            )
    except Exception:
        raise ValueError("B2 S3 client initialization failed; install the optional B2 SDK dependency") from None
    from .onchain_evidence_security import EncryptedProviderEvidenceStore
    key_provider = AgeEvidenceKeyProvider(
        key_id=key_id, recipient=recipient, identity_file=identity_file,
        restore_identity_files=restore_identity_files,
    )
    object_store = B2ImmutableEvidenceObjectStore(
        s3_client, bucket=bucket, retention_days=int(retention_raw),
        retention_mode=mode, endpoint_url=endpoint,
    )
    object_store.validate_bucket_configuration()
    return EncryptedProviderEvidenceStore(key_provider, object_store)
