"""Compact institutional Streamlit renderer; no database write controls."""

from __future__ import annotations

import os
from html import escape
import altair as alt
import pandas as pd
import streamlit as st

from .dashboard import display_value, load_research_view, trade_rows
from .dashboard_charts import chart_series


def badge_html(value: object) -> str:
    """Persisted labels are escaped data, never executable markup."""
    label = "UNAVAILABLE" if value is None else str(value)
    variants = {"BASELINE": "neutral", "CHALLENGER": "accent", "LONG": "neutral",
                "SHORT": "accent", "COMPLETE": "complete", "PARTIAL": "partial", "INVALID": "invalid"}
    return f'<span class="terminal-badge {variants.get(label, "neutral")}">{escape(label)}</span>'


def _table_style(value: object) -> str:
    colors = {"BASELINE": ("#24252c", "#d4d4dc"), "CHALLENGER": ("#292336", "#c8b6e4"),
              "LONG": ("#242c2a", "#b6ccc3"), "SHORT": ("#2d2631", "#cfc1d8"),
              "COMPLETE": ("#23302c", "#b1d0c0"), "PARTIAL": ("#302c22", "#d8cba4"),
              "INVALID": ("#33262b", "#d7afb9")}
    background, foreground = colors.get(str(value), ("#23232b", "#c6c6d0"))
    return f"background-color:{background};color:{foreground};font-weight:600;"


def _charts(view, selected_track: str) -> None:
    series = chart_series(view, selected_track)
    titles = {"equity": "Paper equity · persisted ledger", "drawdown": "Drawdown · persisted ledger",
              "complete_pnl": "Cumulative COMPLETE trade PnL", "complete_r": "Cumulative COMPLETE trade R",
              "symbol": "Net PnL by symbol · COMPLETE", "regime": "Net PnL by entry regime · COMPLETE"}
    for pair in (("equity", "drawdown"), ("complete_pnl", "complete_r"), ("symbol", "regime")):
        for column, name in zip(st.columns(2), pair):
            with column:
                st.markdown(f"#### {titles[name]}")
                rows = series[name]
                if not rows or all(row["value"] is None for row in rows):
                    st.caption("UNAVAILABLE · no proven series")
                    continue
                frame = pd.DataFrame(rows)
                chart = alt.Chart(frame)
                if name in ("symbol", "regime"):
                    chart = chart.mark_bar(color="#9580b5", cornerRadiusEnd=3).encode(
                        x=alt.X("value:Q", title="Net PnL (quote currency)"),
                        y=alt.Y("category:N", title=None, sort=None), tooltip=["category:N", "value:Q"])
                else:
                    chart = chart.mark_line(color="#a18cbd", point=True, strokeWidth=2).encode(
                        x=alt.X("time:T", title=None),
                        y=alt.Y("value:Q", title="Drawdown" if name == "drawdown" else "R" if name == "complete_r" else "Quote currency",
                                scale=alt.Scale(zero=False), axis=alt.Axis(format=".1%") if name == "drawdown" else alt.Axis()),
                        tooltip=[alt.Tooltip("time:T", title="Persisted time"), alt.Tooltip("value:Q", title="Value")])
                chart = chart.properties(height=205).configure(background="#15151d").configure_view(
                    stroke=None).configure_axis(labelColor="#a6a4b3", titleColor="#b9b6c8", gridColor="#272730", domainColor="#32323c")
                st.altair_chart(chart, width="stretch")
    st.caption("Equity/drawdown include all track activity. Closed-trade series include COMPLETE only; no starting balance or missing R is invented.")


def render_research_dashboard() -> None:
    st.markdown("""<style>
    .stApp { background:#101014; color:#e2e0e9; }
    .stApp h1, .stApp h2, .stApp h3,
    [data-testid="stMetricLabel"], [data-testid="stMetricValue"] { color:#e1e7ef; }
    [data-testid="stSidebar"] { background:#17171e; border-right:1px solid #292831; }
    .block-container { padding-top:2rem; padding-bottom:2rem; max-width:1640px; }
    .stApp h1 { font-size:2.15rem; letter-spacing:-.05em; font-weight:650; }
    .stApp h2 { font-size:1.3rem; letter-spacing:-.02em; }
    .stApp h3 { font-size:1.06rem; }
    .stApp h4 { font-size:.9rem; font-weight:500; color:#bab6c8; }
    [data-testid="stMetric"], .mode-card { background:#191920; border:1px solid #32303c;
      border-radius:9px; padding:16px; min-height:108px; }
    [data-testid="stMetricValue"] { font-size:1.7rem; font-variant-numeric:tabular-nums; }
    [data-testid="stMetricLabel"] { font-size:.78rem; letter-spacing:.03em; }
    .mode-card small { color:#aaa6b9; letter-spacing:.06em; }
    .mode-card strong { display:block; margin-top:10px; font-size:1.6rem; color:#c2afd9; }
    .research-badge { color:#c4b2dc; border:1px solid #4c405d; border-radius:5px;
      padding:5px 10px; font-size:11px; letter-spacing:1.4px; }
    .terminal-badge { display:inline-block; margin:4px 5px 4px 0; padding:4px 8px;
      border:1px solid #393742; border-radius:5px; font-size:11px; letter-spacing:.04em; }
    .neutral { background:#24252c; color:#d4d4dc; } .accent { background:#292336; color:#c8b6e4; }
    .complete { background:#23302c; color:#b1d0c0; } .partial { background:#302c22; color:#d8cba4; }
    .invalid { background:#33262b; color:#d7afb9; }
    .evidence-flow { display:flex; flex-wrap:wrap; gap:8px; margin:16px 0; }
    .evidence-step { flex:1; min-width:110px; background:#1c1b24; border:1px solid #3a3445;
      border-radius:6px; padding:12px; color:#bcb2ce; font-size:12px; }
    @media(max-width:900px) { .block-container { padding:1rem; }
      [data-testid="stHorizontalBlock"] { flex-wrap:wrap; }
      [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] { min-width:220px; flex:1 1 220px; }
      [data-testid="stMetricValue"] { font-size:1.35rem; } }
    </style>""", unsafe_allow_html=True)
    st.markdown('<span class="research-badge">SHADOW RESEARCH · NO REAL CAPITAL · READ ONLY · v0.11</span>', unsafe_allow_html=True)
    st.title("ALFRED Research")
    st.caption("Paper evidence, not live performance. Descriptive comparisons only — no winner or promotion eligibility.")
    with st.sidebar:
        st.subheader("Evidence sources")
        database = st.text_input("V2 outcome database", value=os.environ.get("ALFRED_PHASE10_V2_DB", ""))
        phase9 = st.text_input("Phase 9 shadow database", value=os.environ.get("ALFRED_PHASE9_DB", ""))
        st.caption("Explicit paths. Read-only access; absent files are never created.")
        selected_track = st.selectbox("Overview track", ["BASELINE", "CHALLENGER"])
        st.caption("Manual refresh only. Persisted timestamps are not a freshness guarantee.")
    view = load_research_view(database, phase9)
    for error in view.errors:
        st.warning(error)
    if not view.outcomes:
        st.info("No V2 evidence yet")
    overview, comparison, closed, detail, quality = st.tabs([
        "Overview", "Baseline vs Challenger", "Closed trades", "Trade detail / Evidence", "Data quality"
    ])
    tracks = view.performance["tracks"] if view.performance else {}
    track = tracks.get(selected_track)
    with overview:
        st.subheader(f"Overview · {selected_track}")
        st.caption("Headline profitability includes COMPLETE outcomes only. Ledger drawdown includes all track activity.")
        headline = track["headline"] if track else {}
        positions = [row for row in view.open_positions if row.track.value == selected_track]
        status_cards = st.columns(3)
        status_cards[0].markdown('<div class="mode-card"><small>OPERATING MODE</small><strong>SHADOW</strong><small>NO REAL CAPITAL</small></div>', unsafe_allow_html=True)
        status_cards[1].metric("COMPLETE trades", str(headline["closed_complete_trades"]) if "closed_complete_trades" in headline else "Unavailable",
                               help="Only fully evidenced COMPLETE outcomes enter headline profitability.")
        status_cards[2].metric("Open Positions", str(len(positions)) if view.source_status["Phase 9 shadow"] == "AVAILABLE" else "Unavailable",
                               help="Persisted Phase 9 positions; not exchange balances or current-market verification.")
        columns = st.columns(4)
        for column, label, value in zip(columns, ["Net PnL", "Expectancy R", "Profit factor", "Max drawdown"],
            [headline.get("net_pnl"), headline.get("expectancy_r"), headline.get("profit_factor"),
             track["drawdown"]["max_drawdown"] if track else None]):
            column.metric(label, display_value(value, percent=label == "Max drawdown"),
                          help="Persisted COMPLETE V2 evidence; drawdown uses only the Phase 9 equity ledger. Unavailable never means zero.")
        st.caption(f"Last persisted evidence/update: {display_value(view.last_update)}")
        st.dataframe([{"Source": name, "Status": value} for name, value in view.source_status.items()], hide_index=True, width="stretch")
        with st.expander("Performance charts", expanded=True):
            _charts(view, selected_track)
        st.subheader("Open positions")
        if view.source_status["Phase 9 shadow"] != "AVAILABLE":
            st.info("Open positions unavailable — no Phase 9 source")
        else:
            st.caption(f"Open positions on {selected_track}: {len(positions)}")
            st.dataframe([{"Track": row.track.value, "Symbol": row.state.symbol, "Direction": row.state.direction.value,
                           "Entry": display_value(row.state.entry_price), "Remaining quantity": display_value(row.state.remaining_position_size),
                           "Last evaluation": display_value(row.state.last_evaluation_time)} for row in positions], hide_index=True, width="stretch")
        st.subheader("Persisted system health")
        if view.health:
            st.json(view.health)
        else:
            st.info("System health unavailable — no persisted health record")
        counts = track["quality_counts"] if track else {}
        for column, label in zip(st.columns(3), ["COMPLETE", "PARTIAL", "INVALID"]):
            column.metric(label, str(counts[label]) if label in counts else "Unavailable")
    with comparison:
        st.subheader("Baseline vs Challenger")
        if not tracks:
            st.info("Comparison unavailable until both read-only sources are available")
        else:
            fields = ["closed_complete_trades", "wins", "losses", "breakeven", "win_rate", "net_pnl", "average_r", "expectancy_r", "profit_factor"]
            comparison_rows = [{"Track": name, **{key: display_value(data["headline"][key], percent=key == "win_rate") for key in fields},
                           "max_drawdown": display_value(data["drawdown"]["max_drawdown"], percent=True)}
                          for name, data in tracks.items()]
            labels = {"closed_complete_trades": "Complete trades", "win_rate": "Win rate", "net_pnl": "Net PnL",
                      "average_r": "Average R", "expectancy_r": "Expectancy R", "profit_factor": "Profit factor",
                      "max_drawdown": "Max drawdown", "wins": "Wins", "losses": "Losses", "breakeven": "Breakeven"}
            frame = pd.DataFrame(comparison_rows).rename(columns=labels)
            st.dataframe(frame.style.map(_table_style, subset=["Track"]), hide_index=True, width="stretch")
            st.caption("Unequal sample sizes are not a ranking. No winner or promotion decision is made.")
    with closed:
        st.subheader("Closed trades · all quality levels")
        st.caption("PARTIAL and INVALID rows are visible here, but excluded from headline profitability.")
        rows = trade_rows(view.outcomes)
        if rows:
            frame = pd.DataFrame(rows)
            st.dataframe(frame.style.map(_table_style, subset=["Track", "Direction", "Quality", "Exit reason"]),
                         hide_index=True, width="stretch", height=390)
        else:
            st.caption("UNAVAILABLE · no closed V2 trades")
    with detail:
        if not view.outcomes:
            st.info("Select a trade when V2 evidence becomes available")
        else:
            identities = [row.position_id for row in view.outcomes]
            labels = {row.position_id: f"{row.track.value} · {row.symbol} · {row.direction} · {row.position_id}" for row in view.outcomes}
            identity = st.selectbox("Trade", identities, format_func=lambda item: labels[item])
            outcome = next(row for row in view.outcomes if row.position_id == identity)
            st.markdown("".join(badge_html(value) for value in (
                outcome.track.value, outcome.direction, outcome.quality.value, outcome.exit_reason
            )), unsafe_allow_html=True)
            st.markdown('<div class="evidence-flow">' + "".join(
                f'<div class="evidence-step">{index:02d} · {title}</div>' for index, title in enumerate(
                    ("Decision →", "Entry →", "Risk →", "Exit evaluations →", "Close →", "Outcome"), start=1
                )) + '</div>', unsafe_allow_html=True)
            stages = [
                ("Decision", {"Time": outcome.decision_time, "Opening trace": outcome.opening_trace_id,
                              "Entry model": outcome.entry_model_version}),
                ("Entry", {"Time": outcome.entry_time, "Price": outcome.entry_price,
                           "Initial quantity": outcome.initial_quantity, "Regime": outcome.regime_at_entry}),
                ("Risk", {"Dollar risk": outcome.dollar_risk, "Risk version": outcome.risk_engine_version,
                          "Entry fee": outcome.entry_fee}),
                ("Exit evaluations", {"Exit model": outcome.exit_model_version,
                                      "Evaluation IDs": ", ".join(outcome.evaluation_ids) or None,
                                      "Exit fees": outcome.exit_fees, "Slippage attribution": outcome.estimated_slippage}),
                ("Close", {"Time": outcome.close_time, "Final fill price": outcome.final_exit_price,
                           "Exit reason": outcome.exit_reason, "Regime": outcome.regime_at_exit}),
                ("Outcome", {"Net PnL": outcome.net_pnl, "R": outcome.r_multiple,
                             "Quality": outcome.quality.value, "Duration (seconds)": outcome.duration_seconds}),
            ]
            for start in (0, 3):
                for column, (title, values) in zip(st.columns(3), stages[start:start + 3]):
                    with column, st.container(border=True):
                        st.markdown(f"#### {title}")
                        for label, value in values.items():
                            st.caption(label)
                            st.text(display_value(value) if value is not None else "— UNAVAILABLE")
            with st.expander("Technical provenance · models, fingerprints, costs"):
                st.json({key: value if value is not None else "Unavailable" for key, value in {
                "position_id": outcome.position_id, "outcome_id": outcome.position_outcome_id,
                "opening_trace_id": outcome.opening_trace_id, "entry_model": outcome.entry_model_version,
                "exit_model": outcome.exit_model_version, "risk_version": outcome.risk_engine_version,
                "entry_fee": outcome.entry_fee, "exit_fees": outcome.exit_fees, "total_fees": outcome.total_fees,
                "slippage_attribution": outcome.estimated_slippage, "entry_regime": outcome.regime_at_entry,
                "exit_regime": outcome.regime_at_exit, "exit_reason": outcome.exit_reason,
                "evaluation_ids": outcome.evaluation_ids, "source_fingerprint": outcome.source_fingerprint,
                "data_fingerprints": outcome.data_fingerprints, "outcome_fingerprint": outcome.fingerprint,
                "quality": outcome.quality.value, "quality_notes": outcome.quality_notes,
                }.items()})
            with st.expander("Exact persisted opening trace"):
                trace = view.opening_traces.get(outcome.opening_trace_id)
                if trace is None:
                    st.info("Opening trace unavailable")
                else:
                    st.json(trace)
    with quality:
        st.subheader("Evidence quality")
        st.caption("Unavailable is not zero. COMPLETE describes paper evidence completeness, not guaranteed profitability.")
        st.markdown("".join(badge_html(value) for value in ("COMPLETE", "PARTIAL", "INVALID")), unsafe_allow_html=True)
        st.caption("COMPLETE: required proof passed · PARTIAL: valid lifecycle with evidence gaps · INVALID: contradictory evidence, excluded from profitability.")
        if tracks:
            st.dataframe([{"Track": name, **data["quality_counts"]} for name, data in tracks.items()], hide_index=True, width="stretch")
        st.dataframe([{"Position": row.position_id, "Track": row.track.value, "Quality": row.quality.value,
                       "Notes": "; ".join(row.quality_notes) or "No recorded quality notes",
                       "Missing fields": ", ".join(name for name in (
                           "final_exit_price", "exit_vwap", "entry_fee", "exit_fees", "estimated_slippage", "r_multiple",
                           "exit_reason", "regime_at_exit", "risk_engine_version", "source_fingerprint"
                       ) if getattr(row, name) is None) or "None recorded"} for row in view.outcomes], hide_index=True, width="stretch")
