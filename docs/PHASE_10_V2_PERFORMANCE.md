# Read-only V2 paper performance

```powershell
python -m alfred_trader.phase10.performance --database <v2-db> --phase9-database <phase9-db>
```

`PerformanceEngine(database, phase9_database).report()` requires explicit paths.
Both stores are read-only: no creation, migrations, synchronization, backfill,
training, promotion, strategy changes, or exchange execution. CLI output is
deterministic JSON without wall-clock timestamps or machine-dependent paths.
Missing inputs fail explicitly with status UNAVAILABLE, never fake data.

Headline and direction/symbol/entry-regime breakdowns use COMPLETE V2 outcomes
only, separately for BASELINE and CHALLENGER. COMPLETE/PARTIAL/INVALID counts
include all stored outcomes. No profitability is attributed to excluded records.

Definitions:
- Wins/losses/breakeven use positive/negative/exact-zero authoritative net PnL.
- Win rate = wins / all COMPLETE trades, including breakeven.
- Gross, fees, slippage attribution and net sum their persisted V2 fields.
  Slippage is already embedded in fills; it is never deducted again.
- Average PnL and R use all COMPLETE trades. Expectancy in R is the empirical
  mean persisted R, equivalent to probability-weighted winning/losing R.
- Profit factor = positive net PnL / absolute negative net PnL. Without losses,
  return null with NO_LOSSES (not Infinity); losses without wins give zero.
- Best/worst use net PnL, breaking ties by position ID.
- Duration averages persisted seconds; MFE/MAE average quote-currency values.
- MFE capture = sum(net PnL) / sum(MFE), only for known positive total MFE.
  It is a pooled net capture ratio, not an average per-trade fraction; it can be
  negative or exceed one and is never clamped.
- Empty or incomplete-input aggregates are null, not zero/subset averages.

Exit reasons use the optional V2 `exit_reason`, copied exactly from persisted
Phase 9 `close_reason` during synchronization. This breakdown also uses only
COMPLETE outcomes. Legacy/missing reasons use UNAVAILABLE; the status reports
AVAILABLE, PARTIALLY_AVAILABLE, UNAVAILABLE, or NO_TRADES. No reason is guessed
from models/actions, and performance never joins Phase 9 position data.

Maximum drawdown is the maximum persisted `shadow_equity.drawdown` per track.
It includes all paper equity activity, not just COMPLETE outcomes, and remains
null without ledger evidence. No drawdown/equity curve is reconstructed from
closed outcomes. Track comparisons are descriptive deltas only: unequal sample
sizes are exposed, no winner or promotion eligibility is declared.
