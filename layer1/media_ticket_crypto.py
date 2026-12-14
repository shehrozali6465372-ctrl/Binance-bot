"""Authenticated encryption for short-lived Binance media file tickets.

The encryption key is supplied by the publisher runtime; this module never
generates, persists, logs, or falls back to a local key.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_ENV_KEY = "BINANCE_MEDIA_TICKET_ENCRYPTION_KEY"


def _unique_keyring_object(pairs):
    """Reject duplicate JSON key IDs instead of silently accepting the last value."""
    result = {}
    for key_id, encoded_key in pairs:
        if key_id in result:
            raise ValueError("duplicate media ticket encryption key ID")
        result[key_id] = encoded_key
    return result


def _identity_bytes(identity: dict) -> bytes:
    if not isinstance(identity, dict):
        raise ValueError("media ticket identity is invalid")
    authorization_id = identity.get("authorization_id")
    image_hash = identity.get("image_hash")
    if not isinstance(authorization_id, str) or not re.fullmatch(r"[0-9a-f]{64}", authorization_id):
        raise ValueError("media ticket identity authorization ID is invalid")
    if not isinstance(image_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", image_hash):
        raise ValueError("media ticket identity image hash is invalid")
    return json.dumps({"authorization_id": authorization_id, "image_hash": image_hash},
                      sort_keys=True, separators=(",", ":")).encode("utf-8")


class MediaTicketCipher:
    """AES-256-GCM envelope cipher with authorization/image-bound AAD."""

    def __init__(self, key: bytes, *, key_id: str):
        if not isinstance(key, bytes) or len(key) != 32:
            raise ValueError("media ticket encryption key must be exactly 32 bytes")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id):
            raise ValueError("media ticket encryption key ID is invalid")
        self._aead = AESGCM(key)
        self.key_id = key_id

    @classmethod
    def from_base64_key(cls, value: str, *, key_id: str):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{_ENV_KEY} is required")
        try:
            key = base64.b64decode(value.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(f"{_ENV_KEY} must be standard base64 encoding of exactly 32 bytes") from None
        if len(key) != 32:
            raise ValueError(f"{_ENV_KEY} must decode to exactly 32 bytes")
        return cls(key, key_id=key_id)

    def encrypt(self, ticket: str, *, identity: dict) -> dict:
        if not isinstance(ticket, str) or not ticket.strip() or len(ticket) > 8192:
            raise ValueError("Binance media file ticket is empty or exceeds the supported size")
        aad = _identity_bytes(identity) + b"|v1|" + self.key_id.encode("ascii")
        nonce = os.urandom(12)
        ciphertext = self._aead.encrypt(nonce, ticket.encode("utf-8"), aad)
        return {
            "version": 1, "algorithm": "AES-256-GCM", "key_id": self.key_id,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }

    def decrypt(self, envelope: dict, *, identity: dict) -> str:
        if not isinstance(envelope, dict) or envelope.get("version") != 1 or envelope.get("algorithm") != "AES-256-GCM":
            raise ValueError("media ticket encryption envelope is malformed")
        if envelope.get("key_id") != self.key_id:
            raise ValueError("media ticket encryption key ID does not match configured key")
        try:
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError
            aad = _identity_bytes(identity) + b"|v1|" + self.key_id.encode("ascii")
            plaintext = self._aead.decrypt(nonce, ciphertext, aad)
            ticket = plaintext.decode("utf-8")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error, InvalidTag):
            raise ValueError("media ticket decryption failed; identity, key, or envelope is invalid") from None
        if not ticket or len(ticket) > 8192:
            raise ValueError("decrypted media ticket is invalid")
        return ticket


class MediaTicketKeyring:
    """Versioned keyring: encrypt with one active key, decrypt by envelope key ID.

    Keep retired keys configured until no persisted encrypted tickets reference
    them. This class deliberately does not infer retirement from age or rotate
    key material itself.
    """

    def __init__(self, ciphers: dict[str, MediaTicketCipher], *, active_key_id: str):
        if not isinstance(ciphers, dict) or not ciphers:
            raise ValueError("media ticket encryption keyring must not be empty")
        if active_key_id not in ciphers:
            raise ValueError("media ticket active key ID is not present in keyring")
        if any(key_id != cipher.key_id for key_id, cipher in ciphers.items()):
            raise ValueError("media ticket keyring IDs do not match configured ciphers")
        self._ciphers = dict(ciphers)
        self.key_id = active_key_id
        self._active = self._ciphers[active_key_id]

    def encrypt(self, ticket: str, *, identity: dict) -> dict:
        return self._active.encrypt(ticket, identity=identity)

    def decrypt(self, envelope: dict, *, identity: dict) -> str:
        if not isinstance(envelope, dict):
            raise ValueError("media ticket encryption envelope is malformed")
        key_id = envelope.get("key_id")
        cipher = self._ciphers.get(key_id) if isinstance(key_id, str) else None
        if cipher is None:
            raise ValueError("media ticket decryption failed; unknown key ID")
        return cipher.decrypt(envelope, identity=identity)


def media_ticket_cipher_from_env(environ=None) -> MediaTicketCipher | MediaTicketKeyring:
    """Load the active encryption key and retained decryption keys from env.

    Preferred rotation format:
      BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS={"key-id":"base64-32-byte-key", ...}
      BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID=key-id

    Legacy single-key variables remain supported for existing deployments.
    The environment provider stores secrets; it is not a KMS/HSM and this code
    never generates, logs, or persists key material.
    """
    values = os.environ if environ is None else environ
    keyring_json = values.get("BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS")
    if keyring_json is not None:
        try:
            encoded_keys = json.loads(keyring_json, object_pairs_hook=_unique_keyring_object)
        except (TypeError, ValueError):
            raise ValueError("BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS must be a JSON object without duplicate key IDs") from None
        if not isinstance(encoded_keys, dict) or not encoded_keys:
            raise ValueError("BINANCE_MEDIA_TICKET_ENCRYPTION_KEYS must be a non-empty JSON object")
        ciphers = {}
        for key_id, encoded_key in encoded_keys.items():
            if not isinstance(key_id, str) or not isinstance(encoded_key, str):
                raise ValueError("media ticket keyring entries must map string IDs to base64 strings")
            ciphers[key_id] = MediaTicketCipher.from_base64_key(encoded_key, key_id=key_id)
        active_key_id = values.get("BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID", "")
        if not isinstance(active_key_id, str) or not active_key_id:
            raise ValueError("BINANCE_MEDIA_TICKET_ACTIVE_KEY_ID is required when keyring is configured")
        return MediaTicketKeyring(ciphers, active_key_id=active_key_id)

    value = values.get(_ENV_KEY, "")
    key_id = values.get("BINANCE_MEDIA_TICKET_ENCRYPTION_KEY_ID") or "media-ticket-v1"
    return MediaTicketCipher.from_base64_key(value, key_id=key_id)
