"""Research dashboard smoke and data isolation with temporary stores only."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import sqlite3

import pytest
from streamlit.testing.v1 import AppTest

from alfred_trader.phase9.contracts import ShadowTrack
from alfred_trader.phase9.store import ShadowStore
from alfred_trader.phase10.dashboard import display_value, load_research_view, trade_rows
from alfred_trader.phase10.dashboard_charts import chart_series
from alfred_trader.phase10.dashboard_ui import badge_html
from alfred_trader.phase10.position_contracts import OutcomeQuality
from alfred_trader.phase10.position_store import PositionOutcomeStore
from test_phase10_position_outcomes import _make_outcome, T0
from test_phase10_position_sync import _position, _trace


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sources(tmp_path, monkeypatch):
    v2 = PositionOutcomeStore(tmp_path / "v2.sqlite3")
    source = ShadowStore(tmp_path / "phase9.sqlite3")
    monkeypatch.setenv("ALFRED_PHASE10_V2_DB", str(v2.path))
    monkeypatch.setenv("ALFRED_PHASE9_DB", str(source.path))
    monkeypatch.setenv("ALFRED_PAPER_DB", str(tmp_path / "paper.sqlite3"))
    return v2, source


def populate(sources):
    v2, source = sources
    complete = _make_outcome(exit_reason="HARD_STOP", net_pnl=4.8975)
    partial = _make_outcome(position_id="partial-position", position_outcome_id="partial-outcome",
                            quality=OutcomeQuality.PARTIAL, net_pnl=999, final_exit_price=None,
                            r_multiple=None, exit_reason=None, quality_notes=("MISSING_FINAL_EXIT_PRICE",))
    challenger = _make_outcome(position_id="challenger-position", position_outcome_id="challenger-outcome",
                               track=ShadowTrack.CHALLENGER, net_pnl=-5, r_multiple=-2.5, exit_reason="EXIT_FULL")
    for outcome in (complete, partial, challenger):
        v2.save_position_outcome(outcome)
    source.save_position(_position(closed=False, remaining=2))
    source.save_trace(replace(_trace(), trace_id=complete.opening_trace_id, fingerprint=""))
    for track, dd in ((ShadowTrack.BASELINE, .03), (ShadowTrack.CHALLENGER, .05)):
        source.save_equity(track=track, as_of=T0, equity=1000, realized_pnl=0, drawdown=dd)
    return complete, partial, challenger


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_sources_clean_empty_state_no_creation(tmp_path, monkeypatch):
    v2, phase9 = tmp_path / "absent-v2.db", tmp_path / "absent-phase9.db"
    monkeypatch.setenv("ALFRED_PHASE10_V2_DB", str(v2))
    monkeypatch.setenv("ALFRED_PHASE9_DB", str(phase9))
    view = load_research_view(v2, phase9)
    assert view.outcomes == ()
    assert view.performance is None
    assert view.last_update is None
    app = AppTest.from_file(ROOT / "alfred_trader/phase10/research_app.py", default_timeout=30).run()
    assert not app.exception
    assert any(item.value == "No V2 evidence yet" for item in app.info)
    assert not v2.exists() and not phase9.exists()
    assert all(metric.value == "Unavailable" for metric in app.metric)


def test_empty_existing_stores_are_not_missing_or_fake(sources):
    view = load_research_view(sources[0].path, sources[1].path)
    assert view.source_status["V2 evidence"] == "EMPTY"
    assert view.performance["tracks"]["BASELINE"]["headline"]["net_pnl"] is None
    assert view.open_positions == ()
    assert view.health == {}


def test_populated_complete_partial_and_track_isolation(sources):
    complete, partial, challenger = populate(sources)
    view = load_research_view(sources[0].path, sources[1].path)
    baseline = view.performance["tracks"]["BASELINE"]
    assert baseline["headline"]["net_pnl"] == complete.net_pnl
    assert baseline["quality_counts"]["PARTIAL"] == 1
    assert view.performance["tracks"]["CHALLENGER"]["headline"]["net_pnl"] == challenger.net_pnl
    assert len(view.outcomes) == 3 and len(view.open_positions) == 1
    assert view.opening_traces[complete.opening_trace_id]["trace_id"] == complete.opening_trace_id
    assert "Unavailable" in trade_rows((partial,))[0].values()
    assert view.last_update is not None


@pytest.mark.parametrize("value,expected", [(None, "Unavailable"), ("UNKNOWN", "UNKNOWN"),
                                           (0, "0.00"), ("", "")])
def test_none_unknown_not_rendered_as_zero(value, expected):
    assert display_value(value) == expected


def test_readonly_adapter_and_streamlit_database_hash_unchanged(sources, monkeypatch):
    populate(sources)
    paths = [sources[0].path, sources[1].path]
    before = [digest(path) for path in paths]
    original_connect = sqlite3.connect
    accesses = []
    def readonly_connect(database, *args, **kwargs):
        if any(str(database).startswith(path.resolve().as_uri()) or str(database) == str(path) for path in paths):
            assert kwargs.get("uri") is True and "mode=ro" in str(database)
            accesses.append(str(database))
        return original_connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", readonly_connect)
    assert load_research_view(*paths).performance
    app = AppTest.from_file(ROOT / "alfred_trader/phase10/research_app.py", default_timeout=30).run()
    assert not app.exception
    assert len(app.button) == 0
    assert accesses
    assert [digest(path) for path in paths] == before
    assert any(metric.label == "Net PnL" and metric.value == "4.90" for metric in app.metric)
    app.sidebar.selectbox[0].set_value("CHALLENGER").run()
    assert not app.exception
    assert any(metric.label == "Net PnL" and metric.value == "-5.00" for metric in app.metric)
    next(box for box in app.selectbox if box.label == "Trade").set_value("partial-position").run()
    assert not app.exception
    assert [digest(path) for path in paths] == before


def test_workspace_route_reuses_app_architecture(sources):
    populate(sources)
    before = [digest(sources[0].path), digest(sources[1].path)]
    app = AppTest.from_file(ROOT / "app.py", default_timeout=30).run()
    app.sidebar.radio[0].set_value("Research Dashboard v0.11").run()
    assert not app.exception
    assert any(title.value == "ALFRED Research" for title in app.title)
    assert before == [digest(sources[0].path), digest(sources[1].path)]


def test_absent_phase9_does_not_hide_available_v2(sources, tmp_path):
    populate(sources)
    view = load_research_view(sources[0].path, tmp_path / "missing.db")
    assert len(view.outcomes) == 3
    assert view.performance is None
    assert view.source_status["Phase 9 shadow"] == "UNAVAILABLE"
    assert not (tmp_path / "missing.db").exists()


def test_bad_database_human_readable_no_demo_fallback(tmp_path):
    database = tmp_path / "bad.db"
    database.write_bytes(b"Not a database")
    before = digest(database)
    view = load_research_view(database, tmp_path / "missing.db")
    assert view.errors and "V2 evidence unavailable" in view.errors[0]
    assert view.outcomes == ()
    assert view.performance is None
    assert digest(database) == before


def test_chart_series_use_complete_only_and_persisted_ledger(sources):
    complete, _, challenger = populate(sources)
    view = load_research_view(sources[0].path, sources[1].path)
    baseline = chart_series(view, "BASELINE")
    assert baseline["complete_pnl"][0]["value"] == complete.net_pnl
    assert len(baseline["complete_pnl"]) == 1  # Excludes the large PARTIAL PnL.
    assert baseline["complete_r"][0]["value"] == complete.r_multiple
    assert baseline["equity"][0]["value"] == 1000
    assert baseline["drawdown"][0]["value"] == .03
    assert baseline["equity"][0]["time"] == T0
    assert chart_series(view, "CHALLENGER")["complete_pnl"][0]["value"] == challenger.net_pnl
    assert baseline["symbol"][0]["value"] == view.performance["tracks"]["BASELINE"]["symbol_breakdown"][complete.symbol]["net_pnl"]
    assert baseline["regime"][0]["value"] == view.performance["tracks"]["BASELINE"]["entry_regime_breakdown"][complete.regime_at_entry]["net_pnl"]


def test_missing_r_not_zero_filled_or_bridged_in_cumulative_chart(sources):
    from datetime import timedelta
    for index, r in enumerate((1.0, None, 2.0)):
        sources[0].save_position_outcome(_make_outcome(position_id=f"r-{index}", position_outcome_id=f"r-outcome-{index}",
            close_time=T0 + timedelta(hours=5 + index), r_multiple=r, net_pnl=2.0))
    series = chart_series(load_research_view(sources[0].path, sources[1].path), "BASELINE")
    assert [row["value"] for row in series["complete_r"]] == [1.0, None, None]
    assert [row["value"] for row in series["complete_pnl"]] == [2.0, 4.0, 6.0]
    assert series["equity"] == []  # Never invent starting capital from trades.
    assert series["drawdown"] == []


def test_empty_chart_series_never_invent_time_zero_or_flat_curve(sources):
    series = chart_series(load_research_view(sources[0].path, sources[1].path), "BASELINE")
    assert all(values == [] for values in series.values())


def test_persisted_badge_labels_escaped_not_html_instructions():
    assert "&lt;script&gt;" in badge_html("<script>alert(1)</script>")
    assert "<script>" not in badge_html("<script>alert(1)</script>")
    assert "UNAVAILABLE" in badge_html(None)
    assert "UNKNOWN" in badge_html("UNKNOWN")


def test_polished_cards_charts_and_evidence_smoke(sources):
    populate(sources)
    before = [digest(sources[0].path), digest(sources[1].path)]
    app = AppTest.from_file(ROOT / "alfred_trader/phase10/research_app.py", default_timeout=30).run()
    assert not app.exception
    labels = {metric.label for metric in app.metric}
    assert {"COMPLETE trades", "Net PnL", "Expectancy R", "Profit factor", "Max drawdown", "Open Positions"}.issubset(labels)
    markup = "\n".join(element.value for element in app.markdown)
    assert "NO REAL CAPITAL" in markup
    assert "Cumulative COMPLETE trade PnL" in markup
    assert "Exit evaluations" in markup
    assert "Paper equity" in markup
    assert len(app.button) == 0
    assert before == [digest(sources[0].path), digest(sources[1].path)]
