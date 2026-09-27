# Phase 8 — Unified Intelligence and Regime Brain

Phase 8 is a research-only join of existing market, derivatives, news/macro,
on-chain, narrative, and token-discovery evidence. It does not modify Entry,
Exit, Risk, leverage, paper execution, derivatives ML, or promotion.

## Contracts and protections

`UnifiedIntelligenceSnapshot` contains one component per domain. Every
component records the requested `as_of`, observed/received times, availability,
freshness, provenance, quality, and optional deterministic coverage metadata.
Only records available by `as_of` are joined. Stale records remain visible as
`STALE` but are not used as fresh inputs by the regime classifier. Missing data
remains `UNKNOWN` or `UNAVAILABLE`; it is never converted to zero or neutral.

The deterministic Regime Brain reports trend, volatility, liquidity,
derivatives positioning, event/macro risk, and an overall regime. Its confidence
is a documented fraction of known dimensions, not an ML probability. A
minimum-duration hysteresis guard and append-only transition history prevent
rapid regime flipping.

Detected disagreements are descriptive only, including price/CVD, price/OI,
technical/event, narrative/liquidity, and volatility/order-book conflicts when
the required fresh fields exist. The output is not a LONG/SHORT decision.

## Current data limitations

Historical candles and derivatives feature rows may be stale relative to the
runtime clock. Phase 6 narrative data remains an activity proxy rather than
representative sentiment. Phase 7 token security fields remain explicitly
unknown. Regime classification therefore legitimately returns `UNKNOWN` or
`MIXED` when current evidence is insufficient.

`phase8.research.evaluate_by_regime` provides descriptive grouping for later
Entry/Exit performance, drawdown, win-rate, expected-R, MFE, and MAE analysis.
It does not tune or retrain any current model.
