"""Run a real, non-production B2 conditional-PUT concurrency acceptance test.

The test writes one Object-Lock-retained object to a dedicated bucket. It never
cleans up the object; use a disposable bucket whose name ends in '-acceptance'.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import secrets
import threading
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layer1.onchain_b2_evidence import B2ImmutableEvidenceObjectStore


def run_conditional_write_acceptance(store, *, object_id: str | None = None) -> dict:
    """Race two different bodies against one object key and verify the winner."""
    if object_id is None:
        object_id = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    if not isinstance(object_id, str) or len(object_id) != 64 or any(c not in "0123456789abcdef" for c in object_id):
        raise ValueError("acceptance object ID must be a lowercase SHA-256 hex digest")
    barrier = threading.Barrier(2)
    payloads = (b"acceptance-writer-a", b"acceptance-writer-b")

    def write(payload):
        barrier.wait(timeout=10)
        return store.put_if_absent(object_id, payload)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, payload) for payload in payloads]
        outcomes = [future.result(timeout=30) for future in futures]
    if outcomes.count(True) != 1 or outcomes.count(False) != 1:
        raise RuntimeError("B2 conditional-write acceptance failed: expected exactly one successful writer")
    stored = store.get(object_id)
    if stored not in payloads:
        raise RuntimeError("B2 conditional-write acceptance failed: stored object is not either submitted payload")
    retention = store.get_retention(object_id)
    return {
        "object_id": object_id,
        "successful_writers": outcomes.count(True),
        "rejected_writers": outcomes.count(False),
        "stored_payload": stored,
        "stored_payload_sha256": hashlib.sha256(stored).hexdigest(),
        "retention_mode": retention["mode"],
        "retained_until_utc": retention["retain_until"].isoformat(),
    }


def _build_store_from_env(environ):
    endpoint = str(environ.get("B2_EVIDENCE_S3_ENDPOINT", "")).strip().rstrip("/")
    bucket = str(environ.get("B2_EVIDENCE_ACCEPTANCE_BUCKET", "")).strip()
    production_bucket = str(environ.get("B2_EVIDENCE_BUCKET", "")).strip()
    access_id = str(environ.get("B2_EVIDENCE_APPLICATION_KEY_ID", "")).strip()
    secret = str(environ.get("B2_EVIDENCE_APPLICATION_KEY", "")).strip()
    retention_raw = str(environ.get("B2_EVIDENCE_RETENTION_DAYS", "")).strip()
    mode = str(environ.get("B2_EVIDENCE_RETENTION_MODE", "")).strip().upper()
    if not bucket or not bucket.endswith("-acceptance") or bucket == production_bucket:
        raise ValueError("acceptance bucket must be dedicated, distinct from production, and end with '-acceptance'")
    if not all((endpoint, access_id, secret, retention_raw, mode)):
        raise ValueError("B2 endpoint, acceptance credentials and retention configuration are required")
    if not retention_raw.isdigit() or not 1 <= int(retention_raw) <= 3000:
        raise ValueError("B2 retention days must be between 1 and 3000")
    import boto3
    from botocore.config import Config
    client = boto3.client(
        "s3", endpoint_url=endpoint, region_name=endpoint.split(".")[1],
        aws_access_key_id=access_id, aws_secret_access_key=secret,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    store = B2ImmutableEvidenceObjectStore(
        client, bucket=bucket, retention_days=int(retention_raw),
        retention_mode=mode, endpoint_url=endpoint,
    )
    store.validate_bucket_configuration()
    return store, bucket


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-nonproduction", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ
    if not args.confirm_nonproduction or env.get("B2_EVIDENCE_ACCEPTANCE_ACK") != "I_UNDERSTAND_THIS_WRITES_A_LOCKED_TEST_OBJECT":
        parser.error("requires --confirm-nonproduction and B2_EVIDENCE_ACCEPTANCE_ACK exact acknowledgement")
    try:
        store, bucket = _build_store_from_env(env)
        result = run_conditional_write_acceptance(store)
    except Exception as exc:
        parser.exit(2, f"FAIL: {type(exc).__name__}: {exc}\n")
    result.pop("stored_payload")
    result.update({"bucket": bucket, "tested_at_utc": datetime.now(timezone.utc).isoformat(), "status": "PASS"})
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
