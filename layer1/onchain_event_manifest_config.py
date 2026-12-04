"""Explicit trust configuration for signed Module 9 event derivation manifests."""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from typing import Mapping, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

_KEY_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_AUTHORITY_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class _DuplicateJsonKeyError(ValueError):
    pass


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKeyError("duplicate event manifest public key ID")
        result[key] = value
    return result


@dataclass(frozen=True)
class OnChainEventManifestTrustConfig:
    public_keys: Mapping[str, Ed25519PublicKey]
    trusted_key_ids: frozenset[str]
    authority_id: str


def load_onchain_event_manifest_trust_config_from_env(
    environ: Optional[Mapping[str, str]] = None,
) -> OnChainEventManifestTrustConfig:
    """Load DER/base64 Ed25519 public keys and an independent trust allowlist."""
    source = os.environ if environ is None else environ
    raw_keys = str(source.get("ONCHAIN_EVENT_MANIFEST_PUBLIC_KEYS_JSON", "")).strip()
    trusted_raw = str(source.get("ONCHAIN_EVENT_MANIFEST_TRUSTED_KEY_IDS", "")).strip()
    authority_id = str(source.get("ONCHAIN_EVENT_MANIFEST_AUTHORITY_ID", "")).strip()
    if not raw_keys and not trusted_raw and not authority_id:
        return OnChainEventManifestTrustConfig({}, frozenset(), "")
    if not raw_keys or not trusted_raw or _AUTHORITY_ID.fullmatch(authority_id) is None:
        raise ValueError("event manifest public-key trust configuration is incomplete")
    try:
        parsed = json.loads(raw_keys, object_pairs_hook=_unique_object)
    except _DuplicateJsonKeyError:
        raise ValueError("event manifest public-key keyring contains duplicate IDs") from None
    except (TypeError, ValueError):
        raise ValueError("event manifest public-key keyring JSON is invalid") from None
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("event manifest public-key keyring must be a non-empty JSON object")
    public_keys = {}
    for key_id, encoded in parsed.items():
        if _KEY_ID.fullmatch(key_id or "") is None or not isinstance(encoded, str):
            raise ValueError("event manifest public-key entry is invalid")
        try:
            der = base64.b64decode(encoded, validate=True)
            public_key = serialization.load_der_public_key(der)
        except Exception:
            raise ValueError("event manifest public key must be valid base64 DER SubjectPublicKeyInfo") from None
        if not isinstance(public_key, Ed25519PublicKey):
            raise ValueError("event manifest trust key must be Ed25519")
        public_keys[key_id] = public_key
    trusted_ids = [item.strip() for item in trusted_raw.split(",") if item.strip()]
    if (not trusted_ids or any(_KEY_ID.fullmatch(item) is None for item in trusted_ids)
            or len(set(trusted_ids)) != len(trusted_ids)):
        raise ValueError("event manifest trusted key IDs are empty, malformed or duplicated")
    if not set(trusted_ids).issubset(public_keys):
        raise ValueError("event manifest trusted key IDs must exist in the public-key keyring")
    return OnChainEventManifestTrustConfig(
        public_keys=public_keys, trusted_key_ids=frozenset(trusted_ids),
        authority_id=authority_id,
    )
