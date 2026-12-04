"""AWS adapters for Module 9 encrypted evidence and Ed25519 manifest signing.

Clients are injected so unit tests never need AWS credentials or network access.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


_MAX_S3_EVIDENCE_OBJECT_BYTES = 8 * 1024 * 1024 + 65535 + 128


class AwsKmsEvidenceKeyProvider:
    """Envelope data-key provider backed by a symmetric AWS KMS key."""

    def __init__(self, kms_client, *, key_id: str, kms_key_id: str,
                 historical_kms_keys: dict[str, str] | None = None):
        if not callable(getattr(kms_client, "generate_data_key", None)) or not callable(
            getattr(kms_client, "decrypt", None)
        ):
            raise ValueError("AWS KMS evidence client is invalid")
        if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id or "") is None:
            raise ValueError("AWS KMS evidence logical key ID is invalid")
        if not isinstance(kms_key_id, str) or not kms_key_id.strip():
            raise ValueError("AWS KMS evidence key identifier is required")
        if historical_kms_keys is not None and not isinstance(historical_kms_keys, dict):
            raise ValueError("AWS KMS historical evidence key map is invalid")
        self.active_key_id = key_id
        self._kms = kms_client
        self._kms_key_id = kms_key_id
        self._kms_keys = {key_id: kms_key_id}
        for historical_id, historical_kms_id in (historical_kms_keys or {}).items():
            if (re.fullmatch(r"[A-Za-z0-9._-]{1,64}", historical_id or "") is None
                    or not isinstance(historical_kms_id, str) or not historical_kms_id.strip()):
                raise ValueError("AWS KMS historical evidence key map contains an invalid entry")
            self._kms_keys[historical_id] = historical_kms_id

    @staticmethod
    def _context(value):
        if (not isinstance(value, dict) or not value
                or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v
                       for k, v in value.items())):
            raise ValueError("AWS KMS encryption context must be a non-empty string map")
        return dict(value)

    def create_key(self, *, encryption_context: dict) -> tuple[str, bytes, bytes]:
        context = self._context(encryption_context)
        try:
            result = self._kms.generate_data_key(
                KeyId=self._kms_key_id, KeySpec="AES_256", EncryptionContext=context,
            )
            plaintext = result.get("Plaintext")
            wrapped = result.get("CiphertextBlob")
            if not isinstance(plaintext, bytes) or len(plaintext) != 32 or not isinstance(wrapped, bytes) or not wrapped:
                raise ValueError
            return self.active_key_id, plaintext, wrapped
        except Exception:
            raise ValueError("AWS KMS failed to generate a valid AES-256 evidence data key") from None

    def get_key(self, key_id: str, *, wrapped_key: bytes | None = None,
                encryption_context: dict | None = None) -> bytes | None:
        kms_key_id = self._kms_keys.get(key_id)
        if kms_key_id is None or not isinstance(wrapped_key, bytes) or not wrapped_key:
            raise ValueError("AWS KMS evidence envelope key identity is invalid")
        context = self._context(encryption_context)
        try:
            result = self._kms.decrypt(
                KeyId=kms_key_id, CiphertextBlob=wrapped_key,
                EncryptionContext=context,
            )
            plaintext = result.get("Plaintext")
            if not isinstance(plaintext, bytes) or len(plaintext) != 32:
                raise ValueError
            return plaintext
        except Exception:
            raise ValueError("AWS KMS failed to decrypt the evidence data key") from None


class AwsKmsManifestSigningTransport:
    """Ed25519 signer that keeps the private key inside AWS KMS."""

    def __init__(self, kms_client, *, key_id: str, kms_key_id: str):
        if not callable(getattr(kms_client, "sign", None)) or not callable(
            getattr(kms_client, "get_public_key", None)
        ):
            raise ValueError("AWS KMS manifest signing client is invalid")
        if not isinstance(key_id, str) or not key_id.strip() or not isinstance(kms_key_id, str) or not kms_key_id.strip():
            raise ValueError("AWS KMS manifest signing key identity is required")
        self.key_id = key_id
        self._kms_key_id = kms_key_id
        self._kms = kms_client

    def sign(self, payload: bytes) -> bytes:
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= 4096:
            raise ValueError("AWS KMS Ed25519 raw signing payload must be between 1 and 4096 bytes")
        try:
            result = self._kms.sign(
                KeyId=self._kms_key_id, Message=payload,
                MessageType="RAW", SigningAlgorithm="ED25519_SHA_512",
            )
            signature = result.get("Signature")
            if (not isinstance(signature, bytes) or len(signature) != 64
                    or result.get("SigningAlgorithm") != "ED25519_SHA_512"
                    or not isinstance(result.get("KeyId"), str) or not result["KeyId"]):
                raise ValueError
            return signature
        except Exception:
            raise ValueError("AWS KMS Ed25519 manifest signing failed") from None

    def public_key(self) -> Ed25519PublicKey:
        try:
            result = self._kms.get_public_key(KeyId=self._kms_key_id)
            encoded = result.get("PublicKey")
            if (not isinstance(encoded, bytes) or not encoded
                    or result.get("KeySpec") != "ECC_NIST_EDWARDS25519"
                    or result.get("KeyUsage") != "SIGN_VERIFY"):
                raise ValueError
            key = serialization.load_der_public_key(encoded)
            if not isinstance(key, Ed25519PublicKey):
                raise ValueError
            return key
        except Exception:
            raise ValueError("AWS KMS manifest key is not a valid Ed25519 public key") from None


def build_aws_kms_manifest_signer(
    kms_client, *, key_id: str, kms_key_id: str, authority_id: str,
    trusted_public_key: Ed25519PublicKey,
):
    """Build the existing isolated signer contract over KMS and pin its public key.

    The caller must supply the independently configured trust key. This factory
    fetches the public key from KMS and rejects a key-ID/key-material mismatch
    before returning a signer that can create event-manifest signatures.
    """
    from .onchain_evidence_security import IsolatedManifestSignerClient

    if not isinstance(trusted_public_key, Ed25519PublicKey):
        raise ValueError("AWS KMS manifest signer requires an independently trusted Ed25519 public key")
    transport = AwsKmsManifestSigningTransport(
        kms_client, key_id=key_id, kms_key_id=kms_key_id,
    )
    kms_public_key = transport.public_key()
    expected_raw = trusted_public_key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    actual_raw = kms_public_key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    if actual_raw != expected_raw:
        raise ValueError("AWS KMS manifest public key does not match the configured trust key")
    return IsolatedManifestSignerClient(
        transport, key_id=key_id, authority_id=authority_id,
        trusted_public_key=trusted_public_key,
    )


class S3ImmutableEvidenceObjectStore:
    """Versioned S3 WORM adapter with explicit per-object retention and conditional writes."""

    def __init__(self, s3_client, *, bucket: str, retention_days: int,
                 retention_mode: str, kms_key_id: str | None = None):
        if not callable(getattr(s3_client, "put_object", None)) or not callable(
            getattr(s3_client, "get_object", None)
        ):
            raise ValueError("Amazon S3 evidence client is invalid")
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("Amazon S3 evidence bucket is required")
        if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 1 <= retention_days <= 36500:
            raise ValueError("Amazon S3 Object Lock retention days must be between 1 and 36500")
        if retention_mode not in {"GOVERNANCE", "COMPLIANCE"}:
            raise ValueError("Amazon S3 Object Lock retention mode is unsupported")
        if kms_key_id is not None and (not isinstance(kms_key_id, str) or not kms_key_id.strip()):
            raise ValueError("Amazon S3 SSE-KMS key identifier is invalid")
        self._s3 = s3_client
        self._bucket = bucket
        self._retention_days = retention_days
        self._retention_mode = retention_mode
        self._kms_key_id = kms_key_id
        self._bucket_validated = False

    def validate_bucket_configuration(self) -> bool:
        """Fail closed unless S3 versioning and Object Lock are already enabled."""
        versioning = getattr(self._s3, "get_bucket_versioning", None)
        object_lock = getattr(self._s3, "get_object_lock_configuration", None)
        if not callable(versioning) or not callable(object_lock):
            raise ValueError("Amazon S3 bucket configuration cannot be verified")
        try:
            versioning_state = versioning(Bucket=self._bucket)
            lock_state = object_lock(Bucket=self._bucket)
            configuration = lock_state.get("ObjectLockConfiguration", {})
            if (versioning_state.get("Status") != "Enabled"
                    or configuration.get("ObjectLockEnabled") != "Enabled"):
                raise ValueError
        except Exception:
            self._bucket_validated = False
            raise ValueError("Amazon S3 bucket must have versioning and Object Lock enabled") from None
        self._bucket_validated = True
        return True

    def put_if_absent(self, object_id: str, payload: bytes) -> bool:
        if not self._bucket_validated:
            raise ValueError("Amazon S3 bucket versioning and Object Lock preflight is required")
        if re.fullmatch(r"[a-f0-9]{64}", object_id or "") is None or not isinstance(payload, bytes) or not payload:
            raise ValueError("Amazon S3 evidence object identity or payload is invalid")
        now = datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Amazon S3 Object Lock requires a timezone-aware clock")
        args = {
            "Bucket": self._bucket,
            "Key": f"evidence/v1/{object_id[:2]}/{object_id}",
            "Body": payload,
            "ContentType": "application/octet-stream",
            "ContentLength": len(payload),
            "ChecksumAlgorithm": "SHA256",
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(payload).digest()).decode("ascii"),
            "IfNoneMatch": "*",
            "ObjectLockMode": self._retention_mode,
            "ObjectLockRetainUntilDate": now + timedelta(days=self._retention_days),
        }
        if self._kms_key_id:
            args["ServerSideEncryption"] = "aws:kms"
            args["SSEKMSKeyId"] = self._kms_key_id
        for attempt in range(3):
            try:
                self._s3.put_object(**args)
                return True
            except Exception as exc:
                response = getattr(exc, "response", None)
                error = response.get("Error", {}) if isinstance(response, dict) else {}
                status = response.get("ResponseMetadata", {}).get("HTTPStatusCode") if isinstance(response, dict) else None
                if error.get("Code") in {"PreconditionFailed", "412"} or status == 412:
                    return False
                if (error.get("Code") in {"ConditionalRequestConflict", "409"} or status == 409) and attempt < 2:
                    continue
                raise ValueError("Amazon S3 immutable evidence write failed") from None
        raise ValueError("Amazon S3 immutable evidence write failed after conditional retries")

    def get(self, object_id: str) -> bytes:
        if re.fullmatch(r"[a-f0-9]{64}", object_id or "") is None:
            raise ValueError("Amazon S3 evidence object identity is invalid")
        try:
            result = self._s3.get_object(
                Bucket=self._bucket, Key=f"evidence/v1/{object_id[:2]}/{object_id}",
            )
            body = result.get("Body")
            content_length = result.get("ContentLength")
            if (isinstance(content_length, bool) or not isinstance(content_length, int)
                    or not 1 <= content_length <= _MAX_S3_EVIDENCE_OBJECT_BYTES
                    or not callable(getattr(body, "read", None))):
                raise ValueError
            payload = body.read(_MAX_S3_EVIDENCE_OBJECT_BYTES + 1)
            if (not isinstance(payload, bytes) or not payload
                    or len(payload) > _MAX_S3_EVIDENCE_OBJECT_BYTES
                    or len(payload) != content_length):
                raise ValueError
            return payload
        except Exception:
            raise ValueError("Amazon S3 immutable evidence read failed") from None


class _DuplicateHistoricalEvidenceKey(ValueError):
    pass


def _unique_historical_key_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateHistoricalEvidenceKey("duplicate historical evidence key ID")
        result[key] = value
    return result


def build_aws_evidence_store_from_env(environ=None, *, kms_client=None, s3_client=None):
    """Build the AWS evidence store from explicit settings and preflight S3 WORM controls.

    This factory never creates buckets or KMS keys. It only creates SDK clients,
    verifies the already-existing bucket's versioning/Object Lock state, and
    returns an encrypted evidence store. Retention mode and duration are
    mandatory: the caller must not inherit an implicit retention policy.
    """
    source = os.environ if environ is None else environ
    region = str(source.get("AWS_REGION", source.get("AWS_DEFAULT_REGION", ""))).strip()
    bucket = str(source.get("ONCHAIN_EVIDENCE_S3_BUCKET", "")).strip()
    kms_key_id = str(source.get("ONCHAIN_EVIDENCE_KMS_KEY_ID", "")).strip()
    logical_key_id = str(source.get("ONCHAIN_EVIDENCE_KEY_ID", "")).strip()
    retention_raw = str(source.get("ONCHAIN_EVIDENCE_S3_RETENTION_DAYS", "")).strip()
    retention_mode = str(source.get("ONCHAIN_EVIDENCE_S3_RETENTION_MODE", "")).strip().upper()
    sse_kms_key_id = str(source.get("ONCHAIN_EVIDENCE_S3_SSE_KMS_KEY_ID", "")).strip() or None
    if (not region or not bucket or not kms_key_id or not logical_key_id
            or not retention_raw or not retention_mode):
        raise ValueError("AWS evidence region, bucket, KMS key, logical key ID, retention days and mode are required")
    if re.fullmatch(r"[1-9][0-9]{0,4}", retention_raw) is None:
        raise ValueError("AWS evidence S3 retention days must be an explicit positive integer")
    retention_days = int(retention_raw)
    if not 1 <= retention_days <= 36500:
        raise ValueError("AWS evidence S3 retention days must be between 1 and 36500")
    if retention_mode not in {"GOVERNANCE", "COMPLIANCE"}:
        raise ValueError("AWS evidence S3 retention mode must be GOVERNANCE or COMPLIANCE")
    historical_raw = str(source.get("ONCHAIN_EVIDENCE_KMS_HISTORICAL_KEYS_JSON", "")).strip()
    historical_keys = {}
    if historical_raw:
        try:
            historical_keys = json.loads(historical_raw, object_pairs_hook=_unique_historical_key_pairs)
        except _DuplicateHistoricalEvidenceKey:
            raise ValueError("AWS evidence historical KMS keyring contains duplicate logical key IDs") from None
        except (TypeError, ValueError):
            raise ValueError("AWS evidence historical KMS keyring JSON is invalid") from None
        if not isinstance(historical_keys, dict):
            raise ValueError("AWS evidence historical KMS keyring must be a JSON object")
    if kms_client is None or s3_client is None:
        try:
            import boto3
            if kms_client is None:
                kms_client = boto3.client("kms", region_name=region)
            if s3_client is None:
                s3_client = boto3.client("s3", region_name=region)
        except Exception:
            raise ValueError("AWS SDK clients could not be initialized; install the optional AWS dependency and configure credentials") from None
    key_provider = AwsKmsEvidenceKeyProvider(
        kms_client, key_id=logical_key_id, kms_key_id=kms_key_id,
        historical_kms_keys=historical_keys,
    )
    object_store = S3ImmutableEvidenceObjectStore(
        s3_client, bucket=bucket, retention_days=retention_days,
        retention_mode=retention_mode, kms_key_id=sse_kms_key_id,
    )
    object_store.validate_bucket_configuration()
    from .onchain_evidence_security import EncryptedProviderEvidenceStore
    return EncryptedProviderEvidenceStore(key_provider, object_store)
