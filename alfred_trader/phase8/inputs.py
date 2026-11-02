"""Leakage-safe joins of the existing Phase 3–7 evidence stores."""

from __future__ import annotations

import math
import json
import os
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import pstdev
from typing import Any

from alfred_trader.features import _ema
from alfred_trader.news import NewsMacroStore
from alfred_trader.news.serialization import event_from_payload, macro_from_payload
from alfred_trader.news.snapshots import IntelligenceSnapshot
from alfred_trader.phase6.features import build_narrative_features
from alfred_trader.phase6.contracts import Phase6Snapshot
from alfred_trader.phase6.serialization import narrative_from_payload, on_chain_from_payload
from alfred_trader.phase6.store import Phase6Store
from alfred_trader.phase7.serialization import candidate_from_payload, pool_from_payload, risk_from_payload
from alfred_trader.phase7.store import Phase7Store

from .contracts import Availability, ComponentSnapshot, DimensionState, UnifiedIntelligenceSnapshot
from .regime import classify_regime

UTC = timezone.utc
DEFAULT_FRESHNESS_LIMITS = {
    "market": timedelta(hours=2), "derivatives": timedelta(hours=2),
    "news_events": timedelta(hours=24), "macro": timedelta(hours=48),
    "on_chain": timedelta(hours=24), "narrative": timedelta(hours=24),
    "token_discovery": timedelta(hours=24),
}


def _recent_as_of(store, table: str, as_of: datetime, limit: timedelta, converter) -> tuple:
    """Read a received-time window; retain at most one older stale marker.

    All table names come from fixed internal callers. Existing received-at
    indexes keep the query independent of total historical row count.
    """
    with store._connect() as db:
        rows = db.execute(f"SELECT payload_json FROM {table} WHERE received_at BETWEEN ? AND ? "
                          "ORDER BY received_at", ((as_of - limit).isoformat(), as_of.isoformat())).fetchall()
        if not rows:
            rows = db.execute(f"SELECT payload_json FROM {table} WHERE received_at<=? "
                              "ORDER BY received_at DESC LIMIT 1", (as_of.isoformat(),)).fetchall()
    return tuple(converter(json.loads(row[0])) for row in rows)


def _freshness(as_of: datetime, received: datetime | None, limit: timedelta) -> tuple[Availability, int | None]:
    if received is None:
        return Availability.UNAVAILABLE, None
    seconds = int((as_of - received).total_seconds())
    if seconds < 0:
        return Availability.UNAVAILABLE, None
    return (Availability.AVAILABLE if seconds <= limit.total_seconds() else Availability.STALE), seconds


def _component(
    domain: str, as_of: datetime, values: dict[str, Any], *, observed=None, received=None,
    provenance=(), limit=timedelta(hours=24), unknowns=(), quality="UNKNOWN", confidence=None,
) -> ComponentSnapshot:
    # A newly fetched historical observation is still old evidence. The later
    # of the two ages must satisfy the limit before a component is fresh.
    available_at = min((time for time in (observed, received) if time is not None), default=None)
    availability, age = _freshness(as_of, available_at, limit)
    return ComponentSnapshot(
        domain=domain, as_of=as_of, availability=availability, freshness_seconds=age,
        observed_at=observed, received_at=received, provenance=tuple(provenance),
        values=values, unknowns=tuple(unknowns), quality=quality, confidence=confidence,
        confidence_method="deterministic data coverage metadata; not an ML probability",
    )


def _historical_market(as_of: datetime, path: Path, symbol: str, limit: timedelta) -> ComponentSnapshot:
    if not path.is_file():
        return _component("market", as_of, {"symbol": symbol}, unknowns=("all technical/price features",), quality="NO_DATA")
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
        return _component("market", as_of, {"symbol": symbol}, unknowns=("all technical/price features",), quality="NO_DATA")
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
                      limit=limit, unknowns=unknowns,
                      quality="CALCULATED_FROM_CANDLES", confidence=1.0 if len(rows) >= 30 else 0.5)


def _derivatives(as_of: datetime, path: Path, symbol: str, limit: timedelta) -> ComponentSnapshot:
    from alfred_trader.derivatives.feature_store import SQLiteDerivativesFeatureStore
    if not path.is_file():
        return _component("derivatives", as_of, {}, unknowns=("funding", "open_interest", "CVD", "order_book"), quality="NO_DATA")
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
                      provenance=tuple(row.source_dataset_ids), limit=limit,
                      unknowns=unknowns, quality=f"COVERAGE_{row.coverage_score:.1f}",
                      confidence=row.coverage_score / 100)


def _news_macro(as_of: datetime, path: Path, limits: dict[str, timedelta]) -> tuple[ComponentSnapshot, ComponentSnapshot]:
    store = NewsMacroStore(path)
    snapshot = IntelligenceSnapshot(as_of,
        _recent_as_of(store, "events", as_of, limits["news_events"], event_from_payload),
        _recent_as_of(store, "macro_records", as_of, limits["macro"], macro_from_payload), store.health())
    recent_cutoff = as_of - limits["news_events"]
    events = tuple(item for item in snapshot.events if item.published_at >= recent_cutoff)
    historical = events or snapshot.events
    received = max((item.received_at for item in historical), default=None)
    observed = max((item.published_at for item in historical), default=None)
    news = _component("news_events", as_of, {
        "recent_event_count": len(events) if events else None,
        "high_recent_count": sum(item.importance.value in {"HIGH", "CRITICAL"} for item in events) if events else None,
        "critical_recent_count": sum(item.importance.value == "CRITICAL" for item in events) if events else None,
        "event_recency_seconds": None if observed is None else int((as_of - observed).total_seconds()),
        "source_reliability": sorted({item.source_reliability.value for item in events}),
        "event_uncertainty": sum(item.confidence is None for item in events) / len(events) if events else None,
    }, observed=observed, received=received, provenance=tuple(sorted({item.provenance_url for item in events})),
    limit=limits["news_events"], unknowns=("event uncertainty",) if not events else (),
    quality="POINT_IN_TIME_EVENTS", confidence=1.0 if events else None)
    macro_values: dict[str, Any] = {"event_window": None, "macro_event_proximity_hours": None}
    future_scheduled = [item.scheduled_at for item in snapshot.macro
                        if item.scheduled_at and item.scheduled_at >= as_of
                        and (item.published_at or item.received_at) >= as_of - limits["macro"]]
    if future_scheduled:
        proximity = min(future_scheduled) - as_of
        macro_values["macro_event_proximity_hours"] = proximity.total_seconds() / 3600
        macro_values["event_window"] = proximity <= timedelta(hours=24)
    latest_by_category = {}
    for item in snapshot.macro:
        if (item.effective_at and item.effective_at > as_of) or (item.scheduled_at and item.scheduled_at > as_of):
            continue  # A known schedule is not a published actual.
        if (item.effective_at or item.published_at or item.received_at) < as_of - limits["macro"]:
            continue  # An old series value is not refreshed by another series.
        category = item.category.value
        current = latest_by_category.get(category)
        if current is None or ((item.effective_at or item.published_at or item.received_at), item.received_at) > (
                (current.effective_at or current.published_at or current.received_at), current.received_at):
            latest_by_category[category] = item
    for category, item in latest_by_category.items():
        macro_values[category] = item.value if item.value is not None else item.actual
    eligible_macro = tuple(item for item in snapshot.macro if not item.effective_at or item.effective_at <= as_of
                           or (item.scheduled_at is not None and item.scheduled_at >= as_of))
    macro_observed = max((item.effective_at if item.effective_at and item.effective_at <= as_of else None)
                         or item.published_at or item.received_at for item in eligible_macro) if eligible_macro else None
    macro_received = max((item.received_at for item in eligible_macro), default=None)
    macro = _component("macro", as_of, macro_values, observed=macro_observed, received=macro_received,
                       provenance=tuple(sorted({item.provenance_url for item in eligible_macro})),
                       limit=limits["macro"], unknowns=("rates/yields", "equity state", "USD proxy") if not latest_by_category else (),
                       quality="POINT_IN_TIME_MACRO", confidence=1.0 if latest_by_category or future_scheduled else None)
    return news, macro


def _phase6(as_of: datetime, path: Path, limits: dict[str, timedelta]) -> tuple[ComponentSnapshot, ComponentSnapshot, object]:
    store = Phase6Store(path)
    snapshot = Phase6Snapshot(as_of,
        _recent_as_of(store, "on_chain", as_of, limits["on_chain"], on_chain_from_payload),
        _recent_as_of(store, "narratives", as_of, limits["narrative"], narrative_from_payload), store.health())
    onchain_all = tuple(item for item in snapshot.on_chain if item.observed_at <= as_of)
    onchain = tuple(item for item in onchain_all if item.observed_at >= as_of - limits["on_chain"])
    latest_metrics = {}
    for item in onchain:
        key = (item.source, item.chain, item.entity, item.metric)
        if key not in latest_metrics or (item.observed_at, item.received_at) > (
                latest_metrics[key].observed_at, latest_metrics[key].received_at):
            latest_metrics[key] = item
    current_metrics = tuple(latest_metrics.values())
    received = max((item.received_at for item in onchain), default=None) if onchain else max((item.received_at for item in onchain_all), default=None)
    observed = max((item.observed_at for item in onchain), default=None) if onchain else max((item.observed_at for item in onchain_all), default=None)
    values = {
        "record_count": len(onchain) if onchain else None,
        "chains": sorted({item.chain for item in onchain}) if onchain else None,
        "fee_congestion": max((item.value for item in current_metrics if item.metric == "recommended_fastest_fee" and item.value is not None), default=None),
        "chain_tvl": max((item.value for item in current_metrics if item.metric == "chain_tvl" and item.value is not None), default=None),
        "activity_observations": sum(item.metric in {"n-transactions", "n-unique-addresses"} for item in onchain) if onchain else None,
        "exchange_whale_flows": None,
    }
    unknowns = ("exchange/whale flows",) + (() if values["fee_congestion"] is not None else ("fee congestion",))
    onchain_component = _component("on_chain", as_of, values, observed=observed, received=received,
                                   provenance=tuple(sorted({item.provenance_url for item in onchain})),
                                   limit=limits["on_chain"], unknowns=unknowns,
                                   quality="POINT_IN_TIME_ON_CHAIN", confidence=0.8 if onchain else None)
    narratives_all = tuple(item for item in snapshot.narratives if item.observed_at <= as_of)
    narratives = tuple(item for item in narratives_all if item.observed_at >= as_of - limits["narrative"])
    features = build_narrative_features(narratives, as_of=as_of)
    received_n = max((item.received_at for item in narratives or narratives_all), default=None)
    observed_n = max((item.observed_at for item in narratives or narratives_all), default=None)
    narrative = _component("narrative", as_of, {
        "mention_velocity": max((item.mention_velocity for item in features), default=None),
        "acceleration": max((item.acceleration for item in features), default=None),
        "source_diversity": max((item.source_diversity for item in features), default=None),
        "topics": [item.topic for item in features],
        "is_representative_sentiment": False,
    }, observed=observed_n, received=received_n,
    provenance=tuple(sorted({item.source for item in narratives})), limit=limits["narrative"],
    unknowns=("representative social sentiment", "bot/spam certainty"),
    quality="ACTIVITY_PROXY_ONLY", confidence=0.4 if narratives else None)
    return onchain_component, narrative, snapshot


def _phase7(as_of: datetime, path: Path, limit: timedelta) -> ComponentSnapshot:
    store = Phase7Store(path)
    all_candidates = _recent_as_of(store, "candidates", as_of, limit, candidate_from_payload)
    all_pools = _recent_as_of(store, "pools", as_of, limit, pool_from_payload)
    all_risks = _recent_as_of(store, "risks", as_of, limit, risk_from_payload)
    def newest_per_identity(records, key, observed):
        latest = {}
        for item in records:
            identity = key(item)
            previous = latest.get(identity)
            if previous is None or (observed(item), item.received_at, item.fingerprint) > (
                    observed(previous), previous.received_at, previous.fingerprint):
                latest[identity] = item
        return tuple(latest[identity] for identity in sorted(latest))

    candidates = newest_per_identity(
        (item for item in all_candidates if item.discovered_at >= as_of - limit),
        lambda item: (item.source, item.chain, item.token_address.lower()), lambda item: item.discovered_at)
    pools = newest_per_identity(
        (item for item in all_pools if item.observed_at >= as_of - limit),
        lambda item: (item.source, item.chain, item.pool_address.lower()), lambda item: item.observed_at)
    risks_eligible = newest_per_identity(
        (item for item in all_risks if item.observed_at >= as_of - limit),
        lambda item: (item.source, item.chain, item.token_address.lower()), lambda item: item.observed_at)
    all_records = (*all_candidates, *all_pools, *all_risks)
    received = max((item.received_at for item in (candidates + pools + risks_eligible) or all_records), default=None)
    observed = max((item.observed_at for item in pools + risks_eligible), default=None)
    if observed is None:
        observed = max((item.discovered_at for item in candidates), default=None)
    if observed is None:
        observed = max((item.observed_at if hasattr(item, "observed_at") else item.discovered_at for item in all_records), default=None)
    return _component("token_discovery", as_of, {
        "candidate_count": len(candidates) if candidates else None,
        "pool_count": len(pools) if pools else None,
        "risk_count": len(risks_eligible) if risks_eligible else None,
        "risk_unknown_components": sum(item.holder_concentration.value == "UNKNOWN" for item in risks_eligible) if risks_eligible else None,
    }, observed=observed, received=received,
    provenance=tuple(sorted({item.provenance_url for item in (candidates + pools + risks_eligible)})), limit=limit,
    unknowns=("token safety", "deployer risk") if risks_eligible else ("token discovery", "token safety", "deployer risk"),
    quality="RESEARCH_ONLY", confidence=0.5 if pools else None)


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
    if narrative.availability is Availability.AVAILABLE and token.availability is Availability.AVAILABLE and (narrative.values.get("acceleration") or 0) > 0 and (token.values.get("pool_count") or 0) > 0 and (token.values.get("risk_unknown_components") or 0) > 0:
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
    freshness_limits: dict[str, timedelta] | None = None,
) -> UnifiedIntelligenceSnapshot:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware.")
    point = as_of.astimezone(UTC)
    limits = {**DEFAULT_FRESHNESS_LIMITS, **(freshness_limits or {})}
    if any(value <= timedelta(0) for value in limits.values()):
        raise ValueError("freshness limits must be positive")
    # A validation-only database is never a substitute for an empty production
    # store. It remains accessible only when explicitly supplied by a caller.
    phase7_default = Path(phase7_path or os.environ.get("ALFRED_PHASE7_DB", "data/phase7_token_risk.sqlite3"))
    market = _historical_market(point, Path(historical_path), symbol, limits["market"])
    derivatives = _derivatives(point, Path(derivatives_path), symbol, limits["derivatives"])
    news, macro = _news_macro(point, Path(news_path), limits)
    onchain, narrative, _ = _phase6(point, Path(phase6_path), limits)
    token = _phase7(point, phase7_default, limits["token_discovery"])
    # A fresh equity/yield price is not proof of *no* upcoming macro event.
    # Keep its actual component for consumers, but do not offer it to the
    # unchanged Regime Brain as evidence that missing calendar data is normal.
    regime_macro = replace(macro, availability=Availability.UNAVAILABLE) if macro.values.get("event_window") is None else macro
    regime = classify_regime(market, derivatives, news, regime_macro, previous=previous, as_of=point)
    disagreements = detect_disagreements(market, derivatives, narrative, token, regime)
    unknowns = sorted({f"{component.domain}: {unknown}" for component in (market, derivatives, news, macro, onchain, narrative, token) for unknown in component.unknowns})
    health = {component.domain: component.availability for component in (market, derivatives, news, macro, onchain, narrative, token)}
    return UnifiedIntelligenceSnapshot(point, market, derivatives, news, macro, onchain, narrative, token,
                                       regime, disagreements, tuple(unknowns), health)
