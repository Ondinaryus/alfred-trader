"""Synthetic in-memory path contracts only; no stores, datasets or transport."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from alfred_trader.ml.observed_entry_labels import (
    DecisionClock, HORIZON, LABEL_VERSION, ObservedAnchor, ObservedEntryRequest,
    OutcomeReason, PathCoverage, PathEvidence, PathKind, evaluate_observed_entry,
)


D = datetime(2026, 2, 1, 0, 7, tzinfo=timezone.utc)
CLOCK = DecisionClock("HEALTHY", 0, "synthetic-clock-proof")


def request(*, delay=0, direction="LONG"):
    at = D + timedelta(seconds=delay)
    anchor = ObservedAnchor("anchor", "synthetic", "BTCUSDT", at, at, at, at,
                            at, Decimal("100"), "synthetic-anchor-bytes", CLOCK)
    return ObservedEntryRequest(D, CLOCK, direction, "synthetic", "BTCUSDT",
                                anchor, anchor.fingerprint, at + HORIZON + timedelta(hours=1))


def point(req, seconds, price, *, identity="point", **kwargs):
    at = req.anchor.anchor_time + timedelta(seconds=seconds)
    return PathEvidence(identity, req.source, req.symbol, at, at, Decimal(str(price)),
                        Decimal(str(price)), at, at, at, "synthetic-" + identity,
                        PathKind.TRADE, CLOCK, **kwargs)


def coverage(req, path):
    selected = sorted((p for p in path if req.anchor.anchor_time < p.end
                       and p.start <= req.anchor.anchor_time + HORIZON),
                      key=lambda p: (p.start, p.end, p.evidence_id))
    end = req.anchor.anchor_time + HORIZON
    return PathCoverage(req.source, req.symbol, req.anchor.anchor_time, end,
                        tuple(p.fingerprint for p in selected),
                        max([end] + [p.available_at for p in selected]),
                        "synthetic-complete-path-manifest", "synthetic-complete-stream-v1", True)


def evaluate(req, path):
    return evaluate_observed_entry(req, tuple(path), coverage(req, path))


@pytest.mark.parametrize("delay", [0, 30])
def test_anchor_equal_or_after_decision(delay):
    req = request(delay=delay)
    result = evaluate(req, [point(req, 1, 102)])
    assert result.outcome_reason is OutcomeReason.TP and result.binary_target == 1
    assert result.label_end == req.anchor.anchor_time + HORIZON
    assert result.label_available_at == result.label_end


@pytest.mark.parametrize("direction,tp,sl", [("LONG", 101.5, 99), ("SHORT", 98.5, 101)])
@pytest.mark.parametrize("tp_first", [True, False])
def test_chronological_order_and_long_short_symmetry(direction, tp, sl, tp_first):
    req = request(direction=direction)
    path = [point(req, 1, tp if tp_first else sl, identity="first"),
            point(req, 2, sl if tp_first else tp, identity="second")]
    result = evaluate(req, list(reversed(path)))
    assert result.outcome_reason is (OutcomeReason.TP if tp_first else OutcomeReason.SL)
    assert result.binary_target == int(tp_first)


def test_pre_anchor_and_exact_anchor_events_ignored():
    req = request(delay=30)
    path = [point(req, -1, 103, identity="before-tp"), point(req, 0, 98, identity="at-sl"),
            point(req, 1, 100, identity="future")]
    result = evaluate(req, path)
    assert result.outcome_reason is OutcomeReason.TIMEOUT
    assert result.path_fingerprints == (path[-1].fingerprint,)


def test_exact_horizon_included_and_after_horizon_excluded():
    req = request()
    path = [point(req, 10800, 101.5, identity="end"), point(req, 10801, 98, identity="after")]
    assert evaluate(req, path).outcome_reason is OutcomeReason.TP
    path = [point(req, 1, 100), point(req, 10801, 102, identity="after")]
    assert evaluate(req, path).outcome_reason is OutcomeReason.TIMEOUT


@pytest.mark.parametrize("ordered,expected", [(True, OutcomeReason.TP), (False, OutcomeReason.SL)])
def test_equal_time_points_need_order_proof(ordered, expected):
    req = request()
    path = [point(req, 1, 102, identity="tp",
                  **({"order_index": 1, "order_proof_fingerprint": "sequence-proof"} if ordered else {})),
            point(req, 1, 98, identity="sl",
                  **({"order_index": 2, "order_proof_fingerprint": "sequence-proof"} if ordered else {}))]
    assert evaluate(req, path).outcome_reason is expected


def test_ambiguous_interval_adverse_first():
    req = request()
    interval = replace(point(req, 60, 100), start=req.anchor.anchor_time + timedelta(seconds=1),
                       low=Decimal("98"), high=Decimal("102"), kind=PathKind.IMMUTABLE_INTERVAL)
    assert evaluate(req, [interval]).outcome_reason is OutcomeReason.SL


@pytest.mark.parametrize("change", [{"complete": False}, {"gaps": ("missing-event",)},
                                  {"conflicts": ("revision",)}, {"provenance": "RETROSPECTIVE_UNATTESTED"}])
def test_gap_conflict_or_missing_coverage_fails_closed(change):
    req = request()
    path = (point(req, 1, 102),)
    result = evaluate_observed_entry(req, path, replace(coverage(req, path), **change))
    assert result.outcome_reason is OutcomeReason.UNAVAILABLE and result.binary_target is None


def test_missing_path_and_coverage():
    req = request()
    assert evaluate_observed_entry(req, (), None).outcome_reason is OutcomeReason.UNAVAILABLE
    assert evaluate(req, []).outcome_reason is OutcomeReason.UNAVAILABLE


def test_delayed_availability_and_split_cutoff():
    req = request()
    path = (replace(point(req, 1, 102), available_at=req.anchor.anchor_time + HORIZON + timedelta(minutes=1)),)
    result = evaluate(req, path)
    assert result.label_available_at == path[0].available_at
    assert evaluate(replace(req, split_cutoff=result.label_available_at), path).outcome_reason is OutcomeReason.TP
    failed = evaluate(replace(req, split_cutoff=result.label_available_at - timedelta(microseconds=1)), path)
    assert failed.outcome_reason is OutcomeReason.UNAVAILABLE
    assert "SPLIT_CUTOFF_FAILURE" in failed.rejection_reasons


@pytest.mark.parametrize("change", [{"anchor": None}, {"expected_anchor_fingerprint": "mismatch"}])
def test_unavailable_or_mismatched_anchor(change):
    req = replace(request(), **change)
    assert evaluate_observed_entry(req, (), None).outcome_reason is OutcomeReason.UNAVAILABLE


def test_retrospective_anchor_and_predecision_event_rejected():
    req = request()
    for change in ({"provenance": "RETROSPECTIVE_UNATTESTED"}, {"event_at": D - timedelta(seconds=1)},
                   {"source": "wrong-source"}):
        anchor = replace(req.anchor, **change)
        changed = replace(req, anchor=anchor, expected_anchor_fingerprint=anchor.fingerprint)
        assert evaluate(changed, [point(changed, 1, 102)]).outcome_reason is OutcomeReason.UNAVAILABLE


def test_clock_uncertainty_requires_conservative_anchor():
    req = request()
    uncertain = replace(req, decision_clock=DecisionClock("HEALTHY", 1, "uncertain"))
    assert evaluate(uncertain, [point(req, 1, 102)]).outcome_reason is OutcomeReason.UNAVAILABLE
    delayed = replace(request(delay=2), decision_clock=uncertain.decision_clock)
    assert evaluate(delayed, [point(delayed, 1, 102)]).outcome_reason is OutcomeReason.TP
    unknown = replace(req, decision_clock=DecisionClock("UNKNOWN", None, "unknown-clock-proof"))
    assert evaluate(unknown, [point(req, 1, 102)]).outcome_reason is OutcomeReason.UNAVAILABLE


def test_final_candle_cannot_supply_partial_first_interval():
    req = request()
    candle = replace(point(req, 8 * 60, 100), start=D - timedelta(minutes=7),
                     low=Decimal("98"), high=Decimal("102"), kind=PathKind.EXCHANGE_CANDLE)
    result = evaluate(req, [candle])
    assert result.outcome_reason is OutcomeReason.UNAVAILABLE
    assert "UNSLICEABLE_BOUNDARY_INTERVAL" in result.rejection_reasons


def test_crossing_horizon_interval_cannot_be_sliced():
    req = request()
    interval = replace(point(req, 10801, 100), start=D + timedelta(seconds=10799),
                       kind=PathKind.IMMUTABLE_INTERVAL)
    assert evaluate(req, [interval]).outcome_reason is OutcomeReason.UNAVAILABLE


def test_exact_membership_and_label_only_lineage_required():
    req = request()
    path = (point(req, 1, 102),)
    cov = replace(coverage(req, path), evidence_fingerprints=("wrong",))
    assert evaluate_observed_entry(req, path, cov).outcome_reason is OutcomeReason.UNAVAILABLE
    assert evaluate(req, [replace(path[0], data_use="FEATURE")]).outcome_reason is OutcomeReason.UNAVAILABLE


def test_fingerprint_deterministic_and_version_isolated():
    req = request()
    path = [point(req, 1, 100), point(req, 2, 102, identity="last")]
    first = evaluate(req, path)
    assert first.fingerprint == evaluate(req, list(reversed(path))).fingerprint
    assert first.version == LABEL_VERSION
    assert first.fingerprint != evaluate(req, [path[0], replace(path[1], high=Decimal("103"), low=Decimal("103"))]).fingerprint
    from alfred_trader.ml.labels import ENTRY_LABEL_VERSION
    assert ENTRY_LABEL_VERSION == "entry-triple-barrier-v1" and ENTRY_LABEL_VERSION != LABEL_VERSION


def test_frozen_contracts_and_invalid_times():
    from dataclasses import FrozenInstanceError
    req = request()
    with pytest.raises(FrozenInstanceError):
        req.direction = "SHORT"
    with pytest.raises(ValueError):
        replace(req, decision_time=datetime(2026, 2, 1))
    with pytest.raises(ValueError):
        replace(req.anchor, price=Decimal("NaN"))


def test_module_has_no_io_or_training_imports():
    import ast
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "alfred_trader/ml/observed_entry_labels.py"
    tree = ast.parse(source.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"connect", "urlopen", "fit", "register", "promote", "write_text"}


def test_decimal_context_cannot_change_barrier_result():
    from decimal import localcontext
    req = request()
    path = [point(req, 1, "101.499")]
    expected = evaluate(req, path)
    with localcontext() as context:
        context.prec = 2
        assert evaluate(req, path).fingerprint == expected.fingerprint


@pytest.mark.parametrize("seconds,clock", [(1, DecisionClock("HEALTHY", 2, "overlap-proof")),
                                        (10800, DecisionClock("HEALTHY", 1, "end-overlap-proof")),
                                        (60, DecisionClock("UNKNOWN", None, "missing-clock-proof"))])
def test_path_clock_uncertainty_fails_closed(seconds, clock):
    req = request()
    evidence = replace(point(req, seconds, 102), clock=clock)
    assert evaluate(req, [evidence]).outcome_reason is OutcomeReason.UNAVAILABLE
