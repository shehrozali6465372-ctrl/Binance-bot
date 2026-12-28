"""Read-only probe for the dedicated B2 restore application key."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import urllib.request
from typing import Any

_ARCHIVE_NAME = re.compile(r"^binance_publisher_production-(?P<stamp>\d{8}T\d{6}Z)\.dump\.age$")
_MANIFEST_NAME = "backup-rpo-manifest.json"
_AUTHORIZE_URL = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"
_REQUIRED_CAPABILITIES = {"listFiles", "readFiles"}
_ALLOWED_EXTRA_CAPABILITIES = {"shareFiles"}
_FORBIDDEN_CAPABILITIES = {"bypassGovernance", "listKeys", "listAllBucketNames"}


class ProbeError(ValueError):
    """A fail-closed probe error with safe, non-secret diagnostic metadata."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        error_type: str | None = None,
        http_status: int | None = None,
        exit_code: int | None = None,
        object_type: str | None = None,
        unsafe_capabilities: tuple[str, ...] = (),
        unexpected_capabilities: tuple[str, ...] = (),
        upstream_error_class: str | None = None,
        upstream_http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.error_type = error_type
        self.http_status = http_status
        self.exit_code = exit_code
        self.object_type = object_type
        self.unsafe_capabilities = unsafe_capabilities
        self.unexpected_capabilities = unexpected_capabilities
        self.upstream_error_class = upstream_error_class
        self.upstream_http_status = upstream_http_status


def _safe_rclone_error_metadata(stderr: object) -> tuple[str | None, int | None]:
    """Extract only fixed error classes and HTTP status; never return provider text."""
    if not isinstance(stderr, str):
        return None, None
    lowered = stderr.lower()
    error_class = next((
        label for label, markers in (
            ("unauthorized", ("unauthorized", "invalid authorization", "invalid application key")),
            ("forbidden", ("forbidden", "not allowed", "capability")),
            ("not_found", ("not found", "does not exist", "no such bucket")),
            ("rate_limited", ("rate limit", "too many requests", "429")),
            ("timeout", ("timeout", "timed out", "deadline exceeded")),
            ("network", ("connection refused", "connection reset", "no such host", "temporary failure")),
        ) if any(marker in lowered for marker in markers)
    ), None)
    match = re.search(r"\bHTTP(?: status)?[ :]+(\d{3})\b", stderr, re.IGNORECASE)
    return error_class, (int(match.group(1)) if match else None)


def _rclone_env(source: dict[str, str]) -> dict[str, str]:
    allowed = ("PATH", "HOME", "TMPDIR", "TEMP", "LANG", "LC_ALL", "TZ")
    env = {name: source[name] for name in allowed if name in source}
    env.update(
        RCLONE_CONFIG_B2_TYPE="b2",
        RCLONE_CONFIG_B2_ACCOUNT=source["B2_RESTORE_APPLICATION_KEY_ID"],
        RCLONE_CONFIG_B2_KEY=source["B2_RESTORE_APPLICATION_KEY"],
        RCLONE_B2_VERSIONS="true",
    )
    return env



def _authorize_allowed_scope(account: str, key: str) -> dict[str, Any]:
    encoded = base64.b64encode(f"{account}:{key}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(_AUTHORIZE_URL, headers={"Authorization": f"Basic {encoded}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise ProbeError(
            "authorization_request_failed",
            "B2 restore-key authorization failed",
            error_type=type(exc).__name__,
            http_status=(getattr(exc, "code", None) if isinstance(getattr(exc, "code", None), int) else None),
        ) from None
    if not isinstance(payload, dict):
        raise ProbeError("invalid_authorization_response", "B2 authorization response is invalid")
    api_info = payload.get("apiInfo")
    storage_api = api_info.get("storageApi") if isinstance(api_info, dict) else None
    allowed = storage_api.get("allowed") if isinstance(storage_api, dict) else None
    if not isinstance(allowed, dict):
        raise ProbeError("authorization_scope_missing", "B2 authorization response has no storage allowed scope")
    return allowed

def _validate_allowed_scope(allowed: dict[str, Any], bucket: str) -> tuple[tuple[str, ...], str | None]:
    buckets = allowed.get("buckets")
    if (
        not isinstance(buckets, list)
        or len(buckets) != 1
        or not isinstance(buckets[0], dict)
        or not isinstance(buckets[0].get("id"), str)
        or not buckets[0].get("id")
        or buckets[0].get("name") != bucket
    ):
        raise ProbeError("bucket_scope_mismatch", "B2 restore key is not restricted to the expected bucket")
    capabilities = allowed.get("capabilities")
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise ProbeError("invalid_capability_list", "B2 restore key capability list is invalid")
    capability_set = set(capabilities)
    if not _REQUIRED_CAPABILITIES.issubset(capability_set):
        raise ProbeError("missing_required_capabilities", "B2 restore key requires listFiles and readFiles capabilities")
    unsafe = {item for item in capability_set if item.startswith(("write", "delete")) or item in _FORBIDDEN_CAPABILITIES}
    if unsafe:
        raise ProbeError(
            "elevated_capabilities_present",
            "B2 restore key has write/delete capabilities or other elevated access",
            unsafe_capabilities=tuple(sorted(unsafe)),
        )
    unexpected = capability_set - _REQUIRED_CAPABILITIES - _ALLOWED_EXTRA_CAPABILITIES
    if unexpected:
        raise ProbeError(
            "unexpected_capabilities_present",
            "B2 restore key may have only listFiles, readFiles, and the approved shareFiles exception",
            unexpected_capabilities=tuple(sorted(unexpected)),
        )
    name_prefix = allowed.get("namePrefix")
    target_prefix = "postgres/daily/"
    if name_prefix != target_prefix:
        raise ProbeError(
            "incompatible_name_prefix",
            "B2 restore key must be restricted to the exact postgres/daily/ prefix",
        )
    return tuple(sorted(capability_set)), name_prefix

def probe_b2_readonly_key(source: dict[str, str]) -> dict[str, Any]:
    bucket = source.get("B2_BUCKET_NAME", "").strip()
    account = source.get("B2_RESTORE_APPLICATION_KEY_ID", "").strip()
    key = source.get("B2_RESTORE_APPLICATION_KEY", "").strip()
    if not all((bucket, account, key)):
        raise ProbeError("missing_configuration", "dedicated read/list-only B2 restore credentials and bucket are required")
    if not re.fullmatch(r"[a-z0-9-]+", bucket):
        raise ProbeError("invalid_bucket_name", "B2 bucket name is invalid")

    allowed = _authorize_allowed_scope(account, key)
    capabilities, name_prefix = _validate_allowed_scope(allowed, bucket)
    remote = f"b2:{bucket}/postgres/daily"
    env = _rclone_env(source)
    try:
        result = subprocess.run(
            [
                "rclone", "lsjson", remote, "--files-only", "--hash", "--hash-type", "SHA-1",
                "--no-modtime", "--no-mimetype", "--b2-versions",
            ],
            check=True,
            env=env,
            capture_output=True,
            text=True,
        )
    except Exception as exc:
        raise ProbeError(
            "version_listing_failed",
            "B2 read-only version listing failed",
            error_type=type(exc).__name__,
            exit_code=getattr(exc, "returncode", None),
            upstream_error_class=_safe_rclone_error_metadata(getattr(exc, "stderr", None))[0],
            upstream_http_status=_safe_rclone_error_metadata(getattr(exc, "stderr", None))[1],
        ) from None
    try:
        inventory = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ProbeError("invalid_inventory_json", "B2 read-only version inventory is invalid JSON", error_type="JSONDecodeError") from None
    if not isinstance(inventory, list):
        raise ProbeError("invalid_inventory_shape", "B2 read-only version inventory must be a JSON array")

    names = {
        item.get("Name") or item.get("Path")
        for item in inventory
        if isinstance(item, dict) and not item.get("IsDir")
    }
    archives = [name for name in names if isinstance(name, str) and _ARCHIVE_NAME.fullmatch(name)]
    if not archives:
        raise ProbeError("encrypted_archive_missing", "no encrypted production backup archive was listed")
    latest_archive = max(archives, key=lambda name: _ARCHIVE_NAME.fullmatch(name).group("stamp"))
    receipt_name = latest_archive + ".receipt.json"
    if receipt_name not in names:
        raise ProbeError("latest_receipt_missing", "latest backup receipt is missing from the B2 listing")
    if _MANIFEST_NAME not in names:
        raise ProbeError("rpo_manifest_missing", "backup RPO manifest is missing from the B2 listing")

    for object_type, name in (("receipt", receipt_name), ("manifest", _MANIFEST_NAME)):
        try:
            subprocess.run(
                ["rclone", "cat", f"{remote}/{name}"],
                check=True,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except Exception as exc:
            raise ProbeError(
                "object_read_failed",
                f"B2 read-only {object_type} read failed",
                error_type=type(exc).__name__,
                exit_code=getattr(exc, "returncode", None),
                object_type=object_type,
            ) from None

    return {
        "bucket_name": bucket,
        "name_prefix": name_prefix,
        "capabilities": capabilities,
        "listed_versions": len(inventory),
        "archive": latest_archive,
        "receipt": receipt_name,
        "manifest": _MANIFEST_NAME,
    }


def main() -> int:
    try:
        result = probe_b2_readonly_key(dict(os.environ))
    except ProbeError as exc:
        details = [f"error_code={exc.code}"]
        if exc.error_type:
            details.append(f"error_type={exc.error_type}")
        if exc.http_status is not None:
            details.append(f"http_status={exc.http_status}")
        if exc.exit_code is not None:
            details.append(f"exit_code={exc.exit_code}")
        if exc.upstream_error_class:
            details.append(f"upstream_error_class={exc.upstream_error_class}")
        if exc.upstream_http_status is not None:
            details.append(f"upstream_http_status={exc.upstream_http_status}")
        if exc.object_type:
            details.append(f"object_type={exc.object_type}")
        if exc.unsafe_capabilities:
            details.append(f"unsafe_capabilities={','.join(exc.unsafe_capabilities)}")
        if exc.unexpected_capabilities:
            details.append(f"unexpected_capabilities={','.join(exc.unexpected_capabilities)}")
        print("B2_RESTORE_KEY_READ_LIST_PROBE=FAIL " + " ".join(details))
        return 1
    except Exception as exc:
        print(f"B2_RESTORE_KEY_READ_LIST_PROBE=FAIL error_code=unexpected_probe_error error_type={type(exc).__name__}")
        return 1
    prefix = result["name_prefix"] or "<bucket-wide>"
    capabilities = ",".join(result["capabilities"])
    print(f"B2_RESTORE_KEY_SCOPE=PASS bucket={result['bucket_name']} name_prefix={prefix} capabilities={capabilities}")
    print(
        "B2_RESTORE_KEY_READ_LIST_PROBE=PASS "
        f"listed_versions={result['listed_versions']} "
        f"archive={result['archive']} receipt={result['receipt']} manifest={result['manifest']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
