"""Non-mutating, secret-safe Module 9 environment preflight.

This checks only the current process environment. It does not load .env files,
read deployment secret stores, contact providers/databases, or activate workers.
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from layer1.onchain_providers import (
    AlchemyReadOnlyAdapter,
    ChainstackXrplReadOnlyAdapter,
    XrplClusterReadOnlyAdapter,
    _max_provider_response_bytes_from_env,
)
from layer1.onchain_receipt_config import load_onchain_receipt_config_from_env


_REQUIRED_SETTINGS = (
    "POSTGRES_DSN",
    "ONCHAIN_EXPECTED_DATABASE_NAME",
    "ONCHAIN_EXPECTED_DATABASE_HOST",
    "ONCHAIN_MIGRATION_ROLE",
    "ONCHAIN_APPLICATION_ROLE",
    "ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES",
    "ALCHEMY_API_KEY",
    "CHAINSTACK_XRPL_ENDPOINT",
    "XRPL_PROVIDER",
    "XRPL_PUBLIC_ENDPOINT",
    "ONCHAIN_RECEIPT_HMAC_KEYRING_JSON",
    "ONCHAIN_RECEIPT_ACTIVE_KEY_ID",
    "ONCHAIN_RECEIPT_TRUSTED_KEY_IDS",
)


def audit_onchain_runtime_config(environ: Optional[Mapping[str, str]] = None) -> dict:
    """Return statuses only; never return or echo endpoint/key material."""
    source = os.environ if environ is None else environ
    checks = {name: "NOT_CONFIGURED" for name in _REQUIRED_SETTINGS}
    errors = {}

    for name in ("POSTGRES_DSN", "ONCHAIN_MIGRATION_ROLE", "ONCHAIN_APPLICATION_ROLE"):
        if str(source.get(name, "")).strip():
            checks[name] = "PRESENT"
    for name in ("ONCHAIN_EXPECTED_DATABASE_NAME", "ONCHAIN_EXPECTED_DATABASE_HOST"):
        value = str(source.get(name, "")).strip()
        if value and len(value) <= 253 and not any(char.isspace() for char in value):
            checks[name] = "PASS"
        elif value:
            checks[name] = "INVALID"
            errors[name] = "INVALID_DATABASE_TARGET_IDENTITY"

    try:
        _max_provider_response_bytes_from_env(source)
        checks["ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES"] = "PASS"
    except (TypeError, ValueError):
        if str(source.get("ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES", "")).strip():
            checks["ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES"] = "INVALID"
            errors["ONCHAIN_MAX_PROVIDER_RESPONSE_BYTES"] = "INVALID_OR_ABOVE_APPROVED_CEILING"

    try:
        # Constructor-only validation. No transport is opened and no request is sent.
        AlchemyReadOnlyAdapter(source.get("ALCHEMY_API_KEY", ""), max_response_bytes=1)
        checks["ALCHEMY_API_KEY"] = "PASS"
    except (TypeError, ValueError):
        if str(source.get("ALCHEMY_API_KEY", "")).strip():
            checks["ALCHEMY_API_KEY"] = "INVALID"
            errors["ALCHEMY_API_KEY"] = "INVALID_FORMAT"

    raw_provider = str(source.get("XRPL_PROVIDER", "")).strip()
    selected_provider = raw_provider.lower() or "chainstack"
    checks["XRPL_PROVIDER"] = (
        "PASS" if selected_provider in {"chainstack", "xrplcluster"}
        and (bool(raw_provider) or bool(str(source.get("CHAINSTACK_XRPL_ENDPOINT", "")).strip()))
        else "INVALID" if raw_provider else "NOT_CONFIGURED"
    )
    if checks["XRPL_PROVIDER"] == "NOT_CONFIGURED":
        checks["CHAINSTACK_XRPL_ENDPOINT"] = "NOT_CONFIGURED"
        checks["XRPL_PUBLIC_ENDPOINT"] = "NOT_REQUIRED"
    elif checks["XRPL_PROVIDER"] == "INVALID":
        errors["XRPL_PROVIDER"] = "UNSUPPORTED_PROVIDER_SELECTION"
        checks["CHAINSTACK_XRPL_ENDPOINT"] = "NOT_REQUIRED"
        checks["XRPL_PUBLIC_ENDPOINT"] = "NOT_REQUIRED"
    elif selected_provider == "chainstack":
        checks["XRPL_PUBLIC_ENDPOINT"] = "NOT_REQUIRED"
        try:
            # Constructor-only validation; the endpoint/path is never included in output.
            ChainstackXrplReadOnlyAdapter(
                source.get("CHAINSTACK_XRPL_ENDPOINT", ""), max_response_bytes=1,
            )
            checks["CHAINSTACK_XRPL_ENDPOINT"] = "PASS"
        except (TypeError, ValueError):
            if str(source.get("CHAINSTACK_XRPL_ENDPOINT", "")).strip():
                checks["CHAINSTACK_XRPL_ENDPOINT"] = "INVALID"
                errors["CHAINSTACK_XRPL_ENDPOINT"] = "INVALID_APPROVED_ENDPOINT_PROFILE"
    else:
        checks["CHAINSTACK_XRPL_ENDPOINT"] = "NOT_REQUIRED"
        try:
            XrplClusterReadOnlyAdapter(
                source.get("XRPL_PUBLIC_ENDPOINT", ""), max_response_bytes=1,
            )
            checks["XRPL_PUBLIC_ENDPOINT"] = "PASS"
        except (TypeError, ValueError):
            if str(source.get("XRPL_PUBLIC_ENDPOINT", "")).strip():
                checks["XRPL_PUBLIC_ENDPOINT"] = "INVALID"
                errors["XRPL_PUBLIC_ENDPOINT"] = "INVALID_APPROVED_ENDPOINT_PROFILE"

    aggregation_flag = str(source.get("ONCHAIN_AGGREGATION_ENABLED", "")).strip().lower()
    if aggregation_flag == "true":
        checks["ONCHAIN_AGGREGATION_ENABLED"] = "PASS"
        threshold_name = "ONCHAIN_AGGREGATION_MINIMUM_AMOUNT_BY_MAPPING_JSON"
        scratch_name = "ONCHAIN_AGGREGATION_MAX_SCRATCH_BYTES"
        try:
            from layer1.onchain_aggregation_runtime import (
                load_max_scratch_bytes, load_minimum_amount_by_mapping,
            )
            load_max_scratch_bytes(source)
        except (TypeError, ValueError):
            raw_scratch = str(source.get(scratch_name, "")).strip()
            checks[scratch_name] = "NOT_CONFIGURED" if not raw_scratch else "INVALID"
            if raw_scratch:
                errors[scratch_name] = "INVALID_AGGREGATION_SCRATCH_BYTE_LIMIT"
        else:
            checks[scratch_name] = "PASS"
        try:
            from layer1.onchain_aggregation_runtime import load_minimum_amount_by_mapping
            thresholds = load_minimum_amount_by_mapping(source)
            for amount_text in thresholds.values():
                amount = Decimal(amount_text)
                if not amount.is_finite() or amount <= 0 or len(amount_text) > 256:
                    raise ValueError("invalid threshold")
                _sign, digits, exponent = amount.as_tuple()
                significant_digits = list(digits)
                while len(significant_digits) > 1 and significant_digits[-1] == 0:
                    significant_digits.pop()
                    exponent += 1
                if exponent < -36 or len(significant_digits) + exponent - 1 > 255:
                    raise ValueError("threshold outside supported decimal bounds")
        except (TypeError, ValueError, InvalidOperation):
            raw_thresholds = str(source.get(threshold_name, "")).strip()
            checks[threshold_name] = "NOT_CONFIGURED" if not raw_thresholds else "INVALID"
            if raw_thresholds:
                errors[threshold_name] = "INVALID_MAPPING_THRESHOLD_CONFIGURATION"
        else:
            checks[threshold_name] = "PASS"
    elif aggregation_flag not in {"", "false", "0", "no"}:
        checks["ONCHAIN_AGGREGATION_ENABLED"] = "INVALID"
        errors["ONCHAIN_AGGREGATION_ENABLED"] = "INVALID_BOOLEAN_TOGGLE"

    key_settings = (
        "ONCHAIN_RECEIPT_HMAC_KEYRING_JSON",
        "ONCHAIN_RECEIPT_ACTIVE_KEY_ID",
        "ONCHAIN_RECEIPT_TRUSTED_KEY_IDS",
    )
    try:
        config = load_onchain_receipt_config_from_env(source)
    except (TypeError, ValueError):
        for name in key_settings:
            if str(source.get(name, "")).strip():
                checks[name] = "INVALID"
                errors[name] = "INVALID_KEYRING_OR_TRUST_RELATIONSHIP"
    else:
        checks["ONCHAIN_RECEIPT_HMAC_KEYRING_JSON"] = (
            "PASS" if config.keyring else "NOT_CONFIGURED"
        )
        checks["ONCHAIN_RECEIPT_ACTIVE_KEY_ID"] = (
            "PASS" if config.active_key_id and config.active_signing_key else "NOT_CONFIGURED"
        )
        checks["ONCHAIN_RECEIPT_TRUSTED_KEY_IDS"] = (
            "PASS" if config.trusted_key_ids else "NOT_CONFIGURED"
        )

    missing = [name for name, status in checks.items() if status == "NOT_CONFIGURED"]
    blocking = [name for name, status in checks.items() if status not in {"PASS", "PRESENT", "NOT_REQUIRED"}]
    return {
        "status": "BLOCKED" if blocking else "CONFIGURED_BUT_NOT_ACTIVATED",
        "checks": checks,
        "missing_settings": missing,
        "blocking_settings": blocking,
        "validation_errors": errors,
        "runtime_activation": "NOT_VERIFIED",
        "side_effects": {
            "provider_calls": 0,
            "database_connections": 0,
            "writes": 0,
        },
        "limitations": [
            "Checks only the current process environment; does not inspect Render or GitHub secret stores.",
            "Does not load .env files or print secret values, endpoint paths, or key IDs.",
            "Does not prove production runtime composition, network egress, key custody, or owner policy approval.",
            "Does not compare aggregation thresholds with the live verified-mapping inventory; exact coverage is enforced by runtime construction.",
            "The aggregation scratch-byte limit is per run and does not establish a host-wide concurrent-process disk quota or low-disk alert.",
            "Does not contact providers or databases and does not activate Module 9.",
        ],
    }


def main() -> int:
    report = audit_onchain_runtime_config()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "CONFIGURED_BUT_NOT_ACTIVATED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
