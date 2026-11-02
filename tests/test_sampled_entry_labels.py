"""Synthetic immutable v3 observations; no providers, stores or datasets."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest

from alfred_trader.ml.sampled_entry_labels import (
    PILOT_POLICY, OutcomeReason, SampledEntryRequest, SampledQuoteObservation,
    SampledLifecycleIssue, SampledLifecycleProof, evaluate_sampled_entry,
)


D = datetime(2027, 2, 1, tzinfo=timezone.utc)


def quote(seq, received, *, price="100", lag=0.1, uncertainty=0):
    p = Decimal(str(price))
    return SampledQuoteObservation(str(seq), seq, "synthetic-session", seq,
        p - Decimal("0.1"), p + Decimal("0.1"), Decimal("1"), Decimal("1"),
        received, received, received, received + timedelta(seconds=lag),
        received + timedelta(seconds=lag), "HEALTHY", uncertainty,
        "raw-" + str(seq), "raw-before-parse-proof", "durability-proof", "clock-proof")


def example(*, direction="LONG", anchor_delay=1, lag=0.1, uncertainty=0):
    anchor = quote(0, D + timedelta(seconds=anchor_delay), lag=lag, uncertainty=uncertainty)
    a = anchor.available_at + timedelta(microseconds=uncertainty)
    obs = [anchor] + [quote(j, a + timedelta(seconds=30*j-0.5)) for j in range(1, 361)]
    req = SampledEntryRequest("decision", D, direction, "feature-proof-at-D", a + timedelta(minutes=181))
    return req, obs


def proof(req, obs, **changes):
    ordered = sorted(obs, key=lambda q: q.local_sequence)
    anchor = ordered[0]
    a = anchor.available_at + timedelta(microseconds=anchor.uncertainty_microseconds or 0)
    end = a + timedelta(minutes=180)
    value = SampledLifecycleProof(D, end, end + timedelta(seconds=1),
        tuple(q.fingerprint for q in ordered), "order-proof", "schedule-proof", "durable-proof",
        "clock-proof", "full-feature-and-label-exposure-proof", True, True, "HEALTHY", 0)
    return replace(value, **changes)


def evaluate(req, obs, **changes):
    return evaluate_sampled_entry(req, tuple(obs), proof(req, obs, **changes))


@pytest.mark.parametrize("direction,price,reason", [("LONG", "101.5", OutcomeReason.TP),
    ("LONG", "99", OutcomeReason.SL), ("SHORT", "98.5", OutcomeReason.TP),
    ("SHORT", "101", OutcomeReason.SL), ("LONG", "100", OutcomeReason.TIMEOUT)])
def test_outcomes_and_symmetry(direction, price, reason):
    req, obs = example(direction=direction)
    obs[1] = replace(obs[1], bid=Decimal(price), ask=Decimal(price))
    result = evaluate(req, obs)
    assert result.outcome_reason is reason
    assert result.binary_target == int(reason is OutcomeReason.TP)
    assert len(result.selected_observations) == 360
    assert result.label_end == result.anchor_time + timedelta(minutes=180)
    assert result.request.policy.fingerprint == PILOT_POLICY.fingerprint


def test_anchor_immediately_after_decision_and_equal_receipt_rejected():
    req, obs = example(anchor_delay=0.000001)
    assert evaluate(req, obs).outcome_reason is OutcomeReason.TIMEOUT
    req, obs = example(anchor_delay=0)
    assert evaluate(req, obs).outcome_reason is OutcomeReason.UNAVAILABLE


def test_anchor_deadline_inclusive_then_timeout():
    req, obs = example(anchor_delay=29, lag=1)
    assert evaluate(req, obs).outcome_reason is OutcomeReason.TIMEOUT
    req, obs = example(anchor_delay=29.000001, lag=1)
    result = evaluate(req, obs)
    assert result.outcome_reason is OutcomeReason.UNAVAILABLE
    assert "ANCHOR_TIMEOUT_OR_UNAVAILABLE" in result.rejection_reasons


@pytest.mark.parametrize("lag,uncertainty,success", [(1, 0, True), (1.000001, 0, False),
    (0.9, 50_000, True), (0.900001, 50_000, False), (0.1, 50_001, False)])
def test_freshness_and_uncertainty_boundaries(lag, uncertainty, success):
    req, obs = example(lag=lag, uncertainty=uncertainty)
    result = evaluate(req, obs)
    assert (result.outcome_reason is OutcomeReason.TIMEOUT) is success


@pytest.mark.parametrize("index", [1, 180, 360])
def test_every_slot_required_even_after_early_hit(index):
    req, obs = example()
    obs[1] = replace(obs[1], bid=Decimal("102"), ask=Decimal("102"))
    del obs[index]
    assert evaluate(req, obs).outcome_reason is OutcomeReason.UNAVAILABLE


@pytest.mark.parametrize("offset,success", [(-5, False), (-4.999999, True), (0, True), (0.000001, False)])
def test_exact_window_open_closed_boundaries(offset, success):
    req, obs = example()
    a = obs[0].available_at
    obs[1] = quote(1, a + timedelta(seconds=30+offset), lag=0)
    assert (evaluate(req, obs).outcome_reason is OutcomeReason.TIMEOUT) is success


def test_no_carry_forward_and_duplicate_cannot_refresh():
    req, obs = example()
    # An identical provider quote redelivered in slot 2 cannot fill that slot.
    obs[2] = replace(obs[2], update_id=obs[1].update_id,
                     raw_payload_fingerprint=obs[1].raw_payload_fingerprint)
    result = evaluate(req, obs)
    assert result.outcome_reason is OutcomeReason.UNAVAILABLE
    assert "MISSING_OR_INELIGIBLE_SLOT" in result.rejection_reasons


def test_conflicting_identity_preserved_as_rejection():
    req, obs = example()
    obs[2] = replace(obs[2], update_id=obs[1].update_id, bid=Decimal("103"), ask=Decimal("103"))
    result = evaluate(req, obs)
    assert "CONFLICTING_PROVIDER_IDENTITY" in result.rejection_reasons
    assert result.binary_target is None


@pytest.mark.parametrize("change", [{"bid": Decimal("101"), "ask": Decimal("99")},
    {"bid_quantity": Decimal("0")}, {"ask": Decimal("NaN")}, {"symbol": "ETHUSDT"},
    {"clock_health": "UNKNOWN"}, {"uncertainty_microseconds": None},
    {"raw_capture_proof": ""}, {"durability_proof": ""}, {"raw_durable_at": D+timedelta(hours=1)},
    {"provider_semantics": "other-version"}, {"data_use": "FEATURE"}])
def test_invalid_quote_clock_or_provenance_fails_closed(change):
    req, obs = example()
    obs[5] = replace(obs[5], **change)
    assert evaluate(req, obs).outcome_reason is OutcomeReason.UNAVAILABLE


@pytest.mark.parametrize("reason", ["DISCONNECT", "QUEUE_DROP", "PARSER_FAILURE", "STORAGE_FAILURE"])
def test_lifecycle_failures(reason):
    req, obs = example()
    issue = SampledLifecycleIssue(D+timedelta(minutes=1), D+timedelta(minutes=2), reason, "issue-proof")
    result = evaluate(req, obs, issues=(issue,))
    assert "LIFECYCLE_OUTAGE_GAP_OR_FAILURE" in result.rejection_reasons


@pytest.mark.parametrize("change", [{"complete": False}, {"schedule_proof": ""}, {"ordering_proof": ""},
    {"exposure_cleared": False}, {"clock_health": "UNHEALTHY"}, {"documentation_commit": "mismatch"}])
def test_missing_lifecycle_clearance_or_semantics(change):
    req, obs = example()
    assert evaluate(req, obs, **change).outcome_reason is OutcomeReason.UNAVAILABLE


def test_forbidden_dependency_and_missing_proof():
    req, obs = example()
    forbidden = SampledLifecycleIssue(D-timedelta(days=1), D, "EXPOSED_FEATURE_HISTORY", "exposure-id")
    assert evaluate(req, obs, forbidden_intervals=(forbidden,)).outcome_reason is OutcomeReason.UNAVAILABLE
    assert evaluate_sampled_entry(req, tuple(obs), None).outcome_reason is OutcomeReason.UNAVAILABLE


def test_split_cutoff_includes_proof_availability():
    req, obs = example()
    available = proof(req, obs).available_at
    assert evaluate(replace(req, split_cutoff=available), obs).outcome_reason is OutcomeReason.TIMEOUT
    assert evaluate(replace(req, split_cutoff=available-timedelta(microseconds=1)), obs).outcome_reason is OutcomeReason.UNAVAILABLE


def test_deterministic_serialized_order_and_fingerprint():
    req, obs = example()
    expected = evaluate(req, obs)
    assert evaluate(req, list(reversed(obs))).fingerprint == expected.fingerprint
    with localcontext() as context:
        context.prec = 2
        assert evaluate(req, obs).fingerprint == expected.fingerprint
    obs[2] = replace(obs[2], local_sequence=obs[1].local_sequence)
    assert evaluate(req, obs).outcome_reason is OutcomeReason.UNAVAILABLE


def test_between_slot_excursion_not_inferred_and_first_quote_wins():
    req, obs = example()
    a = obs[0].available_at
    extra = quote(999, a+timedelta(seconds=10), price="110")
    # Renumber to express true serialized order, independently of array order.
    combined = [obs[0], extra, *obs[1:]]
    combined = [replace(q, observation_id="arrival-"+str(i), local_sequence=i) for i, q in enumerate(combined)]
    result = evaluate(req, combined)
    assert result.outcome_reason is OutcomeReason.TIMEOUT
    assert extra.identity not in {q.identity for q in result.selected_observations}
    # A later price in slot 1 must not retrospectively replace its first sample.
    later = quote(1000, a+timedelta(seconds=29.8), price="110")
    combined = [obs[0], obs[1], later, *obs[2:]]
    combined = [replace(q, observation_id="arrival-"+str(i), local_sequence=i) for i, q in enumerate(combined)]
    assert evaluate(req, combined).outcome_reason is OutcomeReason.TIMEOUT


def test_policy_changes_rejected_and_id_is_not_continuity_proof():
    req, obs = example()
    changed = replace(req, policy=replace(PILOT_POLICY, cadence_seconds=15))
    assert evaluate(changed, obs).outcome_reason is OutcomeReason.UNAVAILABLE
    obs = [replace(q, update_id=q.update_id*100+99) for q in obs]
    assert evaluate(req, obs).outcome_reason is OutcomeReason.TIMEOUT


def test_no_io_or_network_imports():
    import ast
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "alfred_trader/ml/sampled_entry_labels.py"
    tree = ast.parse(source.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"connect", "urlopen", "fit", "register", "promote", "write_text"}
