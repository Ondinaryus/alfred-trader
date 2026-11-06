# ALFRED Research Dashboard v0.11

The read-only research workspace follows the existing Streamlit wide-layout,
metric-card and table architecture. It adds Overview, Baseline vs Challenger,
Closed trades, Trade detail / Evidence, and Data quality tabs. The styling is
dark, compact and institutional; it does not redesign other workspaces.

For a safe standalone launch (no trading pages or runners):

```powershell
$env:ALFRED_PHASE10_V2_DB = "C:\path\to\position-outcomes.sqlite3"
$env:ALFRED_PHASE9_DB = "C:\path\to\phase9-shadow.sqlite3"
.venv\Scripts\python.exe -m streamlit run alfred_trader/phase10/research_app.py --server.address localhost --server.port 8501 --theme.base dark
```

Open **http://localhost:8501**. Alternatively, use `streamlit run app.py` and
select **Research Dashboard v0.11**. Other existing workspaces retain their
original behavior and may have write controls; the standalone entry point never
enters them. Database paths must be supplied explicitly via environment or the
read-only source-path inputs. Missing V2 data displays **No V2 evidence yet**;
no database is created, no demo data substituted, and no migration is run.

All metrics come from the existing PerformanceEngine. Headline profitability
uses COMPLETE only and remains track-isolated; PARTIAL/INVALID appear in quality
counts and trade tables, never headline totals. Overview selects one track;
comparison does not declare a winner or promotion eligibility. Drawdown comes
only from Phase 9 equity and includes all track activity. None/UNKNOWN is visible
and distinct from zero. Without either required performance source, metrics show
Unavailable rather than fabricated values.

The dashboard reads open positions, runtime health and exact opening traces from
read-only Phase 9 access. Last-update time is the latest persisted outcome close,
position evaluation or equity timestamp, not wall-clock freshness proof. No
network requests, trading controls, evidence cycles, Evolution mutations,
strategy/config editing, authenticated APIs, or V1 access are introduced.
Existing immutable legacy records and reconciliation limitations remain intact.

## Terminal presentation

The polish uses graphite panels, restrained purple accents, compact metric cards,
tabular numbers and responsive wrapping for laptop screens. SHADOW RESEARCH / NO
REAL CAPITAL stays visible. Mode, COMPLETE trade count, headline metrics, ledger
drawdown and persisted open-position count remain distinct from missing evidence.
Trade labels use colored badge-style cells; evidence detail follows Decision →
Entry → Risk → Exit evaluations → Close → Outcome, with compact provenance
expanders. Labels from persisted evidence are HTML-escaped where badge markup is
used. This changes presentation only, not evidence or performance definitions.

Charts are track-isolated and never invent data: equity/drawdown plot existing
ledger values; symbol/regime bars reuse PerformanceEngine aggregates. Cumulative
COMPLETE-trade PnL/R are display-only running sums in close-time/position-ID order,
not an equity curve or a new profitability metric. Missing R makes that point
and subsequent cumulative R unknown, rather than summing a subset. No artificial
time-zero balance, flat curve, missing-value zero fill or inferred drawdown is
added. With absent series the chart shows UNAVAILABLE. Refresh stays manual;
persisted update times remain observations, not freshness guarantees.
