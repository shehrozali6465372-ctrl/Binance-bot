"""Test helper simulating a trusted CMS-ingestion receipt for lifecycle tests."""
from layer1.evidence_verification import EvidenceVerificationEngine, _issue_evidence_record


def test_receipted_announcement_registry(announcement):
    engine = EvidenceVerificationEngine()
    records = engine.evidence_from_announcement(announcement)
    for item in records:
        # Preserve the adapter's evidence identity; only the test fixture supplies
        # the missing trusted ingestion receipt/status used by lifecycle tests.
        object.__setattr__(
            item, "source_status",
            "STALE" if item.claim_key == "announcement.freshness" and item.status_value == "STALE"
            else "ACCEPTED",
        )
        object.__setattr__(item, "is_primary", True)
        _issue_evidence_record(
            item, authority_id="test_fixture", independence_group="test:binance-cms",
        )
    records = tuple(records)
    return engine.verify(engine._source_assertion_claims(records), records)


def test_contradicted_announcement_registry(announcement):
    """Issue a real ClaimRegistry with one material event claim contradicted by another fixture source."""
    from dataclasses import replace

    engine = EvidenceVerificationEngine()
    records = list(engine.evidence_from_announcement(announcement))
    for item in records:
        object.__setattr__(item, "source_status", "ACCEPTED")
        object.__setattr__(item, "is_primary", True)
        _issue_evidence_record(item, authority_id="test_fixture", independence_group="test:binance-cms")
    event_type = next(item for item in records if item.claim_key == "announcement.event_type")
    contradiction = replace(
        event_type,
        source_id="independent-contradiction:" + event_type.source_id,
        publisher="Independent fixture source",
        value="delisting" if event_type.value != "delisting" else "listing",
        source_url="https://example.org/independent-event-status",
        content_hash="f" * 64,
        lineage_id="independent-contradiction:" + event_type.lineage_id,
    )
    _issue_evidence_record(
        contradiction, authority_id="test_fixture", independence_group="test:independent-source",
    )
    records.append(contradiction)
    claims = []
    for claim in engine._source_assertion_claims(records):
        if claim.claim_key == "announcement.event_type" and claim.value == event_type.value:
            claims.append(replace(
                claim, evidence_ids=tuple(sorted(set(claim.evidence_ids) | {contradiction.evidence_id})),
            ))
        elif claim.claim_key == "announcement.event_type" and claim.value == contradiction.value:
            # Keep the conflicting record linked to the original claim; a
            # second reverse-direction claim is not needed for this fixture.
            continue
        else:
            claims.append(claim)
    registry = engine.verify(claims, records)
    if not any(
        claim.claim_key == "announcement.event_type" and result.state == "CONTRADICTED"
        for claim, result in zip(registry.claims, registry.results)
    ):
        raise AssertionError("contradiction fixture did not produce verifier-issued CONTRADICTED result")
    return registry


def test_stale_announcement_registry(announcement):
    """Issue a real ClaimRegistry whose linked announcement records are explicitly stale."""
    from dataclasses import replace

    engine = EvidenceVerificationEngine()
    records = []
    for item in engine.evidence_from_announcement(announcement):
        stale = replace(item, source_status="STALE")
        object.__setattr__(stale, "is_primary", True)
        records.append(_issue_evidence_record(
            stale, authority_id="test_fixture", independence_group="test:binance-cms",
        ))
    registry = engine.verify(engine._source_assertion_claims(records), records)
    if not any(
        claim.claim_key == "announcement.event_type" and result.state == "STALE"
        for claim, result in zip(registry.claims, registry.results)
    ):
        raise AssertionError("stale fixture did not produce verifier-issued STALE result")
    return registry
