"""Leakage-safe joins of the existing Phase 3–7 evidence stores."""

from __future__ import annotations

import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import pstdev
from typing import Any

from alfred_trader.features import _ema
from alfred_trader.news import NewsMacroStore
from alfred_trader.phase6.features import build_narrative_features
from alfred_trader.phase6.snapshots import build_snapshot as build_phase6_snapshot
from alfred_trader.phase6.store import Phase6Store
from alfred_trader.phase7.snapshots import build_discovery_snapshot, build_scam_risk_snapshot
from alfred_trader.phase7.store import Phase7Store

from .contracts import Availability, ComponentSnapshot, DimensionState, UnifiedIntelligenceSnapshot
from .regime import classify_regime

UTC = timezone.utc


def _freshness(as_of: datetime, received: datetime | None, limit: timedelta) -> tuple[Availability, int | None]:
    if received is None:
        return Availability.UNAVAILABLE, None
    seconds = max(0, int((as_of - received).total_seconds()))
    return (Availability.AVAILABLE if seconds <= limit.total_seconds() else Availability.STALE), seconds


def _component(
    domain: str, as_of: datetime, values: dict[str, Any], *, observed=None, received=None,
    provenance=(), limit=timedelta(hours=24), unknowns=(), quality="UNKNOWN", confidence=None,
) -> ComponentSnapshot:
    availability, age = _freshness(as_of, received, limit)
    return ComponentSnapshot(
        domain=domain, as_of=as_of, availability=availability, freshness_seconds=age,
        observed_at=observed, received_at=received, provenance=tuple(provenance),
        values=values, unknowns=tuple(unknowns), quality=quality, confidence=confidence,
        confidence_method="deterministic data coverage metadata; not an ML probability",
    )


def _historical_market(as_of: datetime, path: Path, symbol: str) -> ComponentSnapshot:
    rows: list[tuple] = []
    cutoff_ms = int(as_of.timestamp() * 1000)
    try:
        with sqlite3.connect(path) as db:
            rows = db.execute(
                "SELECT open_time_ms, close_time_ms, open, high, low, close, volume "
                "FROM historical_candles WHERE source=? AND symbol=? AND timeframe=? "
                "AND close_time_ms<=? ORDER BY open_time_ms DESC LIMIT 100",
                ("binance_public_spot", symbol, "15m", cutoff_ms),
            ).fetchall()
    except sqlite3.Error:
        rows = []
    rows.reverse()
    if not rows:
        return _component("market", as_of, {}, unknowns=("all technical/price features",), quality="NO_DATA")
    closes = [float(row[5]) for row in rows]
    volumes = [float(row[6]) for row in rows]
    returns = [current / previous - 1 for previous, current in zip(closes, closes[1:]) if previous > 0]
    recent_returns = returns[-20:]
    realized = pstdev(recent_returns) if len(recent_returns) >= 2 else None
    true_ranges = [max(row[2] - row[4], abs(row[3] - rows[index - 1][5]), abs(row[4] - rows[index - 1][5])) for index, row in enumerate(rows[1:], 1)]
    atr = sum(true_ranges[-14:]) / len(true_ranges[-14:]) if true_ranges else None
    fast, slow = _ema(closes, min(12, len(closes))), _ema(closes, min(26, len(closes)))
    gap = (fast - slow) / slow if slow else 0
    price_gap = (closes[-1] - fast) / fast if fast else 0
    if gap > 0.005 and price_gap > 0:
        trend = "TREND_UP"
    elif gap < -0.005 and price_gap < 0:
        trend = "TREND_DOWN"
    elif abs(gap) < 0.002:
        trend = "RANGE"
    else:
        trend = "UNCERTAIN"
    prior_volume = sum(volumes[-21:-1]) / len(volumes[-21:-1]) if len(volumes) > 1 and sum(volumes[-21:-1]) else None
    latest_close = datetime.fromtimestamp(rows[-1][1] / 1000, tz=UTC)
    values = {
        "symbol": symbol, "price": closes[-1], "return_1": returns[-1] if returns else None,
        "trend_state": trend, "momentum": returns[-1] if returns else None,
        "realized_volatility": realized, "atr": atr,
        "atr_pct": atr / closes[-1] if atr is not None and closes[-1] else None,
        "volume_state": (volumes[-1] / prior_volume - 1 if prior_volume else None),
        "market_structure": "higher_highs" if closes[-1] >= max(closes[-6:-1], default=closes[-1]) else "not_higher_high",
        "candle_count": len(rows),
    }
    unknowns = tuple(key for key, value in values.items() if value is None)
    return _component("market", as_of, values, observed=latest_close, received=latest_close,
                      provenance=("data/alfred_historical.sqlite3", "binance_public_spot"),
                      limit=timedelta(hours=2), unknowns=unknowns,
                      quality="CALCULATED_FROM_CANDLES", confidence=1.0 if len(rows) >= 30 else 0.5)


def _derivatives(as_of: datetime, path: Path, symbol: str) -> ComponentSnapshot:
    from alfred_trader.derivatives.feature_store import SQLiteDerivativesFeatureStore
    try:
        row = SQLiteDerivativesFeatureStore(path).as_of(symbol, as_of)
    except (OSError, ValueError, sqlite3.Error):
        row = None
    if row is None:
        return _component("derivatives", as_of, {}, unknowns=("funding", "open_interest", "CVD", "order_book"), quality="NO_DATA")
    values = dict(row.features)
    values["total_book_depth"] = None if values.get("bid_liquidity") is None or values.get("ask_liquidity") is None else values["bid_liquidity"] + values["ask_liquidity"]
    unknowns = tuple(name for name, available in row.availability_mask.items() if not available)
    observed = row.timestamp
    return _component("derivatives", as_of, values, observed=observed, received=row.available_at,
                      provenance=tuple(row.source_dataset_ids), limit=timedelta(hours=2),
                      unknowns=unknowns, quality=f"COVERAGE_{row.coverage_score:.1f}",
                      confidence=row.coverage_score / 100)


def _news_macro(as_of: datetime, path: Path) -> tuple[ComponentSnapshot, ComponentSnapshot]:
    store = NewsMacroStore(path)
    snapshot = __import__("alfred_trader.news.snapshots", fromlist=["build_snapshot"]).build_snapshot(store, as_of)
    recent_cutoff = as_of - timedelta(hours=24)
    events = tuple(item for item in snapshot.events if item.published_at >= recent_cutoff)
    received = max((item.received_at for item in (*snapshot.events, *snapshot.macro)), default=None)
    observed = max((item.published_at for item in events), default=None)
    news = _component("news_events", as_of, {
        "recent_event_count": len(events),
        "high_recent_count": sum(item.importance.value in {"HIGH", "CRITICAL"} for item in events),
        "critical_recent_count": sum(item.importance.value == "CRITICAL" for item in events),
        "event_recency_seconds": None if observed is None else int((as_of - observed).total_seconds()),
        "source_reliability": sorted({item.source_reliability.value for item in events}),
        "event_uncertainty": sum(item.confidence is None for item in events) / len(events) if events else None,
    }, observed=observed, received=received, provenance=tuple(sorted({item.provenance_url for item in events})),
    limit=timedelta(hours=24), unknowns=("event uncertainty",) if not events else (),
    quality="POINT_IN_TIME_EVENTS", confidence=1.0 if events else None)
    macro_values: dict[str, Any] = {"event_window": False, "macro_event_proximity_hours": None}
    future_scheduled = [item.scheduled_at for item in snapshot.macro if item.scheduled_at and item.scheduled_at >= as_of]
    if future_scheduled:
        proximity = min(future_scheduled) - as_of
        macro_values["macro_event_proximity_hours"] = proximity.total_seconds() / 3600
        macro_values["event_window"] = proximity <= timedelta(hours=24)
    latest_by_category = {}
    for item in snapshot.macro:
        latest_by_category[item.category.value] = item
    for category, item in latest_by_category.items():
        macro_values[category] = item.value if item.value is not None else item.actual
    macro_observed = max((item.effective_at or item.published_at or item.received_at for item in snapshot.macro), default=None)
    macro_received = max((item.received_at for item in snapshot.macro), default=None)
    macro = _component("macro", as_of, macro_values, observed=macro_observed, received=macro_received,
                       provenance=tuple(sorted({item.provenance_url for item in snapshot.macro})),
                       limit=timedelta(hours=48), unknowns=("rates/yields", "equity state", "USD proxy") if not snapshot.macro else (),
                       quality="POINT_IN_TIME_MACRO", confidence=1.0 if snapshot.macro else None)
    return news, macro


def _phase6(as_of: datetime, path: Path) -> tuple[ComponentSnapshot, ComponentSnapshot, ComponentSnapshot]:
    store = Phase6Store(path)
    snapshot = build_phase6_snapshot(store, as_of)
    onchain = snapshot.on_chain
    received = max((item.received_at for item in onchain), default=None)
    observed = max((item.observed_at for item in onchain), default=None)
    values = {
        "record_count": len(onchain),
        "chains": sorted({item.chain for item in onchain}),
        "fee_congestion": max((item.value for item in onchain if item.metric == "recommended_fastest_fee" and item.value is not None), default=None),
        "chain_tvl": max((item.value for item in onchain if item.metric == "chain_tvl" and item.value is not None), default=None),
        "activity_observations": sum(item.metric in {"n-transactions", "n-unique-addresses"} for item in onchain),
        "exchange_whale_flows": None,
    }
    unknowns = ("exchange/whale flows",) + (() if values["fee_congestion"] is not None else ("fee congestion",))
    onchain_component = _component("on_chain", as_of, values, observed=observed, received=received,
                                   provenance=tuple(sorted({item.provenance_url for item in onchain})),
                                   limit=timedelta(hours=24), unknowns=unknowns,
                                   quality="POINT_IN_TIME_ON_CHAIN", confidence=0.8 if onchain else None)
    narratives = snapshot.narratives
    features = build_narrative_features(narratives, as_of=as_of)
    received_n = max((item.received_at for item in narratives), default=None)
    observed_n = max((item.observed_at for item in narratives), default=None)
    narrative = _component("narrative", as_of, {
        "mention_velocity": max((item.mention_velocity for item in features), default=None),
        "acceleration": max((item.acceleration for item in features), default=None),
        "source_diversity": max((item.source_diversity for item in features), default=None),
        "topics": [item.topic for item in features],
        "is_representative_sentiment": False,
    }, observed=observed_n, received=received_n,
    provenance=tuple(sorted({item.source for item in narratives})), limit=timedelta(hours=24),
    unknowns=("representative social sentiment", "bot/spam certainty"),
    quality="ACTIVITY_PROXY_ONLY", confidence=0.4 if narratives else None)
    return onchain_component, narrative, snapshot


def _phase7(as_of: datetime, path: Path) -> ComponentSnapshot:
    store = Phase7Store(path)
    discovery = build_discovery_snapshot(store, as_of)
    risks = build_scam_risk_snapshot(store, as_of)
    received = max((item.received_at for item in (*discovery.candidates, *discovery.pools, *risks.risks)), default=None)
    observed = max((item.observed_at for item in (*discovery.pools, *risks.risks)), default=None)
    return _component("token_discovery", as_of, {
        "candidate_count": len(discovery.candidates), "pool_count": len(discovery.pools),
        "risk_count": len(risks.risks), "risk_unknown_components": sum(
            item.holder_concentration.value == "UNKNOWN" for item in risks.risks),
    }, observed=observed, received=received,
    provenance=tuple(sorted({item.source for item in discovery.health})), limit=timedelta(hours=24),
    unknowns=("token safety", "deployer risk") if risks.risks else ("token discovery",),
    quality="RESEARCH_ONLY", confidence=0.5 if discovery.pools else None)


def detect_disagreements(market: ComponentSnapshot, derivatives: ComponentSnapshot,
                         narrative: ComponentSnapshot, token: ComponentSnapshot,
                         regime) -> tuple[str, ...]:
    """Return descriptive conflicts only; never turn them into a decision."""
    disagreements: list[str] = []
    if market.availability is Availability.AVAILABLE and derivatives.availability is Availability.AVAILABLE:
        if (market.values.get("return_1") or 0) > 0 and (derivatives.values.get("cvd_change") or 0) < 0:
            disagreements.append("price rising but CVD falling")
        if (market.values.get("return_1") or 0) > 0 and (derivatives.values.get("oi_change") or 0) < 0:
            disagreements.append("price rising while open interest falls")
    if market.availability is Availability.AVAILABLE and market.values.get("trend_state") == "TREND_UP" and regime.event_macro_risk.value in {"ELEVATED", "EVENT_WINDOW", "EXTREME"}:
        disagreements.append("bullish technical state during elevated macro/event risk")
    if narrative.availability is Availability.AVAILABLE and (narrative.values.get("acceleration") or 0) > 0 and token.values.get("pool_count", 0) > 0 and token.values.get("risk_unknown_components", 0) > 0:
        disagreements.append("narrative acceleration with incomplete token/liquidity risk evidence")
    if regime.volatility.value in {"HIGH", "EXTREME"} and regime.liquidity.value is DimensionState.THIN:
        disagreements.append("high volatility with thin order book")
    return tuple(disagreements)


def build_unified_snapshot(
    as_of: datetime,
    *,
    historical_path: str | Path = "data/alfred_historical.sqlite3",
    derivatives_path: str | Path = "data/alfred_derivatives_features.sqlite3",
    news_path: str | Path = "data/news_macro.sqlite3",
    phase6_path: str | Path = "data/phase6_intelligence.sqlite3",
    phase7_path: str | Path | None = None,
    symbol: str = "BTCUSDT",
    previous=None,
) -> UnifiedIntelligenceSnapshot:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware.")
    point = as_of.astimezone(UTC)
    phase7_default = Path(phase7_path or os.environ.get("ALFRED_PHASE7_DB", "data/phase7_token_risk.sqlite3"))
    if not phase7_default.exists() or phase7_default.stat().st_size == 0:
        runtime = Path("data/phase7_runtime_validation.sqlite3")
        phase7_default = runtime if runtime.exists() else phase7_default
    elif phase7_default.name == "phase7_token_risk.sqlite3":
        try:
            with sqlite3.connect(phase7_default) as db:
                has_records = any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in ("candidates", "pools", "risks"))
            runtime = Path("data/phase7_runtime_validation.sqlite3")
            if not has_records and runtime.exists():
                phase7_default = runtime
        except sqlite3.Error:
            pass
    market = _historical_market(point, Path(historical_path), symbol)
    derivatives = _derivatives(point, Path(derivatives_path), symbol)
    news, macro = _news_macro(point, Path(news_path))
    onchain, narrative, _ = _phase6(point, Path(phase6_path))
    token = _phase7(point, phase7_default)
    regime = classify_regime(market, derivatives, news, macro, previous=previous, as_of=point)
    disagreements = detect_disagreements(market, derivatives, narrative, token, regime)
    unknowns = sorted({f"{component.domain}: {unknown}" for component in (market, derivatives, news, macro, onchain, narrative, token) for unknown in component.unknowns})
    health = {component.domain: component.availability for component in (market, derivatives, news, macro, onchain, narrative, token)}
    return UnifiedIntelligenceSnapshot(point, market, derivatives, news, macro, onchain, narrative, token,
                                       regime, disagreements, tuple(unknowns), health)
