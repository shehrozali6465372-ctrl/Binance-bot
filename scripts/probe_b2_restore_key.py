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
_FORBIDDEN_CAPABILITIES = {"bypassGovernance", "shareFiles", "listKeys", "listAllBucketNames"}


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
        raise ValueError(f"B2 restore-key authorization failed (error_type={type(exc).__name__})") from None
    allowed = payload.get("apiInfo", {}).get("storageApi", {}).get("allowed")
    if not isinstance(allowed, dict):
        raise ValueError("B2 restore-key authorization response has no storage allowed scope")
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
        raise ValueError("B2 restore key is not restricted to the expected bucket")
    capabilities = allowed.get("capabilities")
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise ValueError("B2 restore key capability list is invalid")
    capability_set = set(capabilities)
    if not _REQUIRED_CAPABILITIES.issubset(capability_set):
        raise ValueError("B2 restore key requires listFiles and readFiles capabilities")
    unsafe = {item for item in capability_set if item.startswith(("write", "delete")) or item in _FORBIDDEN_CAPABILITIES}
    if unsafe:
        raise ValueError("B2 restore key has write/delete capabilities or other elevated access")
    name_prefix = allowed.get("namePrefix")
    target_prefix = "postgres/daily/"
    if name_prefix and (not isinstance(name_prefix, str) or not target_prefix.startswith(name_prefix)):
        raise ValueError("B2 restore key namePrefix does not permit postgres/daily/")
    return tuple(sorted(capability_set)), name_prefix

def probe_b2_readonly_key(source: dict[str, str]) -> dict[str, Any]:
    bucket = source.get("B2_BUCKET_NAME", "").strip()
    account = source.get("B2_RESTORE_APPLICATION_KEY_ID", "").strip()
    key = source.get("B2_RESTORE_APPLICATION_KEY", "").strip()
    if not all((bucket, account, key)):
        raise ValueError("dedicated read/list-only B2 restore credentials and bucket are required")
    if not re.fullmatch(r"[a-z0-9-]+", bucket):
        raise ValueError("B2 bucket name is invalid")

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
        raise ValueError(f"B2 read-only version listing failed (error_type={type(exc).__name__})") from None
    try:
        inventory = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ValueError("B2 read-only version inventory is invalid JSON") from None
    if not isinstance(inventory, list):
        raise ValueError("B2 read-only version inventory must be a JSON array")

    names = {
        item.get("Name") or item.get("Path")
        for item in inventory
        if isinstance(item, dict) and not item.get("IsDir")
    }
    archives = [name for name in names if isinstance(name, str) and _ARCHIVE_NAME.fullmatch(name)]
    if not archives:
        raise ValueError("no encrypted production backup archive was listed")
    latest_archive = max(archives, key=lambda name: _ARCHIVE_NAME.fullmatch(name).group("stamp"))
    receipt_name = latest_archive + ".receipt.json"
    if receipt_name not in names:
        raise ValueError("latest backup receipt is missing from the B2 listing")
    if _MANIFEST_NAME not in names:
        raise ValueError("backup RPO manifest is missing from the B2 listing")

    for name in (receipt_name, _MANIFEST_NAME):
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
            raise ValueError(f"B2 read-only object read failed for {name} (error_type={type(exc).__name__})") from None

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
    except Exception as exc:
        print(f"B2_RESTORE_KEY_READ_LIST_PROBE=FAIL error_type={type(exc).__name__}")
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
