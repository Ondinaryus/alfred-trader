from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.phase9 import ShadowStore
from alfred_trader.phase10 import EvidenceStore, EvidenceWindow, ShadowEvidenceRunner
from alfred_trader.phase10.contracts import OutcomeRecord, OutcomeStatus
from alfred_trader.phase10.research import summarize_outcomes

UTC = timezone.utc
T0 = datetime(2026, 9, 27, 14, tzinfo=UTC)

def _trace(tmp_path, *, action="WAIT", track="CHALLENGER", trace_id="t1"):
    store = ShadowStore(tmp_path / "p9.sqlite3")
    import json
    payload = {"trace_id": trace_id, "timestamp": T0.isoformat(), "symbol": "BTCUSDT", "track": track,
               "context_fingerprint": "ctx", "raw_model_decision": {"action": action, "entry": 100.0},
               "contextual_decision": "ABSTAIN" if action == "WAIT" else "ALLOW", "contextual_evidence": [],
               "regime": "RANGE_LOW_VOL", "conflicts": [], "unavailable_inputs": [],
               "risk_decision": {"approved": True}, "final_shadow_action": action, "reasons": [],
               "model_versions": {"entry": "v1"}, "data_fingerprints": {"source": "f"},
               "position_id": None, "schema_version": "v1", "fingerprint": "fp-" + trace_id}
    with __import__("sqlite3").connect(store.path) as db:
        db.execute("INSERT INTO decision_traces VALUES (?,?,?,?,?,?)", (trace_id, T0.isoformat(), "BTCUSDT", track, "fp-" + trace_id, json.dumps(payload, sort_keys=True)))
    return store

def test_runner_lifecycle_restart_and_wait_counterfactual(tmp_path):
    p9 = _trace(tmp_path)
    evidence = EvidenceStore(tmp_path / "p10.sqlite3")
    runner = ShadowEvidenceRunner(evidence, p9)
    assert runner.start().state == "RUNNING"
    first = runner.run_once(as_of=T0 + timedelta(hours=1), prices={"BTCUSDT": 105})
    second = runner.run_once(as_of=T0 + timedelta(hours=1), prices={"BTCUSDT": 105})
    assert first["outcomes_created"] == 1 and second["outcomes_created"] == 0
    assert evidence.outcomes()[0].status is OutcomeStatus.COUNTERFACTUAL
    assert runner.stop().state == "STOPPED"

def test_frozen_window_and_immutable_outcome(tmp_path):
    evidence = EvidenceStore(tmp_path / "p10.sqlite3")
    runner = ShadowEvidenceRunner(evidence, ShadowStore(tmp_path / "p9.sqlite3"))
    window = runner.freeze_window(start=T0, end=T0 + timedelta(days=1))
    assert not evidence.save_window(window)
    with pytest.raises(ValueError):
        evidence.save_window(replace(window, metric_definitions={"bad": "changed"}))
    outcome = OutcomeRecord("o1", "x1", "BASELINE", "BTCUSDT", T0, T0, OutcomeStatus.CLOSED,
                            "LONG", 100, 105, 4, .4, 5, -1, 1, 2, "TP", "RANGE", (), "RANGE", "f")
    assert evidence.save_outcome(outcome)
    assert not evidence.save_outcome(outcome)
    with pytest.raises(ValueError): evidence.save_outcome(replace(outcome, net_pnl=99))

def test_metrics_keep_tracks_separate_and_no_significance_claim(tmp_path):
    p9 = _trace(tmp_path, action="LONG", track="BASELINE", trace_id="b1")
    evidence = EvidenceStore(tmp_path / "p10.sqlite3")
    ShadowEvidenceRunner(evidence, p9).run_once(as_of=T0 + timedelta(hours=1), prices={"BTCUSDT": 105})
    metrics = summarize_outcomes(evidence.outcomes())
    assert metrics[0].track == "BASELINE" and metrics[1].track == "CHALLENGER"
    assert "significance" in metrics[0].note

def test_no_authenticated_or_order_path():
    from pathlib import Path
    source = Path("alfred_trader/phase10/runner.py").read_text(encoding="utf-8").lower()
    assert "create_order" not in source and "api_key" not in source and "withdraw" not in source
