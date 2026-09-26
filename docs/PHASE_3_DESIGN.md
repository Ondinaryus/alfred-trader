# Phase 3 Design — Probabilistic Entry and Adaptive Exit Brains

## Status and intent

This document remains the governing design for Phase 3. The first transparent
supervised implementation is complete. Exact versions, periods, failures, and
untouched results are recorded in `PHASE_3_EXPERIMENT_PLAN.md` and
`PHASE_3_RESULTS.md`; implementation does not weaken any requirement below.

Phase 3 preserves the transparent Phase 2 strategy as a frozen baseline and
implements two separately trained and evaluated questions:

1. **Entry Brain:** Should ALFRED open this trade?
2. **Adaptive Exit / Position Management Brain:** Now that ALFRED owns this position, should it still own all of it under current evidence?

A correct entry does not imply that a position should remain open until its original take-profit or stop. TP1, TP2, and TP3 are plans and reference levels, not mandatory fixed exits.

Phase 3 remains research, backtest, and paper/shadow work. It must not add authenticated trading, real orders, withdrawals, reinforcement learning, or autonomous live execution.

## 1. Immutable safety hierarchy

The decision hierarchy is:

```text
HARD RISK ENGINE
        ↓
STOP / KILL SWITCH
        ↓
ADAPTIVE EXIT BRAIN
        ↓
ORIGINAL TP PLAN
```

The Exit Brain may exit early, take partial profit, reduce exposure, trail a profitable position, or move a stop only in a risk-reducing direction. The Risk Engine retains final veto.

The Exit Brain must never:

- move a stop farther away merely to avoid realizing a loss;
- increase the original maximum account risk;
- increase leverage to rescue a losing position;
- cancel or bypass a stop, kill switch, or Risk Engine rejection;
- average down unless a later, separately specified and validated strategy explicitly permits it;
- use historical entry confidence to override contradictory current evidence.

For a LONG, a dynamic stop may stay unchanged or move upward only. For a SHORT, it may stay unchanged or move downward only. No stop change may cross the immutable original risk boundary in a risk-increasing direction.

## 2. Required position-management actions

Every eligible point-in-time position evaluation must return exactly one typed action:

- `HOLD`
- `TAKE_PARTIAL_PROFIT`
- `MOVE_STOP`
- `TRAIL_STOP`
- `REDUCE_POSITION`
- `EXIT_FULL`
- `EMERGENCY_EXIT`

The action semantics must work symmetrically for LONG and SHORT positions.

`EMERGENCY_EXIT` is reserved for risk-critical conditions such as stale or inconsistent data, a model/risk-service failure, an exchange/account-state inconsistency in a future execution phase, or a newly detected event that invalidates safe continued exposure. It may not override a harder kill switch; it is an instruction to remove exposure as safely and promptly as the execution layer allows.

Profit alone is never a sufficient exit rule. The forbidden shortcut is:

```text
if profitable:
    sell
```

A profitable position may remain open when its remaining expected risk/reward is favorable. A temporarily losing position may remain open when the thesis is still statistically valid, the stop is intact, and all Risk Engine constraints remain satisfied.

## 3. Typed, UI-independent contracts

Business logic must remain independent of Streamlit and reusable by backtest, paper, and any future controlled live service.

### PositionState

The persistent typed `PositionState` contains at least:

```text
trade_id
symbol
direction

entry_time
entry_price
current_price

initial_stop
current_stop
targets

initial_confidence
current_confidence
initial_forecast
current_forecast

position_size
remaining_position_size
approved_leverage

unrealized_pnl
realized_pnl
current_R
MFE
MAE

bars_in_trade
original_reasons
current_reasons

exit_brain_action
last_evaluation_time
```

Here, `position_size` is the original approved size and `remaining_position_size` is the currently open size after partial exits or reductions. The production implementation should also retain the immutable original risk boundary, initial approved dollar risk, prior management decisions, partial-fill history, data freshness, and a monotonic version or event sequence for auditability.

### PositionDecision

The typed `PositionDecision` contains at least:

```text
action
confidence
close_fraction
new_stop
reason_codes
human_readable_reasons
timestamp
```

`action` uses the full seven-action set above. Validation rules must include:

- `HOLD`: `close_fraction = 0` and `new_stop = null`;
- `TAKE_PARTIAL_PROFIT` / `REDUCE_POSITION`: `0 < close_fraction < 1` and `new_stop = null`;
- `EXIT_FULL` / `EMERGENCY_EXIT`: `close_fraction = 1` and `new_stop = null`;
- `MOVE_STOP` / `TRAIL_STOP`: `close_fraction = 0` and a valid `new_stop` that only reduces risk;
- payloads that combine two actions are invalid unless a later specification introduces an explicit compound-decision schema;
- every decision: timezone-aware timestamp, confidence in `[0, 1]`, machine-readable reason codes, and plain-language reasons.

## 4. Point-in-time position loop

Every open position must be re-evaluated on every eligible market update using information available at that moment only.

The chronological loop is:

```text
ingest the next eligible market update
        ↓
apply data-validity, kill-switch, hard-stop, and conservative intrabar-ambiguity rules
        ↓
if still open, update reachable PositionState, MFE, MAE, PnL, and time in trade
        ↓
calculate point-in-time market and position features
        ↓
run Adaptive Exit Brain
        ↓
apply Risk Engine veto and stop-direction constraints
        ↓
HOLD / PARTIAL / STOP MOVE / TRAIL / REDUCE / EXIT
        ↓
only then consider a new entry
```

Hard stops and kill switches preempt the Exit Brain. If the conservative OHLC ambiguity policy assumes that a stop was reached first, the position closes and receives no later same-bar Exit Brain decision. MFE, MAE, and other position state may include only the portion of the price path reachable before the assumed exit; post-exit candle extremes are excluded.

No future candle, future intrabar path, later revision, or post-decision event may be visible to the Exit Brain. A decision made at a candle close may execute only under the same latency and cost rules used by the Phase 2 engine. The engine must record the feature timestamp, decision timestamp, execution timestamp, and reasons.

The existing fixed-exit engine remains available as Baseline A. Adaptive behavior must be introduced as a separate policy/configuration so it cannot silently rewrite historical baseline results.

## 5. Remaining-opportunity forecast

The Exit Brain must evaluate the opportunity remaining from the **current price**, not merely repeat the probability calculated at entry.

Required forecast concepts include:

- probability of continued favorable movement;
- probability of material profit retracement;
- expected return from the current price;
- expected remaining favorable and adverse excursion;
- probability the next target is reached before the current/dynamic stop;
- probability the current or trailing stop is reached first;
- market-regime change probability;
- volatility expansion and tail-risk probability;
- model disagreement and forecast uncertainty;
- new event/news risk when point-in-time event data becomes available.

Historical entry confidence is one state feature, not an authority over the current forecast.

## 6. Position-state feature plan

### Phase 3 core features

- current unrealized and realized PnL;
- current R multiple;
- MFE and MAE;
- distance from entry, current stop, and next target;
- time and bars in trade;
- recent return and return acceleration/deceleration;
- momentum acceleration/deceleration;
- volume acceleration/deceleration;
- EMA/trend state and changes;
- RSI level and change;
- ATR/volatility level and change;
- BTC/market proxy regime change;
- current continuation and retracement probabilities from the exit/remaining-opportunity forecast;
- forecast expected return from the current price, expected remaining MFE/MAE, and forecast uncertainty;
- current entry-model probability and historical entry confidence as context only, where available.

Every feature must be reproducible at its event timestamp without future leakage.

### Later enrichment

- order-book imbalance and CVD;
- open interest, funding, liquidations, and basis;
- verified news/events and macro risk;
- social momentum and narrative state;
- on-chain events;
- cross-exchange divergence.

These later inputs are not prerequisites for the first transparent supervised baseline and must not be silently approximated when unavailable.

## 7. Dynamic profit protection behavior

The policy must be capable of the following evidence-based outcomes:

- **HOLD:** continuation probability and expected remaining return remain favorable.
- **MOVE_STOP:** the thesis remains valid but reversal risk justifies locking part of the gain.
- **TRAIL_STOP:** a favorable trend remains active and a monotonic trailing rule protects accrued profit.
- **TAKE_PARTIAL_PROFIT:** edge has weakened enough to realize a defined fraction while retaining reduced exposure.
- **REDUCE_POSITION:** uncertainty, volatility, correlation, or event risk warrants smaller exposure even when the position is not yet at a planned TP.
- **EXIT_FULL:** expected remaining return has turned unfavorable or reversal/retracement risk dominates.
- **EMERGENCY_EXIT:** a hard operational or market-risk condition requires immediate exposure removal.

The decision must state why the remaining opportunity changed, what fraction is affected, how any new stop was derived, and whether the Risk Engine adjusted or rejected the request.

## 8. Separate supervised-learning targets

Phase 3 must not train one prediction target and reuse it indiscriminately.

### Entry-model targets

Candidates include:

- `P(TP before SL)` under a declared horizon and cost model;
- future return distribution or quantiles;
- future volatility;
- expected MFE/MAE and time-to-target.

### Exit-model targets

Candidates include:

- probability of continued favorable movement from the current state;
- probability of material retracement;
- expected return from the current price;
- expected remaining MFE and MAE;
- probability the next target is reached before the dynamic stop;
- profit-giveback distribution under a declared horizon.

Begin with transparent supervised baselines, calibration, and interpretable feature attribution. Do not begin with reinforcement learning. Labels may use future outcomes during offline dataset construction, but inference features and decisions must remain strictly point-in-time.

## 9. Frozen comparisons

Do not replace or mutate the Phase 2 baseline. Maintain three explicitly versioned experiment families:

### Baseline A — Fixed exits

Current frozen entry rules with fixed stop and fixed TP1/TP2/TP3 management.

### Challenger B — Adaptive exits

The same frozen entry rules with the Adaptive Exit Brain.

### Challenger C — ML entry and adaptive exits

A separately versioned probabilistic entry model plus the validated Adaptive Exit Brain.

Every comparison must use identical data intervals, latency, fees, spread, slippage, funding disclosure, risk limits, and position-sizing rules. Before opening the untouched test, define risk- and cost-aware relative-improvement criteria against Baseline A. Challenger B must demonstrate the pre-registered out-of-sample improvement—not merely fit historical paths—before promotion. The criterion need not require absolute profitability, and losing or inconclusive results remain valid evidence. No challenger may be promoted on one profitable period.

## 10. Required exit-quality metrics

In addition to the Phase 2 metrics, record and compare:

- MFE capture ratio;
- profit giveback;
- exit efficiency;
- average R;
- average win and loss;
- net return and profit factor;
- maximum drawdown;
- fees and modeled funding;
- turnover;
- trade duration;
- action counts, close fractions, stop moves, and Risk Engine vetoes.

### MFE Capture Ratio

For a profitable trade, measure realized favorable PnL relative to its maximum realistically available favorable excursion. Define denominator and treatment of fees consistently; never manufacture a favorable intrabar path from OHLC data.

### Profit Giveback

Measure peak unrealized favorable PnL minus realized PnL. Report both currency and R units where possible.

### Exit Efficiency

Post-trade analysis may compare the actual exit to a clearly defined best realistically available price after the exit decision. Future data may be used only for this retrospective metric, never for the actual decision or execution.

## 11. Anti-overfitting and evaluation protocol

The January 2024 Phase 2 results are already known:

- BTC baseline lost money;
- ETH baseline lost money;
- SOL baseline lost money.

January 2024 is therefore development-known evidence and must not be presented as an untouched test or used as a target for hand-designed exit thresholds. Do not tune a policy merely to turn these three runs profitable.

Before training or selecting adaptive-exit logic:

1. pre-register chronological training/calibration periods;
2. pre-register validation periods for model/policy selection;
3. reserve untouched later out-of-sample test periods;
4. use rolling or anchored walk-forward evaluation with purge/embargo where labels overlap;
5. freeze features, labels, thresholds, costs, and comparison rules before opening each final test period;
6. report every tested asset/window, including losing and inconclusive results;
7. retain Baseline A unchanged for all comparisons.

No random time-series shuffling is permitted. Repeatedly inspecting and retuning against the final test period invalidates it; a new untouched period must then be reserved.

## 12. Explainable user experience

For an open position, the dashboard should eventually show:

- symbol, direction, and approved leverage;
- entry, current price, unrealized/realized PnL, and current R;
- initial and current stop;
- remaining size and targets;
- current position decision and confidence;
- continuation/retracement probabilities and expected remaining return;
- profit-protection action;
- plain-language reasons and any Risk Engine veto or adjustment;
- freshness and last evaluation time.

When the position decision changes, show the previous and new action, affected size/stop, execution status, profit secured or risk removed, and a concise explanation such as momentum deterioration, negative expected remaining return, rising reversal probability, or regime change.

The user must be able to understand why ALFRED changed its mind.

## 13. Phase 3 delivery sequence

1. Freeze and version Baseline A, its datasets, costs, and January 2024 results.
2. Add typed `PositionState`, `PositionAction`, and `PositionDecision` contracts with safety validation and unit tests.
3. Extend the event-driven engine with an injectable point-in-time position-management policy while preserving fixed-exit mode.
4. Build leakage-audited entry and exit training datasets with separate labels.
5. Establish simple calibrated supervised baselines and a deterministic transparent exit-policy comparator.
6. Run Baseline A versus Challenger B in walk-forward validation, then on a pre-registered untouched test.
7. Add the ML entry challenger only after the exit comparison is trustworthy.
8. Run paper/shadow evaluation and add the explainable open-position UI.

## 14. Phase 3 acceptance criteria

- Fixed-exit Baseline A remains reproducible and unchanged.
- Every Exit Brain input is point-in-time and has an auditable timestamp.
- Both LONG and SHORT paths support all seven actions.
- Stop changes cannot increase original risk and the Risk Engine can veto every management action.
- Backtest, paper, and future live callers use the same typed position-management interface.
- Separate entry and exit targets are documented, calibrated, and evaluated chronologically.
- Baseline A, Challenger B, and Challenger C reports include the full cost model and integrity disclosure.
- MFE capture, giveback, exit efficiency, turnover, duration, and standard risk/performance metrics are reported.
- January 2024 is never described as unseen or used as an optimization or threshold-tuning target.
- Challenger B satisfies pre-registered risk- and cost-aware out-of-sample improvement criteria relative to frozen Baseline A before promotion.
- No real-money execution or reinforcement learning is introduced in Phase 3.

## 15. First implementation record

The first implementation uses XGBoost adapters, chronological Platt calibration,
typed `PositionState` / `PositionDecision` contracts, deterministic ATR stop
placement, an append-only registry, and separate adaptive backtest engines.
Baseline A remains on its original engine. Paper mode exposes and logs the same
Exit Brain recommendation but never places an exchange order.

The preregistered November–December 2023 holdout did not satisfy promotion
criteria: all A/B/C runs for BTC, ETH, and SOL lost money. Challenger B improved
ETH only, while Challenger C mostly abstained on BTC/ETH and degraded SOL. The
fitted model did not issue an `EXIT_FULL` in that holdout. No post-test threshold
was changed. These failures are retained in `PHASE_3_RESULTS.md` and the
architecture remains available for better data and later challenger versions.
