"""Read-only audit of one B2 bucket's lifecycle and Object Lock settings."""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request


_AUTH_URL = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"


def _request(url: str, *, method: str, headers: dict[str, str], body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
        # Do not propagate request headers, credentials, or provider response bodies.
        raise ValueError(f"B2 read-only API request failed ({type(exc).__name__})") from None
    if not isinstance(payload, dict):
        raise ValueError("B2 API returned an invalid response")
    return payload


def _authorize(key_id: str, key_secret: str) -> dict:
    if not key_id or not key_secret:
        raise ValueError("B2 application key credentials are required")
    token = base64.b64encode(f"{key_id}:{key_secret}".encode()).decode("ascii")
    payload = _request(
        _AUTH_URL, method="GET",
        headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
    )
    storage = (payload.get("apiInfo") or {}).get("storageApi") or {}
    allowed = storage.get("allowed") or {}
    return {
        "accountId": payload.get("accountId"),
        "apiUrl": storage.get("apiUrl"),
        "authorizationToken": payload.get("authorizationToken"),
        "capabilities": allowed.get("capabilities", []),
    }


def _list_bucket(auth: dict, bucket_name: str) -> dict:
    if not auth.get("apiUrl") or not auth.get("accountId") or not auth.get("authorizationToken"):
        raise ValueError("B2 authorization response is incomplete")
    return _request(
        auth["apiUrl"].rstrip("/") + "/b2api/v4/b2_list_buckets",
        method="POST",
        headers={"Authorization": auth["authorizationToken"], "Content-Type": "application/json", "Accept": "application/json"},
        body={"accountId": auth["accountId"], "bucketName": bucket_name},
    )


def summarize_bucket(bucket: dict) -> dict:
    lock = bucket.get("fileLockConfiguration") or {}
    authorized = lock.get("isClientAuthorizedToRead") is True
    value = lock.get("value") if authorized else None
    if not authorized or not isinstance(value, dict):
        raise ValueError("B2 key lacks readBucketRetentions capability; Object Lock state is not verifiable")
    default = value.get("defaultRetention") or {}
    rules = bucket.get("lifecycleRules")
    if not isinstance(rules, list):
        raise ValueError("B2 lifecycle rules response is invalid")
    safe_rules = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("B2 lifecycle rule is invalid")
        safe_rules.append({
            "file_name_prefix": rule.get("fileNamePrefix"),
            "days_from_uploading_to_hiding": rule.get("daysFromUploadingToHiding"),
            "days_from_hiding_to_deleting": rule.get("daysFromHidingToDeleting"),
        })
    period = default.get("period") or {}
    return {
        "bucket_name": bucket.get("bucketName"),
        "bucket_type": bucket.get("bucketType"),
        "object_lock": {
            "enabled": value.get("isFileLockEnabled") is True,
            "default_retention_mode": default.get("mode"),
            "default_retention_duration": period.get("duration"),
            "default_retention_unit": period.get("unit"),
        },
        "lifecycle_rules": safe_rules,
    }


def audit_bucket(key_id: str, key_secret: str, bucket_name: str) -> dict:
    if not bucket_name.strip():
        raise ValueError("B2 bucket name is required")
    auth = _authorize(key_id, key_secret)
    capabilities = auth.get("capabilities")
    if not isinstance(capabilities, list) or "listBuckets" not in capabilities:
        raise ValueError("B2 application key lacks listBuckets capability")
    if "readBucketRetentions" not in capabilities:
        safe_capabilities = sorted(item for item in capabilities if isinstance(item, str))
        raise ValueError(
            "B2 application key lacks readBucketRetentions capability; "
            f"effective_capabilities={safe_capabilities}"
        )
    payload = _list_bucket(auth, bucket_name)
    buckets = payload.get("buckets")
    if not isinstance(buckets, list):
        raise ValueError("B2 bucket inventory response is invalid")
    matches = [item for item in buckets if isinstance(item, dict) and item.get("bucketName") == bucket_name]
    if len(matches) != 1:
        raise ValueError("B2 API did not return exactly one matching bucket")
    return summarize_bucket(matches[0])


def main() -> int:
    result = audit_bucket(
        os.environ.get("B2_APPLICATION_KEY_ID", ""),
        os.environ.get("B2_APPLICATION_KEY", ""),
        os.environ.get("B2_BUCKET_NAME", ""),
    )
    print("B2_BUCKET_CONFIGURATION_AUDIT=" + json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"B2_BUCKET_CONFIGURATION_AUDIT=UNVERIFIED reason={exc}")
        raise SystemExit(1)
