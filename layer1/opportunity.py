"""Deterministic opportunity gate with explicit, externally approved policy (Module 14)."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from typing import Mapping, Optional, Sequence


FACTOR_NAMES = (
    "evidence_strength", "timeliness", "materiality",
    "audience_usefulness", "novelty", "risk_control",
)


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ValueError("opportunity timestamps must be ISO-8601") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("opportunity timestamps must include timezone")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class OpportunityPolicy:
    policy_version: str
    weights: Mapping[str, float]
    proceed_threshold: float
    defer_threshold: float
    max_eligibility_age_seconds: int = 300

    def validate(self) -> None:
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise ValueError("opportunity policy version is required")
        if set(self.weights) != set(FACTOR_NAMES):
            raise ValueError("opportunity policy must define every named factor exactly once")
        values = list(self.weights.values())
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in values):
            raise ValueError("opportunity weights must be finite non-negative numbers")
        if not math.isclose(sum(values), 1.0, rel_tol=0, abs_tol=1e-9):
            raise ValueError("opportunity weights must sum to 1.0")
        thresholds = (self.proceed_threshold, self.defer_threshold)
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in thresholds
        ) or not 0 <= self.defer_threshold < self.proceed_threshold <= 100:
            raise ValueError("opportunity thresholds must be finite numbers satisfying 0 <= defer < proceed <= 100")
        if isinstance(self.max_eligibility_age_seconds, bool) or not isinstance(self.max_eligibility_age_seconds, int) or self.max_eligibility_age_seconds <= 0:
            raise ValueError("eligibility age bound must be a positive integer")


@dataclass(frozen=True)
class OpportunityDecision:
    state: str
    score: Optional[float]
    reasons: tuple[str, ...]
    policy_version: str
    decision_id: str
    input_snapshot_json: str = "{}"



_FACTOR_ASSESSMENT_STATUSES = frozenset({
    "READY", "MISSING", "STALE", "CONFLICTED", "UNVERIFIED",
})
_SUBFEATURE_AVAILABILITIES = frozenset({
    "AVAILABLE", "MISSING", "STALE", "CONFLICTED", "UNVERIFIED",
})
_SHA256_LENGTH = 64


def _required_text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(field + " must be a non-empty string")
    return value


def _utc_timestamp(value, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(field + " must be a UTC ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(field + " must be a UTC ISO-8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError(field + " must be a UTC ISO-8601 timestamp")
    return parsed.astimezone(timezone.utc)


def _validate_v2_subfeature(
    subfeature, *, asset_id: str, cutoff: datetime, schema_version: int = 2,
) -> None:
    required = {
        "feature_key", "asset_id", "availability", "raw_value", "normalized_value",
        "unit", "source_refs", "source_payload_hashes", "provider_timestamp",
        "event_at", "event_time_semantics", "published_at", "updated_at",
        "observed_at", "window_start_at",
        "window_end_at", "transformation_id", "transformation_version",
        "baseline_id", "baseline_version", "source_dependency_group",
        "quality_flags", "missing_reason",
    }
    if schema_version in (3, 4):
        required.add("source_provenance")
    if schema_version == 4:
        required.discard("source_payload_hashes")
        required.add("source_hashes")
    optional = {"claim_refs"} if schema_version in (3, 4) else set()
    if not isinstance(subfeature, dict) or not required.issubset(subfeature) or set(subfeature) - required - optional:
        raise ValueError("factor subfeature provenance fields are incomplete or unknown")
    _required_text(subfeature["feature_key"], "subfeature feature_key")
    if subfeature["asset_id"] != asset_id:
        raise ValueError("factor subfeature asset identity does not match decision asset")
    availability = subfeature["availability"]
    if not isinstance(availability, str) or availability not in _SUBFEATURE_AVAILABILITIES:
        raise ValueError("factor subfeature availability is not supported")
    _required_text(subfeature["unit"], "subfeature unit")
    refs = subfeature["source_refs"]
    if (not isinstance(refs, list)
            or any(not isinstance(ref, str) or not ref.strip() for ref in refs)
            or len(refs) != len(set(refs))):
        raise ValueError("factor subfeature source references are invalid")
    if availability == "AVAILABLE" and not refs:
        raise ValueError("available factor subfeature requires at least one source reference")
    if schema_version in (3, 4):
        if "claim_refs" in subfeature:
            claim_refs = subfeature["claim_refs"]
            if (not isinstance(claim_refs, list) or any(not isinstance(value, str) or not value.strip() for value in claim_refs)
                    or len(claim_refs) != len(set(claim_refs))):
                raise ValueError("v3 factor claim references are invalid")
        provenance = subfeature["source_provenance"]
        if (not isinstance(provenance, list) or len(provenance) != len(refs)
                or any(not isinstance(item, dict) for item in provenance)):
            raise ValueError("v3 factor source provenance must match source references")
        provenance_ids = [item.get("evidence_id") for item in provenance]
        if (any(not isinstance(value, str) or not value.strip() for value in provenance_ids)
                or len(provenance_ids) != len(set(provenance_ids))
                or set(provenance_ids) != set(refs)):
            raise ValueError("v3 factor source provenance IDs must match source references")
    if schema_version == 4:
        hashes = subfeature["source_hashes"]
        if (not isinstance(hashes, list)
                or any(not isinstance(item, dict)
                       or set(item) != {"evidence_id", "sha256", "kind"}
                       or not isinstance(item.get("evidence_id"), str)
                       or not item["evidence_id"].strip()
                       or not isinstance(item.get("sha256"), str)
                       or len(item["sha256"]) != _SHA256_LENGTH
                       or any(char not in "0123456789abcdef" for char in item["sha256"])
                       or not isinstance(item.get("kind"), str)
                       or item["kind"] in {"", "UNSPECIFIED"}
                       for item in hashes)
                or len({item["evidence_id"] for item in hashes}) != len(hashes)):
            raise ValueError("factor subfeature source hash metadata is invalid")
    else:
        hashes = subfeature["source_payload_hashes"]
        if (not isinstance(hashes, list)
                or any(not isinstance(value, str) or len(value) != _SHA256_LENGTH
                       or any(char not in "0123456789abcdef" for char in value)
                       for value in hashes)
                or len(hashes) != len(set(hashes))):
            raise ValueError("factor subfeature source payload hashes must be lowercase SHA-256")
    flags = subfeature["quality_flags"]
    if (not isinstance(flags, list)
            or any(not isinstance(flag, str) or not flag.strip() for flag in flags)
            or len(flags) != len(set(flags))):
        raise ValueError("factor subfeature quality flags are invalid")
    event_at = subfeature["event_at"]
    event_semantics = subfeature["event_time_semantics"]
    if event_at is None:
        if event_semantics is not None:
            raise ValueError("factor subfeature event-time semantics require event_at")
    else:
        event_time = _utc_timestamp(event_at, "subfeature event_at")
        if event_time > cutoff and event_semantics != "SCHEDULED_FUTURE_EVENT":
            raise ValueError("future event_at requires explicit SCHEDULED_FUTURE_EVENT semantics")
        if event_time <= cutoff and (
            not isinstance(event_semantics, str)
            or event_semantics not in {"OBSERVED_EVENT_TIME", "SCHEDULED_FUTURE_EVENT"}
        ):
            raise ValueError("past event_at requires explicit event-time semantics")
    for field in ("provider_timestamp", "published_at", "updated_at", "observed_at"):
        value = subfeature[field]
        if field == "observed_at" and value is None:
            raise ValueError("factor subfeature observed_at is required")
        if value is not None and _utc_timestamp(value, "subfeature " + field) > cutoff:
            raise ValueError("factor subfeature source timestamp is after decision cutoff")
    start, end = subfeature["window_start_at"], subfeature["window_end_at"]
    if (start is None) != (end is None):
        raise ValueError("factor subfeature measurement window requires both boundaries")
    if start is not None:
        start_time = _utc_timestamp(start, "subfeature window_start_at")
        end_time = _utc_timestamp(end, "subfeature window_end_at")
        if start_time > end_time or end_time > cutoff:
            raise ValueError("factor subfeature measurement window is invalid for decision cutoff")
    for left, right, label in (
        ("transformation_id", "transformation_version", "transformation"),
        ("baseline_id", "baseline_version", "baseline"),
    ):
        first, second = subfeature[left], subfeature[right]
        if (first is None) != (second is None):
            raise ValueError("factor subfeature " + label + " ID/version must be supplied together")
        if first is not None:
            _required_text(first, "subfeature " + left)
            _required_text(second, "subfeature " + right)
    if subfeature["normalized_value"] is not None:
        if subfeature["transformation_id"] is None:
            raise ValueError("normalized factor subfeature requires transformation provenance")
        if subfeature["baseline_id"] is None:
            raise ValueError("normalized factor subfeature requires baseline provenance")
    dependency = subfeature["source_dependency_group"]
    if dependency is not None:
        _required_text(dependency, "subfeature source_dependency_group")
    missing_reason = subfeature["missing_reason"]
    if availability == "AVAILABLE":
        if subfeature["raw_value"] is None or missing_reason is not None:
            raise ValueError("available factor subfeature must have raw value and no missing reason")
    else:
        if subfeature["raw_value"] is not None or subfeature["normalized_value"] is not None:
            raise ValueError("unavailable factor subfeature cannot contain measured values")
        _required_text(missing_reason, "subfeature missing_reason")



def group_independent_evidence_records(evidence_records: Sequence[object]) -> tuple[tuple[object, ...], ...]:
    """Group records that share any known origin/dependency token.

    A group is one provenance cluster, not a claim that its members are copies.
    Missing lineage/content hashes are not fabricated; source_family remains the
    conservative fallback so two records from one provider family never inflate
    an independent-source count.
    """
    records = tuple(evidence_records)
    parent = list(range(len(records)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    seen: dict[tuple[str, str], int] = {}
    for index, record in enumerate(records):
        tokens = []
        for field, namespace in (("source_family", "family"), ("lineage_id", "lineage"), ("content_hash", "content")):
            value = getattr(record, field, None)
            if isinstance(value, str) and value.strip():
                tokens.append((namespace, value.strip()))
        for token in tokens:
            previous = seen.get(token)
            if previous is None:
                seen[token] = index
            else:
                union(index, previous)

    grouped: dict[int, list[object]] = {}
    for index, record in enumerate(records):
        grouped.setdefault(find(index), []).append(record)
    return tuple(tuple(grouped[key]) for key in sorted(grouped))


def validate_factor_claim_support(
    *, factor_name: str, claim_refs: Sequence[str], source_refs: Sequence[str],
    registry_payload: Mapping[str, object], expected_asset_id: str,
) -> tuple[dict[str, object], ...]:
    """Resolve factor evidence to explicit, verified claim results in one registry.

    Evidence strength and materiality require claim-level support. Other factors
    may use direct measurements, but any supplied claim_refs are still checked.
    This validates linkage/state, not semantic truth beyond the claim verifier.
    """
    from layer1.evidence_verification import (
        Claim, EvidenceRecord, EvidenceVerificationEngine,
        _restore_evidence_record_proof,
    )

    if factor_name not in FACTOR_NAMES:
        raise ValueError("factor name is not recognized for claim support")
    required_claim_factors = {"evidence_strength", "materiality"}
    if not isinstance(claim_refs, (list, tuple)) or any(
        not isinstance(value, str) or len(value) != _SHA256_LENGTH
        or any(char not in "0123456789abcdef" for char in value)
        for value in claim_refs
    ) or len(claim_refs) != len(set(claim_refs)):
        raise ValueError("factor claim references are invalid")
    if factor_name in required_claim_factors and not claim_refs:
        raise ValueError("factor claim references are required for this factor")
    if not isinstance(source_refs, (list, tuple)) or any(
        not isinstance(value, str) or not value for value in source_refs
    ) or len(source_refs) != len(set(source_refs)):
        raise ValueError("factor source references are invalid for claim support")
    if not isinstance(registry_payload, Mapping):
        raise ValueError("claim registry payload is required for claim support")
    raw_claims = registry_payload.get("claims")
    raw_results = registry_payload.get("results")
    raw_evidence = registry_payload.get("evidence_records")
    if (not isinstance(raw_claims, list) or not isinstance(raw_results, list)
            or not isinstance(raw_evidence, list)):
        raise ValueError("claim registry claims/evidence/results are invalid")

    evidence_by_id = {}
    from dataclasses import fields as dataclass_fields
    evidence_fields = {
        item.name for item in dataclass_fields(EvidenceRecord)
        if item.name != "_provenance_proof"
    }
    _new_provenance_fields = {
        "source_authority_id", "independence_group", "source_receipt_key_id",
        "source_receipt", "source_receipt_payload",
    }
    legacy_evidence_fields = evidence_fields - {"content_hash_kind"} - _new_provenance_fields
    previous_v2_evidence_fields = evidence_fields - _new_provenance_fields
    current_without_hash_kind_fields = evidence_fields - {"content_hash_kind"}
    registry_schema_version = registry_payload.get("schema_version", 1)
    if (isinstance(registry_schema_version, bool)
            or not isinstance(registry_schema_version, int)
            or registry_schema_version not in (1, 2)):
        raise ValueError("claim registry schema version is unsupported")
    for raw in raw_evidence:
        allowed_fields = legacy_evidence_fields if registry_schema_version == 1 else evidence_fields
        accepted_shapes = (
            allowed_fields | {"evidence_id"},
            previous_v2_evidence_fields | {"evidence_id"},
            current_without_hash_kind_fields | {"evidence_id"},
            evidence_fields | {"evidence_id"},
            evidence_fields | {"_provenance_proof", "evidence_id"},
        )
        if not isinstance(raw, Mapping) or set(raw) not in accepted_shapes:
            raise ValueError("claim registry contains invalid evidence provenance")
        if raw.get("_provenance_proof") is not None:
            raise ValueError("serialized evidence must not carry an in-process provenance proof")
        values = {key: raw[key] for key in allowed_fields if key in raw}
        try:
            record = EvidenceRecord(**values)
            record.validate()
            _restore_evidence_record_proof(record)
        except (TypeError, ValueError):
            raise ValueError("claim registry contains invalid evidence provenance") from None
        if raw.get("evidence_id") != record.evidence_id or record.evidence_id in evidence_by_id:
            raise ValueError("claim registry evidence identity is invalid or ambiguous")
        evidence_by_id[record.evidence_id] = record

    claims_by_id = {}
    for raw in raw_claims:
        if not isinstance(raw, Mapping):
            raise ValueError("claim registry contains an invalid claim")
        values = {key: value for key, value in raw.items() if key != "claim_id"}
        if isinstance(values.get("evidence_ids"), list):
            values["evidence_ids"] = tuple(values["evidence_ids"])
        try:
            claim = Claim(**values)
            claim.validate()
        except (TypeError, ValueError):
            raise ValueError("claim registry contains an invalid claim") from None
        if raw.get("claim_id") != claim.claim_id or claim.claim_id in claims_by_id:
            raise ValueError("claim registry claim identity is invalid or ambiguous")
        claims_by_id[claim.claim_id] = claim

    results_by_id = {}
    result_fields = {
        "claim_id", "state", "evidence_ids", "supporting_evidence_ids",
        "contradicting_evidence_ids", "independent_source_count", "source_lineage", "issues",
    }
    for raw in raw_results:
        if not isinstance(raw, Mapping) or set(raw) != result_fields:
            raise ValueError("claim registry contains an invalid verification result shape")
        claim_id = raw.get("claim_id")
        if (not isinstance(claim_id, str) or len(claim_id) != _SHA256_LENGTH
                or any(char not in "0123456789abcdef" for char in claim_id)
                or claim_id in results_by_id):
            raise ValueError("claim registry verification result identity is invalid or ambiguous")
        if raw.get("state") not in {"VERIFIED", "CORROBORATED", "UNVERIFIED", "CONTRADICTED", "STALE"}:
            raise ValueError("claim registry verification result state is invalid")
        def valid_result_ids(values):
            return (isinstance(values, (list, tuple)) and all(
                isinstance(value, str) and len(value) == _SHA256_LENGTH
                and all(char in "0123456789abcdef" for char in value)
                for value in values
            ) and len(values) == len(set(values)))
        if any(not valid_result_ids(raw.get(name)) for name in (
            "evidence_ids", "supporting_evidence_ids", "contradicting_evidence_ids",
        )):
            raise ValueError("claim registry verification result evidence linkage is invalid or duplicated")
        count = raw.get("independent_source_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("claim registry verification result independent-source count is invalid")
        lineage = raw.get("source_lineage")
        issues = raw.get("issues")
        if (not isinstance(lineage, Mapping)
                or any(not isinstance(key, str) or not isinstance(value, str) or not value
                       for key, value in lineage.items())
                or not isinstance(issues, (list, tuple))
                or any(not isinstance(issue, str) or not issue for issue in issues)
                or len(issues) != len(set(issues))):
            raise ValueError("claim registry verification result lineage or issues are invalid")
        results_by_id[claim_id] = raw
    if set(results_by_id) != set(claims_by_id):
        raise ValueError("claim registry claim and verification result references do not match")
    # Preserve actionable factor-level diagnostics before replay consistency checks.
    # The replay below remains the final canonical integrity gate for every result.
    for claim_id in claim_refs:
        claim = claims_by_id.get(claim_id)
        result = results_by_id.get(claim_id)
        if claim is None or result is None:
            raise ValueError("factor claim reference does not resolve in selected registry")
        if claim.asset_id != expected_asset_id and claim.subject != expected_asset_id:
            raise ValueError("factor claim asset identity does not match decision asset")
        if result.get("state") not in {"VERIFIED", "CORROBORATED"}:
            raise ValueError("factor claim is not VERIFIED or CORROBORATED")
    for claim_id, result in results_by_id.items():
        claim = claims_by_id[claim_id]
        supporting = result["supporting_evidence_ids"]
        contradicting = result["contradicting_evidence_ids"]
        expected_ids = set(claim.evidence_ids) | set(supporting) | set(contradicting)
        if set(result["evidence_ids"]) != expected_ids:
            raise ValueError("claim registry verification result evidence linkage is inconsistent")
        linked_ids = set(supporting) | set(contradicting)
        if not linked_ids.issubset(evidence_by_id):
            raise ValueError("claim registry verification result evidence linkage is unresolved")
        expected_lineage = {
            evidence_id: EvidenceVerificationEngine._lineage_key(evidence_by_id[evidence_id])
            for evidence_id in linked_ids
        }
        if dict(result["source_lineage"]) != expected_lineage:
            raise ValueError("claim registry verification result source lineage is inconsistent")
        if result["independent_source_count"] != EvidenceVerificationEngine._independent_source_count(
            tuple(evidence_by_id[value] for value in supporting)
        ):
            raise ValueError("claim registry independent-source count does not match recomputed evidence grouping")

    # A digest proves payload integrity, not that a result was derived from its
    # claims/evidence. Replay the deterministic verifier and compare full results.
    from dataclasses import asdict
    replayed = EvidenceVerificationEngine().verify(
        tuple(claims_by_id.values()), tuple(evidence_by_id.values()),
    )
    replayed_by_id = {item.claim_id: item for item in replayed.results}
    for claim_id, result in results_by_id.items():
        canonical_result = json.loads(json.dumps(asdict(replayed_by_id[claim_id]), allow_nan=False))
        normalized_result = json.loads(json.dumps(dict(result), allow_nan=False))
        if normalized_result != canonical_result:
            raise ValueError("claim registry verification result does not match deterministic evidence replay")

    validated = []
    covered_evidence = set()
    for claim_id in claim_refs:
        claim = claims_by_id.get(claim_id)
        result = results_by_id.get(claim_id)
        if claim is None or result is None:
            raise ValueError("factor claim reference does not resolve in selected registry")
        if claim.asset_id != expected_asset_id and claim.subject != expected_asset_id:
            raise ValueError("factor claim asset identity does not match decision asset")
        if claim.claim_type not in {"CONFIRMED_FACT", "SOURCE_ASSERTION"}:
            raise ValueError("factor claim type is not eligible as verified claim support")
        if result.get("state") not in {"VERIFIED", "CORROBORATED"}:
            raise ValueError("factor claim is not VERIFIED or CORROBORATED")
        supporting = result.get("supporting_evidence_ids")
        contradicting = result.get("contradicting_evidence_ids")
        issues = result.get("issues")
        valid_evidence_ids = lambda values: (
            isinstance(values, (list, tuple)) and all(
                isinstance(value, str) and len(value) == _SHA256_LENGTH
                and all(char in "0123456789abcdef" for char in value)
                for value in values
            ) and len(values) == len(set(values))
        )
        if (not valid_evidence_ids(supporting) or not supporting
                or not valid_evidence_ids(contradicting)):
            raise ValueError("factor claim verification contains invalid or duplicate evidence IDs")
        if contradicting:
            raise ValueError("factor claim verification contains contradicting evidence")
        if (not isinstance(issues, (list, tuple))
                or any(not isinstance(issue, str) or not issue for issue in issues)
                or issues):
            raise ValueError("factor claim verification contains unresolved issues")
        evidence_ids = result.get("evidence_ids")
        if (not valid_evidence_ids(evidence_ids)
                or not set(supporting).issubset(set(evidence_ids))):
            raise ValueError("factor claim supporting evidence linkage is invalid or duplicated")
        if not set(supporting).intersection(source_refs):
            raise ValueError("verified claim does not support referenced factor evidence")
        if not set(supporting).issubset(set(claim.evidence_ids)):
            raise ValueError("factor claim supporting evidence is not linked by the claim")
        try:
            supporting_records = tuple(evidence_by_id[value] for value in supporting)
        except KeyError:
            raise ValueError("factor claim supporting evidence is missing from registry") from None
        actual_independent_count = len(group_independent_evidence_records(supporting_records))
        recorded_independent_count = result.get("independent_source_count")
        if (isinstance(recorded_independent_count, bool)
                or not isinstance(recorded_independent_count, int)
                or recorded_independent_count != actual_independent_count):
            raise ValueError("factor claim independent-source count does not match provenance groups")
        covered_evidence.update(supporting)
        validated.append({
            "claim_id": claim_id, "state": result["state"],
            "claim_type": claim.claim_type,
            "supporting_evidence_ids": sorted(supporting),
            "independent_source_count": actual_independent_count,
        })
    if factor_name in required_claim_factors and not set(source_refs).issubset(covered_evidence):
        raise ValueError("factor source evidence contains records not supported by referenced claims")
    return tuple(validated)


def resolve_factor_source_provenance(
    subfeature, registry_snapshot, *, expected_registry_verification_id: str,
    expected_asset_id: str, decision_cutoff_at: str, hash_contract_version: int = 3,
):
    """Resolve exact v3/v4 factor evidence references against one immutable registry.

    This is deliberately additive to v1/v2 snapshot validation. It verifies the
    persisted registry digest, reconstructs EvidenceRecord identities, compares
    every copied provenance field, and enforces asset and point-in-time bounds.
    It does not infer claim support, source authority, or independence.
    """
    from dataclasses import asdict, fields
    from layer1.evidence_verification import (
        EvidenceRecord, verify_claim_registry_payload,
        _restore_evidence_record_proof,
    )

    if not isinstance(registry_snapshot, Mapping):
        raise ValueError("claim registry snapshot is required for source resolution")
    registry_id = registry_snapshot.get("verification_id")
    payload = registry_snapshot.get("payload")
    if registry_id != expected_registry_verification_id:
        raise ValueError("claim registry snapshot ID does not match factor provenance")
    verified = False
    for ensure_ascii in (True, False):
        try:
            verify_claim_registry_payload(registry_id, payload, ensure_ascii=ensure_ascii)
            verified = True
            break
        except ValueError:
            continue
    if not verified:
        raise ValueError("claim registry snapshot digest mismatch")

    if not isinstance(payload, Mapping) or not isinstance(payload.get("evidence_records"), list):
        raise ValueError("claim registry evidence records are invalid")
    if not isinstance(subfeature, Mapping):
        raise ValueError("factor subfeature source provenance is invalid")
    refs = subfeature.get("source_refs")
    copied = subfeature.get("source_provenance")
    if (not isinstance(refs, list) or not refs
            or any(not isinstance(ref, str) or not ref.strip() for ref in refs)
            or len(refs) != len(set(refs))):
        raise ValueError("factor source references are invalid")
    if (not isinstance(copied, list) or len(copied) != len(refs)
            or any(not isinstance(item, Mapping) for item in copied)):
        raise ValueError("factor per-source provenance does not match source references")

    cutoff = _utc_timestamp(decision_cutoff_at, "decision_cutoff_at")
    _required_text(expected_asset_id, "expected asset identity")
    record_fields = {
        item.name for item in fields(EvidenceRecord)
        if item.name != "_provenance_proof"
    }
    _new_provenance_fields = {
        "source_authority_id", "independence_group", "source_receipt_key_id",
        "source_receipt", "source_receipt_payload",
    }
    legacy_record_fields = record_fields - {"content_hash_kind"} - _new_provenance_fields
    previous_v2_record_fields = record_fields - _new_provenance_fields
    current_without_hash_kind_record_fields = record_fields - {"content_hash_kind"}
    registry_schema_version = payload.get("schema_version", 1)
    if (isinstance(registry_schema_version, bool)
            or not isinstance(registry_schema_version, int)
            or registry_schema_version not in (1, 2)):
        raise ValueError("claim registry schema version is unsupported")
    if (isinstance(hash_contract_version, bool)
            or not isinstance(hash_contract_version, int)
            or hash_contract_version not in (3, 4)):
        raise ValueError("factor source hash contract version is unsupported")
    by_id = {}
    for raw in payload["evidence_records"]:
        allowed_record_fields = record_fields if registry_schema_version == 2 else legacy_record_fields
        # Early in-development v2 fixtures may omit the top-level marker while
        # serializing current dataclasses; accept either complete representation.
        accepted_shapes = (
            allowed_record_fields | {"evidence_id"},
            previous_v2_record_fields | {"evidence_id"},
            current_without_hash_kind_record_fields | {"evidence_id"},
            record_fields | {"evidence_id"},
            record_fields | {"_provenance_proof", "evidence_id"},
        )
        if not isinstance(raw, Mapping) or set(raw) not in accepted_shapes:
            raise ValueError("claim registry evidence record fields are invalid")
        if raw.get("_provenance_proof") is not None:
            raise ValueError("serialized evidence must not carry an in-process provenance proof")
        evidence_id = raw.get("evidence_id")
        values = {key: raw[key] for key in record_fields if key in raw}
        try:
            record = EvidenceRecord(**values)
            record.validate()
            _restore_evidence_record_proof(record)
        except (TypeError, ValueError):
            raise ValueError("claim registry evidence record is invalid") from None
        if record.evidence_id != evidence_id:
            raise ValueError("claim registry evidence record identity mismatch")
        previous = by_id.get(evidence_id)
        if previous is not None and previous != record:
            raise ValueError("claim registry contains ambiguous evidence references")
        by_id[evidence_id] = record

    copied_by_id = {}
    for item in copied:
        evidence_id = item.get("evidence_id")
        if not isinstance(evidence_id, str) or evidence_id in copied_by_id:
            raise ValueError("factor per-source provenance contains duplicate or invalid evidence IDs")
        copied_by_id[evidence_id] = item
    if set(copied_by_id) != set(refs):
        raise ValueError("factor source provenance does not match source references")

    resolved = []
    payload_hashes = set()
    typed_hashes = []
    for evidence_id in refs:
        record = by_id.get(evidence_id)
        if record is None:
            raise ValueError("factor evidence reference does not exist in selected claim registry")
        if record.asset_id != expected_asset_id:
            raise ValueError("factor evidence asset identity does not match decision asset")
        for field in ("published_at", "updated_at", "observed_at", "event_at"):
            value = getattr(record, field)
            if value is not None and _utc_timestamp(value, "evidence " + field) > cutoff:
                raise ValueError("factor evidence timestamp is after decision cutoff")
        expected_copy = {
            item.name: getattr(record, item.name)
            for item in fields(record)
            if item.name != "_provenance_proof"
        } | {"evidence_id": record.evidence_id}
        actual_copy = dict(copied_by_id[evidence_id])
        if actual_copy.get("_provenance_proof") is not None:
            raise ValueError("factor copied provenance must not contain an in-process proof")
        actual_copy.pop("_provenance_proof", None)
        for optional_field in _new_provenance_fields:
            actual_copy.setdefault(optional_field, getattr(record, optional_field))
        if registry_schema_version == 1 and "content_hash_kind" not in actual_copy:
            expected_copy.pop("content_hash_kind")
        if actual_copy != expected_copy:
            raise ValueError("factor copied source provenance does not match registry record")
        if record.content_hash:
            if (len(record.content_hash) != 64
                    or any(char not in "0123456789abcdef" for char in record.content_hash)):
                raise ValueError("registry source content hash is not lowercase SHA-256")
            payload_hashes.add(record.content_hash)
            if hash_contract_version == 4:
                if record.content_hash_kind == "UNSPECIFIED":
                    raise ValueError("registry source hash metadata is unclassified")
                typed_hashes.append({
                    "evidence_id": record.evidence_id,
                    "sha256": record.content_hash,
                    "kind": record.content_hash_kind,
                })
        resolved.append(record)

    if hash_contract_version == 4:
        supplied_hashes = subfeature.get("source_hashes")
        expected_hashes = sorted(typed_hashes, key=lambda item: item["evidence_id"])
        if supplied_hashes != expected_hashes:
            raise ValueError("factor source hash metadata does not match immutable registry records")
    else:
        supplied_hashes = subfeature.get("source_payload_hashes")
        if (not isinstance(supplied_hashes, list)
                or any(not isinstance(value, str) for value in supplied_hashes)
                or len(supplied_hashes) != len(set(supplied_hashes))
                or set(supplied_hashes) != payload_hashes):
            raise ValueError("factor source payload hashes do not match registry source records")
    return tuple(resolved)


def validate_opportunity_input_snapshot(snapshot, *, expected_asset_id=None) -> int:
    """Validate legacy v1 or strict v2 opportunity snapshot; return schema version.

    Legacy snapshots deliberately retain their original structural validation and
    digest semantics. New v2 snapshots must carry complete, point-in-time factor
    provenance. This validator does not approve factor values or scoring policy.
    """
    if not isinstance(snapshot, dict) or set(snapshot) != {"policy", "inputs"}:
        raise ValueError("opportunity decision input snapshot is invalid")
    inputs = snapshot["inputs"]
    try:
        json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("opportunity decision input snapshot is not finite JSON") from None
    # Historical digest code required only the outer keys; preserve even unusual
    # legacy `inputs` JSON values rather than retroactively invalidating old IDs.
    if not isinstance(inputs, dict):
        return 1
    version = inputs.get("schema_version")
    if version is None:
        if "factor_assessments" in inputs:
            raise ValueError("versioned factor assessments require schema_version")
        return 1
    if isinstance(version, bool) or not isinstance(version, int) or version not in (1, 2, 3, 4):
        raise ValueError("opportunity decision snapshot schema version is unsupported")
    if version == 1:
        if "factor_assessments" in inputs:
            raise ValueError("legacy schema cannot contain versioned factor assessments")
        return 1
    if version in (3, 4):
        registry_id = inputs.get("registry_verification_id")
        if (not isinstance(registry_id, str) or len(registry_id) != _SHA256_LENGTH
                or any(char not in "0123456789abcdef" for char in registry_id)):
            raise ValueError("v3 opportunity snapshot requires a lowercase registry verification SHA-256")
    asset_id = _required_text(inputs.get("asset_id"), "opportunity snapshot asset_id")
    if expected_asset_id is not None and asset_id != expected_asset_id:
        raise ValueError("opportunity snapshot asset identity does not match expected asset")
    cutoff = _utc_timestamp(inputs.get("decision_cutoff_at"), "decision_cutoff_at")
    assessments = inputs.get("factor_assessments")
    if not isinstance(assessments, list) or len(assessments) != len(FACTOR_NAMES):
        raise ValueError("version 2 snapshot requires all six factors exactly once")
    seen = set()
    factor_required = {
        "factor_name", "assessment_status", "value", "rubric_version",
        "feature_pipeline_version", "source_contract_version", "subfeatures",
        "reason_codes", "evaluated_at", "decision_cutoff_at",
    }
    for factor in assessments:
        if not isinstance(factor, dict) or set(factor) != factor_required:
            raise ValueError("factor assessment fields are incomplete or unknown")
        name = factor["factor_name"]
        if name not in FACTOR_NAMES or name in seen:
            raise ValueError("factor assessments must contain each of the six factors exactly once")
        seen.add(name)
        status = factor["assessment_status"]
        if not isinstance(status, str) or status not in _FACTOR_ASSESSMENT_STATUSES:
            raise ValueError("factor assessment status is not approved for use")
        for field in ("rubric_version", "feature_pipeline_version", "source_contract_version"):
            _required_text(factor[field], "factor " + field)
        _utc_timestamp(factor["evaluated_at"], "factor evaluated_at")
        factor_cutoff = _utc_timestamp(factor["decision_cutoff_at"], "factor decision_cutoff_at")
        if factor_cutoff != cutoff:
            raise ValueError("factor decision cutoff does not match snapshot cutoff")
        reason_codes = factor["reason_codes"]
        if (not isinstance(reason_codes, list)
                or any(not isinstance(code, str) or not code.strip() for code in reason_codes)
                or len(reason_codes) != len(set(reason_codes))):
            raise ValueError("factor assessment reason codes are invalid")
        value = factor["value"]
        if status == "READY":
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 0 <= value <= 100):
                raise ValueError("READY factor assessment requires a finite value from 0 to 100")
        else:
            if value is not None:
                raise ValueError("non-READY factor assessment cannot contain a numeric value")
            if not reason_codes:
                raise ValueError("non-READY factor assessment requires reason codes")
        subfeatures = factor["subfeatures"]
        if not isinstance(subfeatures, list) or not subfeatures:
            raise ValueError("factor assessment requires at least one subfeature")
        feature_keys = [
            item.get("feature_key") if isinstance(item, dict) else None
            for item in subfeatures
        ]
        if any(not isinstance(key, str) or not key.strip() for key in feature_keys) or len(feature_keys) != len(set(feature_keys)):
            raise ValueError("factor assessment subfeature keys must be unique non-empty identifiers")
        for subfeature in subfeatures:
            _validate_v2_subfeature(
                subfeature, asset_id=asset_id, cutoff=cutoff, schema_version=version,
            )
        if status == "READY" and any(
            item["availability"] != "AVAILABLE" for item in subfeatures
        ):
            raise ValueError("READY factor assessment cannot depend on unavailable subfeatures")
    if seen != set(FACTOR_NAMES):
        raise ValueError("versioned snapshot requires all six factors exactly once")
    return version


def validate_registry_bound_opportunity_input_snapshot(
    snapshot, registry_snapshot, *, expected_asset_id=None,
) -> int:
    """Validate v3 structure and resolve every source against its exact registry."""
    version = validate_opportunity_input_snapshot(
        snapshot, expected_asset_id=expected_asset_id,
    )
    if version not in (3, 4):
        raise ValueError("registry-bound source resolution requires opportunity schema version 3 or 4")
    inputs = snapshot["inputs"]
    registry_id = inputs["registry_verification_id"]
    if (not isinstance(registry_snapshot, Mapping)
            or registry_snapshot.get("verification_id") != registry_id):
        raise ValueError("claim registry snapshot ID does not match v3 opportunity snapshot")
    cutoff = inputs["decision_cutoff_at"]
    for factor in inputs["factor_assessments"]:
        for subfeature in factor["subfeatures"]:
            resolved_records = resolve_factor_source_provenance(
                subfeature, registry_snapshot,
                expected_registry_verification_id=registry_id,
                expected_asset_id=inputs["asset_id"],
                decision_cutoff_at=cutoff,
                hash_contract_version=version,
            )
            validate_factor_claim_support(
                factor_name=factor["factor_name"],
                claim_refs=subfeature.get("claim_refs", []),
                source_refs=[record.evidence_id for record in resolved_records],
                registry_payload=registry_snapshot["payload"],
                expected_asset_id=inputs["asset_id"],
            )
    return version


def _decision_digest(
    *, state: str, score: Optional[float], reasons: tuple[str, ...],
    policy_version: str, input_snapshot_json: str,
) -> str:
    try:
        snapshot = json.loads(input_snapshot_json)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("opportunity decision input snapshot is invalid") from None
    validate_opportunity_input_snapshot(snapshot)
    payload = {
        "state": state,
        "score": score,
        "reasons": list(reasons),
        "policy_version": policy_version,
        "policy": snapshot["policy"],
        "inputs": snapshot["inputs"],
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()
    ).hexdigest()


def verify_opportunity_decision_digest(
    *, decision_id: str, state: str, score, reasons,
    policy_version: str, input_snapshot,
) -> bool:
    """Recompute a stored decision digest from a decoded SQLite/PostgreSQL record."""
    if (not isinstance(decision_id, str) or len(decision_id) != _SHA256_LENGTH
            or any(char not in "0123456789abcdef" for char in decision_id)):
        raise ValueError("opportunity decision ID must be lowercase SHA-256")
    if state not in {"PROCEED", "RESEARCH_MORE", "DEFER", "REJECT"}:
        raise ValueError("opportunity decision state is invalid for digest verification")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("opportunity decision policy version is invalid for digest verification")
    if not isinstance(reasons, (list, tuple)) or any(
        not isinstance(reason, str) or not reason.strip() for reason in reasons
    ):
        raise ValueError("opportunity decision reasons are invalid for digest verification")
    if isinstance(score, bool):
        raise ValueError("opportunity decision score is invalid for digest verification")
    if score is not None:
        try:
            score = float(score)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("opportunity decision score is invalid for digest verification") from None
        if not math.isfinite(score) or not 0 <= score <= 100:
            raise ValueError("opportunity decision score is invalid for digest verification")
    if isinstance(input_snapshot, dict):
        try:
            input_snapshot_json = json.dumps(
                input_snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError):
            raise ValueError("opportunity decision stored snapshot is invalid") from None
    elif isinstance(input_snapshot, str):
        input_snapshot_json = input_snapshot
    else:
        raise ValueError("opportunity decision stored snapshot is invalid")
    expected = _decision_digest(
        state=state, score=score, reasons=tuple(reasons),
        policy_version=policy_version, input_snapshot_json=input_snapshot_json,
    )
    if expected != decision_id:
        raise ValueError("opportunity decision stored payload digest mismatch")
    return True


class OpportunityEvaluationEngine:
    def evaluate(
        self, *,
        eligibility_status: str,
        eligibility_verified_at: str,
        research_completeness: str,
        event_state: str,
        contradiction_count: int,
        unresolved_critical_count: int,
        unsupported_causal_framing: bool,
        duplicate_angle: bool,
        materially_new: bool,
        factors: Optional[Mapping[str, float]],
        policy: Optional[OpportunityPolicy],
        now: Optional[str] = None,
        eligibility_max_age_seconds: int = 300,
        asset_id: str = "",
    ) -> OpportunityDecision:
        reasons = []
        score = None
        for name, value in (
            ("contradiction_count", contradiction_count),
            ("unresolved_critical_count", unresolved_critical_count),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(name + " must be a non-negative integer")
        for name, value in (
            ("unsupported_causal_framing", unsupported_causal_framing),
            ("duplicate_angle", duplicate_angle),
            ("materially_new", materially_new),
        ):
            if not isinstance(value, bool):
                raise ValueError(name + " must be a boolean")
        if not isinstance(eligibility_status, str) or not isinstance(research_completeness, str) or not isinstance(event_state, str):
            raise ValueError("opportunity gate states must be strings")
        if not isinstance(asset_id, str) or len(asset_id) > 256:
            raise ValueError("opportunity asset_id must be a string of at most 256 characters")
        if (
            isinstance(eligibility_max_age_seconds, bool)
            or not isinstance(eligibility_max_age_seconds, int)
            or eligibility_max_age_seconds <= 0
        ):
            raise ValueError("eligibility age bound must be a positive integer")
        if policy is not None:
            policy.validate()
        current = _time(now or datetime.now(timezone.utc).isoformat())
        verified = _time(eligibility_verified_at)
        if eligibility_status != "ELIGIBLE":
            reasons.append("BINANCE_SPOT_ELIGIBILITY_NOT_VERIFIED")
            state = "REJECT"
        elif research_completeness == "REJECT" or event_state in {"WITHDRAWN", "DISPUTED"}:
            reasons.append("RESEARCH_OR_EVENT_REJECTED")
            state = "REJECT"
        elif (current - verified).total_seconds() < 0 or (
            (current - verified).total_seconds() > (
                policy.max_eligibility_age_seconds if policy is not None
                else eligibility_max_age_seconds
            )
        ):
            reasons.append("BINANCE_SPOT_ELIGIBILITY_STALE")
            state = "DEFER"
        elif research_completeness == "DEFER" or event_state == "STALE":
            reasons.append("RESEARCH_OR_EVENT_STALE")
            state = "DEFER"
        elif research_completeness != "READY":
            reasons.append("RESEARCH_PACKAGE_NOT_COMPLETE")
            state = "RESEARCH_MORE"
        elif event_state not in {"NO_EVENT", "CONFIRMED", "DEVELOPING"}:
            reasons.append("EVENT_STATE_NOT_CONFIRMED")
            state = "DEFER"
        elif contradiction_count > 0:
            reasons.append("CONTRADICTED_EVIDENCE_PRESENT")
            state = "REJECT"
        elif unresolved_critical_count > 0:
            reasons.append("CRITICAL_EVIDENCE_UNRESOLVED")
            state = "RESEARCH_MORE"
        elif unsupported_causal_framing:
            reasons.append("CAUSAL_FRAMING_EXCEEDS_EVIDENCE")
            state = "RESEARCH_MORE"
        elif duplicate_angle and not materially_new:
            reasons.append("DUPLICATE_ANGLE_WITHOUT_MATERIAL_UPDATE")
            state = "REJECT"
        elif policy is None:
            reasons.append("APPROVED_OPPORTUNITY_SCORING_POLICY_NOT_CONFIGURED")
            state = "DEFER"
        else:
            policy.validate()
            if not isinstance(factors, Mapping) or set(factors) != set(FACTOR_NAMES):
                reasons.append("OPPORTUNITY_FACTORS_INCOMPLETE")
                state = "DEFER"
            else:
                invalid = [
                    name for name, value in factors.items()
                    if isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 0 <= value <= 100
                ]
                if invalid:
                    reasons.append("OPPORTUNITY_FACTOR_OUT_OF_RANGE:" + ",".join(sorted(invalid)))
                    state = "DEFER"
                else:
                    # A plain numeric mapping is caller-controlled input, not a
                    # registry-bound factor assessment. It may be recorded for
                    # diagnostics, but it must never authorize PROCEED. Until an
                    # approved evaluator consumes a validated immutable v3/v4
                    # assessment plus its exact ClaimRegistry, this API defers.
                    reasons.append("REGISTRY_BOUND_FACTOR_PROVENANCE_REQUIRED")
                    state = "DEFER"
        policy_version = policy.policy_version if policy else "UNCONFIGURED"
        factor_snapshot = {}
        factor_keys = []
        if isinstance(factors, Mapping):
            factor_keys = sorted(str(key) for key in factors.keys())
            for name in FACTOR_NAMES:
                value = factors.get(name)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    factor_snapshot[name] = {"invalid_type": type(value).__name__}
                else:
                    factor_snapshot[name] = float(value)
        policy_snapshot = None
        if policy is not None:
            policy_snapshot = {
                "policy_version": policy.policy_version,
                "weights": {name: float(policy.weights[name]) for name in FACTOR_NAMES},
                "proceed_threshold": float(policy.proceed_threshold),
                "defer_threshold": float(policy.defer_threshold),
                "max_eligibility_age_seconds": policy.max_eligibility_age_seconds,
            }
        input_snapshot_json = json.dumps(
            {
                "policy": policy_snapshot,
                "inputs": {
                    "asset_id": asset_id,
                    "eligibility_status": eligibility_status,
                    "eligibility_verified_at": verified.isoformat(),
                    "effective_eligibility_max_age_seconds": (
                        policy.max_eligibility_age_seconds if policy is not None
                        else eligibility_max_age_seconds
                    ),
                    "research_completeness": research_completeness,
                    "event_state": event_state,
                    "contradiction_count": contradiction_count,
                    "unresolved_critical_count": unresolved_critical_count,
                    "unsupported_causal_framing": unsupported_causal_framing,
                    "duplicate_angle": duplicate_angle,
                    "materially_new": materially_new,
                    "factor_keys": factor_keys,
                    "factor_input_trust": (
                        "UNVERIFIED_RAW_MAPPING" if isinstance(factors, Mapping) else "MISSING"
                    ),
                    "factors": factor_snapshot,
                },
            },
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        decision_id = _decision_digest(
            state=state, score=score, reasons=tuple(reasons),
            policy_version=policy_version,
            input_snapshot_json=input_snapshot_json,
        )
        return OpportunityDecision(
            state=state, score=score, reasons=tuple(reasons),
            policy_version=policy_version, decision_id=decision_id,
            input_snapshot_json=input_snapshot_json,
        )


def validate_persistable_opportunity_decision_state(state: str) -> None:
    """Keep caller-forgeable PROCEED decisions out of durable authorization records.

    The current production evaluator is intentionally fail-closed and no
    evaluator-issued authenticated proof is persisted. Until that proof and an
    approved scoring policy exist, PROCEED is not a persistable state.
    """
    if state == "PROCEED":
        raise ValueError("PROCEED persistence is disabled until evaluator-issued decision proof is implemented")


class OpportunityDecisionStore:
    """Append-only opportunity decisions linked to exact research package IDs."""

    def __init__(self, connection):
        import sqlite3
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("opportunity decision store requires SQLite connection")
        self.connection = connection
        from layer1.evidence_verification import ClaimRegistryStore
        # Initialize the shared registry table before any decision transaction;
        # its constructor commits schema setup, so never instantiate it in save().
        self.registry_store = ClaimRegistryStore(connection)
        self.connection.execute("""
        CREATE TABLE IF NOT EXISTS opportunity_decisions (
            decision_id TEXT PRIMARY KEY,
            research_package_id TEXT NOT NULL,
            state TEXT NOT NULL,
            score REAL,
            reasons_json TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            input_snapshot_json TEXT NOT NULL DEFAULT '{}'
        )
        """)
        columns = {
            row[1] for row in self.connection.execute(
                "PRAGMA table_info(opportunity_decisions)"
            ).fetchall()
        }
        if "input_snapshot_json" not in columns:
            self.connection.execute(
                "ALTER TABLE opportunity_decisions ADD COLUMN input_snapshot_json TEXT NOT NULL DEFAULT '{}'"
            )
        self.connection.commit()

    def save(self, research_package_id: str, decision: OpportunityDecision) -> str:
        if (
            not isinstance(research_package_id, str) or not research_package_id.strip()
            or not isinstance(decision, OpportunityDecision)
            or not isinstance(decision.decision_id, str)
            or len(decision.decision_id) != 64
            or any(char not in "0123456789abcdef" for char in decision.decision_id)
        ):
            raise ValueError("opportunity decision requires valid research package provenance and decision ID")
        validate_persistable_opportunity_decision_state(decision.state)
        if (
            decision.state not in {"PROCEED", "RESEARCH_MORE", "DEFER", "REJECT"}
            or (
                decision.score is not None
                and (
                    isinstance(decision.score, bool)
                    or not isinstance(decision.score, (int, float))
                    or not math.isfinite(decision.score)
                    or not 0 <= decision.score <= 100
                )
            )
            or not isinstance(decision.policy_version, str)
            or not decision.policy_version.strip()
            or not isinstance(decision.reasons, tuple)
            or any(not isinstance(reason, str) or not reason.strip() for reason in decision.reasons)
        ):
            raise ValueError("opportunity decision payload is invalid")
        try:
            snapshot = json.loads(decision.input_snapshot_json)
            if not isinstance(snapshot, dict) or set(snapshot) != {"policy", "inputs"}:
                raise ValueError
            expected_id = _decision_digest(
                state=decision.state, score=decision.score,
                reasons=decision.reasons, policy_version=decision.policy_version,
                input_snapshot_json=decision.input_snapshot_json,
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("opportunity decision input snapshot is invalid") from None
        if expected_id != decision.decision_id:
            raise ValueError("opportunity decision ID does not match its immutable input snapshot")
        reasons_json = json.dumps(decision.reasons, separators=(",", ":"))
        with self.connection:
            inputs = snapshot.get("inputs")
            if isinstance(inputs, dict) and inputs.get("schema_version") in (3, 4):
                registry = self.registry_store.load_by_verification_id(
                    inputs["registry_verification_id"],
                )
                if registry is None:
                    raise ValueError("registry-bound opportunity decision references a missing claim registry snapshot")
                validate_registry_bound_opportunity_input_snapshot(snapshot, registry)
            existing = self.connection.execute(
                "SELECT research_package_id, state, score, reasons_json, policy_version, input_snapshot_json "
                "FROM opportunity_decisions WHERE decision_id=?",
                (decision.decision_id,),
            ).fetchone()
            if existing is not None:
                if existing[0] != research_package_id:
                    raise ValueError("decision ID is already bound to a different research package")
                if (
                    existing[1] != decision.state
                    or existing[2] != decision.score
                    or existing[3] != reasons_json
                    or existing[4] != decision.policy_version
                    or existing[5] != decision.input_snapshot_json
                ):
                    raise ValueError("opportunity decision ID collision with different immutable payload")
                return decision.decision_id
            self.connection.execute(
                "INSERT INTO opportunity_decisions "
                "(decision_id, research_package_id, state, score, reasons_json, "
                "policy_version, created_at, input_snapshot_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (decision.decision_id, research_package_id, decision.state,
                 decision.score, reasons_json, decision.policy_version,
                 datetime.now(timezone.utc).isoformat(), decision.input_snapshot_json),
            )
        return decision.decision_id

    def load(self, decision_id: str) -> Optional[dict]:
        if (not isinstance(decision_id, str) or len(decision_id) != 64
                or any(char not in "0123456789abcdef" for char in decision_id)):
            raise ValueError("opportunity decision ID must be lowercase SHA-256")
        row = self.connection.execute(
            "SELECT decision_id,research_package_id,state,score,reasons_json,policy_version,input_snapshot_json,created_at "
            "FROM opportunity_decisions WHERE decision_id=?",
            (decision_id,),
        ).fetchone()
        if row is None:
            return None
        validate_persistable_opportunity_decision_state(row[2])
        reasons = json.loads(row[4])
        snapshot = json.loads(row[6])
        verify_opportunity_decision_digest(
            decision_id=row[0], state=row[2], score=row[3], reasons=reasons,
            policy_version=row[5], input_snapshot=snapshot,
        )
        inputs = snapshot.get("inputs")
        if isinstance(inputs, dict) and inputs.get("schema_version") in (3, 4):
            registry = self.registry_store.load_by_verification_id(
                inputs["registry_verification_id"],
            )
            if registry is None:
                raise ValueError("registry-bound opportunity decision references a missing claim registry snapshot")
            validate_registry_bound_opportunity_input_snapshot(snapshot, registry)
        return {
            "decision_id": row[0], "research_package_id": row[1], "state": row[2],
            "score": row[3], "reasons": reasons, "policy_version": row[5],
            "input_snapshot": snapshot, "created_at": row[7],
        }
