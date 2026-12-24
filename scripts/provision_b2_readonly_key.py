"""Create one narrowly scoped B2 verifier key and encrypt its one-time response."""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request

AUTH_URL = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"
BUCKET_NAME = "binance-w2e-db-backups-2026"
KEY_NAME = "binance-backup-readonly-verifier-v2"
NAME_PREFIX = "postgres/daily/"
CAPABILITIES = ["listFiles", "readFiles", "shareFiles"]


def _request(url: str, *, method: str, headers: dict[str, str], body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        raise ValueError(f"B2 provisioning API request failed ({type(exc).__name__})") from None
    if not isinstance(payload, dict):
        raise ValueError("B2 API returned an invalid response")
    return payload


def validate_master_capabilities(capabilities: object) -> None:
    if not isinstance(capabilities, list) or not {"writeKeys", "listBuckets", "listKeys"}.issubset(capabilities):
        raise ValueError("master key lacks required master capabilities")


def build_create_key_request(account_id: str, bucket_id: str) -> dict:
    if not account_id or not bucket_id:
        raise ValueError("B2 account and bucket identifiers are required")
    return {
        "accountId": account_id,
        "capabilities": CAPABILITIES,
        "keyName": KEY_NAME,
        "bucketIds": [bucket_id],
        "namePrefix": NAME_PREFIX,
    }


def resolve_bucket_id(payload: dict, bucket_name: str) -> str:
    buckets = payload.get("buckets")
    matches = [item for item in buckets if isinstance(item, dict) and item.get("bucketName") == bucket_name] if isinstance(buckets, list) else []
    if len(matches) != 1 or not isinstance(matches[0].get("bucketId"), str) or not matches[0]["bucketId"]:
        raise ValueError("B2 did not return exactly one bucket with an ID")
    return matches[0]["bucketId"]


def ensure_key_name_available(payload: dict, key_name: str) -> None:
    keys = payload.get("keys")
    if not isinstance(keys, list) or payload.get("nextApplicationKeyId"):
        raise ValueError("B2 key inventory is incomplete; refusing duplicate-prone creation")
    if any(isinstance(item, dict) and item.get("keyName") == key_name for item in keys):
        raise ValueError("B2 verifier key name already exists; refusing duplicate creation")


def validate_created_key(payload: dict, bucket_id: str) -> None:
    if not isinstance(payload.get("applicationKeyId"), str) or not payload["applicationKeyId"] or not isinstance(payload.get("applicationKey"), str) or not payload["applicationKey"]:
        raise ValueError("B2 key creation response is incomplete")
    if set(payload.get("capabilities", [])) != set(CAPABILITIES):
        raise ValueError("B2 created key capabilities do not match the exact allowlist")
    if payload.get("bucketIds") != [bucket_id] or payload.get("namePrefix") != NAME_PREFIX:
        raise ValueError("B2 created key scope does not match the requested bucket and prefix")


def encrypt_key_payload(payload: dict, public_key_b64: str) -> str:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        public_der = base64.b64decode(public_key_b64, validate=True)
        public_key = serialization.load_der_public_key(public_der)
        encrypted = public_key.encrypt(
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
    except Exception:
        raise ValueError("One-time transfer public key is invalid or encryption failed") from None
    return base64.b64encode(encrypted).decode("ascii")


def provision(master_key_id: str, master_key: str, public_key_b64: str) -> str:
    if not master_key_id or not master_key:
        raise ValueError("B2 master credentials are required")
    token = base64.b64encode(f"{master_key_id}:{master_key}".encode()).decode("ascii")
    auth = _request(AUTH_URL, method="GET", headers={"Authorization": f"Basic {token}", "Accept": "application/json"})
    storage = (auth.get("apiInfo") or {}).get("storageApi") or {}
    allowed = storage.get("allowed") or {}
    validate_master_capabilities(allowed.get("capabilities"))
    api_url, account_id, auth_token = storage.get("apiUrl"), auth.get("accountId"), auth.get("authorizationToken")
    if not all(isinstance(v, str) and v for v in (api_url, account_id, auth_token)):
        raise ValueError("B2 authorization response is incomplete")
    headers = {"Authorization": auth_token, "Content-Type": "application/json", "Accept": "application/json"}
    key_inventory = _request(api_url.rstrip("/") + "/b2api/v4/b2_list_keys", method="POST", headers=headers, body={"accountId": account_id, "maxKeyCount": 1000})
    ensure_key_name_available(key_inventory, KEY_NAME)
    inventory = _request(api_url.rstrip("/") + "/b2api/v4/b2_list_buckets", method="POST", headers=headers, body={"accountId": account_id, "bucketName": BUCKET_NAME})
    bucket_id = resolve_bucket_id(inventory, BUCKET_NAME)
    created = _request(api_url.rstrip("/") + "/b2api/v4/b2_create_key", method="POST", headers=headers, body=build_create_key_request(account_id, bucket_id))
    validate_created_key(created, bucket_id)
    return encrypt_key_payload({"applicationKeyId": created["applicationKeyId"], "applicationKey": created["applicationKey"]}, public_key_b64)


def main() -> int:
    encrypted = provision(os.environ.get("B2_APPLICATION_KEY_ID", ""), os.environ.get("B2_APPLICATION_KEY", ""), os.environ.get("TRANSFER_PUBLIC_KEY", ""))
    # Ciphertext only; never print key IDs, key secrets, tokens, or provider payloads.
    print("B2_VERIFIER_KEY_CIPHERTEXT=" + encrypted)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"B2_VERIFIER_KEY_PROVISIONING=FAILED reason={exc}")
        raise SystemExit(1)
