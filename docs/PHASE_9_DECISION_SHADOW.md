# Phase 9 — Decision Orchestration + Live Shadow Trading

Phase 9 is a public-data, paper-only orchestration layer. It does not retrain,
promote, authenticate, sign, submit exchange orders, or modify the Entry Brain,
Exit Brain, Risk Engine, Phase 8 thresholds, or Protected Constitution.

## Tracks

- **Baseline** calls the existing Entry Brain and Risk Engine without Phase 8
  contextual filters.
- **Challenger** calls the same Entry Brain and Risk Engine, then applies a
  transparent context decision: `ALLOW`, `ABSTAIN`, `RISK_REDUCE`, or
  `CONTEXT_VETO`.

Raw model output, contextual output, risk output, and final shadow action are
stored separately. UNKNOWN/STALE inputs never become directional evidence.

## Persistence and safety

`alfred_trader/phase9/` stores immutable DecisionTrace records and restart-safe
shadow positions in a separate SQLite database. Trace identity is deterministic
for track, symbol, timestamp, and position, so replaying a cycle is idempotent.
Hypothetical positions use existing pure position updates; there is no execution
adapter or authenticated endpoint.

Runtime validation generated current-data decisions and proved restart
idempotency, but opened **no live shadow position**. Position lifecycle,
partial-exit, cost, and regime-transition behavior is test-covered only. No
threshold was changed and no trade was forced to manufacture a position.

All performance comparisons are descriptive research evidence. Small samples do
not establish statistical significance, edge, or promotion eligibility.

The existing Entry/Exit artifacts remain research baselines, not promoted
champions; prior untouched comparisons lost money. Contextual filtering does not
repair or conceal that model weakness and does not change model probabilities.
