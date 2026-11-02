# Phase 10 V2 versioned lifecycle reconciliation

The standalone PositionOutcomeSynchronizer recognizes only
`phase9-position-evaluation-evidence-v1`. No V1 behavior, table, historical
record, service, trading policy, or Evolution state is changed.

For a fully closed lifecycle with versioned evaluation coverage:

- Sum explicit actual-fill `closed_quantity` and compare with persisted initial
  quantity using the existing position-contract absolute tolerance (`1e-12`).
- Compute exit VWAP only with complete explicit fill prices and quantities.
- Compare `sum(realized_pnl_delta) - entry_fee` with final persisted realized PnL
  using the existing reconciliation absolute tolerance (`1e-9`). Deltas already
  include exit fees; slippage is already in execution prices. Final persisted
  realized PnL remains authoritative, never recomputed or replaced.
- Use the latest explicit regime observation available between entry and close,
  ordered by true `regime_as_of` and stable evaluation ID. Future or naive regime
  timestamps are not proof; do not backdate observations to execution time.
- COMPLETE requires all prior lifecycle, linkage, PIT, price, cost, risk,
  excursion and source-evidence requirements as well as these proofs. Explicit
  contradictions are INVALID/no save. Missing, legacy, mixed-version, or stale
  evidence remains PARTIAL with sorted reason codes.

Old immutable PositionOutcomes are never upgraded or overwritten. Legacy
string-only regime transitions remain untimestamped and are not exit-regime
proof. Mid-upgrade positions with incomplete fill history remain PARTIAL.
Evidence completeness describes paper execution, not real exchange fills or
model promotion. No historical backfill is performed.

`exit_reason` is an optional additive V2 JSON field copied verbatim from the
position's persisted `close_reason`, never inferred from an action/model. Its
absence defaults to None and is not a COMPLETE gate. Explicit reasons enter the
outcome fingerprint; absent reasons retain the pre-extension fingerprint. The
store treats a missing legacy key as equivalent to None for identical no-op
writes, without updating old payloads. Adding/changing a known reason on an
existing immutable outcome remains a conflict; no backfill or table migration.
