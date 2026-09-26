"""Reproducible descriptive Phase 4B research over immutable public datasets.

This module computes diagnostics, not trading signals.  It never trains or
loads the Phase 3 models and never chooses entry/exit actions.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Iterable, Sequence

from .archive import ArchiveResult, ArchiveStream, DerivativesArchiveStore
from .basis import build_basis_records
from .feature_store import (
    DerivativesFeatureRow,
    SQLiteDerivativesFeatureStore,
    feature_dataset_fingerprint,
)
from .historical import DerivativesHistoricalDataService
from .models import BINANCE_USDTM_SOURCE, FundingRateRecord
from .orderbook import LocalOrderBook, calculate_order_book_features, parse_binance_depth_snapshot
from .positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    OpenInterestRecord,
    PositioningRatioRecord,
    TakerBuySellRecord,
)
from .raw_archive import ParquetRawArchive, RawArchiveManifest, RawStream
from .snapshot import FeatureObservation, build_derivatives_snapshot
from .trade_flow import aggregate_trade_flow, parse_binance_aggregate_trade


PHASE4B_RESEARCH_VERSION = "phase4b-descriptive-research-v1"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
TIMEFRAME = "15m"
START = datetime(2026, 8, 25, tzinfo=timezone.utc)
END = datetime(2026, 9, 23, tzinfo=timezone.utc)
AGG_START = datetime(2026, 9, 23, 14, 50, tzinfo=timezone.utc)
AGG_END = datetime(2026, 9, 23, 14, 55, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Phase4BResearchPaths:
    derivatives_db: Path
    intelligence_db: Path
    feature_db: Path
    raw_root: Path
    output_file: Path

    @classmethod
    def under(cls, root: Path) -> "Phase4BResearchPaths":
        return cls(
            derivatives_db=root / "data" / "alfred_derivatives.sqlite3",
            intelligence_db=root / "data" / "alfred_derivatives_intelligence.sqlite3",
            feature_db=root / "data" / "alfred_derivatives_features.sqlite3",
            raw_root=root / "data" / "derivatives_intelligence",
            output_file=(
                root
                / "artifacts"
                / "phase4b"
                / "recent-2026-08-25_2026-09-23"
                / "phase4b_results.json"
            ),
        )


def _json_default(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    raise TypeError(type(value).__name__)


def _finite(values: Iterable[float | None]) -> list[float]:
    return [float(value) for value in values if value is not None and math.isfinite(value)]


def _mean(values: Iterable[float | None]) -> float | None:
    cleaned = _finite(values)
    return None if not cleaned else sum(cleaned) / len(cleaned)


def _correlation(left: Sequence[float], right: Sequence[float]) -> float | None:
    pairs = [
        (float(x), float(y))
        for x, y in zip(left, right)
        if math.isfinite(float(x)) and math.isfinite(float(y))
    ]
    if len(pairs) < 3:
        return None
    xs, ys = zip(*pairs)
    x_mean, y_mean = sum(xs) / len(xs), sum(ys) / len(ys)
    numerator = sum((x - x_mean) * (y - y_mean) for x, y in pairs)
    x_scale = math.sqrt(sum((x - x_mean) ** 2 for x in xs))
    y_scale = math.sqrt(sum((y - y_mean) ** 2 for y in ys))
    if x_scale == 0 or y_scale == 0:
        return None
    return numerator / (x_scale * y_scale)


def _coverage(records: Sequence[object], start: datetime, end: datetime) -> dict[str, object]:
    expected = int((end - start) / timedelta(minutes=15))
    count = len(records)
    timestamps = [
        getattr(item, "timestamp", getattr(item, "open_time", None))
        for item in records
    ]
    if any(value is None for value in timestamps):
        raise TypeError("Coverage records must expose timestamp or open_time.")
    gap_count = sum(
        max(0, int((current - previous) / timedelta(minutes=15)) - 1)
        for previous, current in zip(timestamps, timestamps[1:])
    )
    return {
        "expected_rows": expected,
        "row_count": count,
        "coverage_pct": 100.0 * count / expected,
        "gap_count": gap_count,
        "gap_pct": 100.0 * max(expected - count, 0) / expected,
        "first_timestamp": timestamps[0] if timestamps else None,
        "last_timestamp": timestamps[-1] if timestamps else None,
    }


def _latest_low_frequency(
    store: DerivativesArchiveStore, symbol: str, stream: ArchiveStream
) -> ArchiveResult:
    result = store.latest(
        symbol=symbol,
        stream=stream,
        period=TIMEFRAME,
        dataset_version=DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    )
    if result is None or result.run.requested_start != START or result.run.requested_end != END:
        raise RuntimeError(f"Exact Phase 4B {stream.value} dataset unavailable for {symbol}.")
    return result


def _latest_raw(
    archive: ParquetRawArchive,
    symbol: str,
    stream: RawStream,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    require_rows: bool = False,
) -> RawArchiveManifest | None:
    values = archive.manifests(symbol=symbol, stream=stream)
    if start is not None:
        values = tuple(item for item in values if item.requested_start == start)
    if end is not None:
        values = tuple(item for item in values if item.requested_end == end)
    if require_rows:
        values = tuple(item for item in values if item.row_count > 0)
    return None if not values else values[-1]


def _price_oi_analysis(candles, oi: Sequence[OpenInterestRecord]) -> dict[str, object]:
    candle_by_time = {item.open_time: item for item in candles}
    price_changes: list[float] = []
    oi_changes: list[float] = []
    states = {
        "price_up_oi_up": 0,
        "price_up_oi_down": 0,
        "price_down_oi_up": 0,
        "price_down_oi_down": 0,
    }
    prior_oi: OpenInterestRecord | None = None
    prior_close: float | None = None
    for record in oi:
        candle = candle_by_time.get(record.timestamp)
        if candle is None:
            continue
        if prior_oi is not None and prior_close is not None and prior_oi.open_interest > 0:
            price_change = candle.close / prior_close - 1.0
            oi_change = record.open_interest / prior_oi.open_interest - 1.0
            price_changes.append(price_change)
            oi_changes.append(oi_change)
            price_key = "up" if price_change >= 0 else "down"
            oi_key = "up" if oi_change >= 0 else "down"
            states[f"price_{price_key}_oi_{oi_key}"] += 1
        prior_oi = record
        prior_close = candle.close
    return {
        "paired_observations": len(price_changes),
        "price_return_vs_oi_change_pearson": _correlation(price_changes, oi_changes),
        "mean_15m_price_return": _mean(price_changes),
        "mean_15m_oi_change": _mean(oi_changes),
        "state_counts": states,
        "interpretation": "Descriptive concurrent association only; no causal or directional trading claim.",
    }


def _price_taker_analysis(candles, records: Sequence[TakerBuySellRecord]) -> dict[str, object]:
    candle_by_time = {item.open_time: item for item in candles}
    returns: list[float] = []
    imbalances: list[float] = []
    for record in records:
        candle = candle_by_time.get(record.timestamp)
        if candle is None or record.imbalance is None:
            continue
        returns.append(candle.close / candle.open - 1.0)
        imbalances.append(record.imbalance)
    return {
        "paired_observations": len(returns),
        "same_bar_return_vs_taker_imbalance_pearson": _correlation(returns, imbalances),
        "mean_taker_imbalance": _mean(imbalances),
        "buy_dominant_bars": sum(value > 0 for value in imbalances),
        "sell_dominant_bars": sum(value < 0 for value in imbalances),
        "interpretation": "Post-hoc same-bar description; it is not a decision-time signal test.",
    }


def _funding_oi_analysis(
    funding: Sequence[FundingRateRecord], oi: Sequence[OpenInterestRecord]
) -> dict[str, object]:
    rates: list[float] = []
    changes: list[float] = []
    cursor = 1
    for event in funding:
        while cursor < len(oi) and oi[cursor].timestamp <= event.funding_time:
            cursor += 1
        index = cursor - 1
        if index < 1 or oi[index - 1].open_interest <= 0:
            continue
        rates.append(event.funding_rate)
        changes.append(oi[index].open_interest / oi[index - 1].open_interest - 1.0)
    return {
        "funding_events": len(funding),
        "paired_observations": len(rates),
        "mean_realized_funding_rate": _mean(item.funding_rate for item in funding),
        "positive_funding_events": sum(item.funding_rate > 0 for item in funding),
        "negative_funding_events": sum(item.funding_rate < 0 for item in funding),
        "funding_rate_vs_latest_oi_change_pearson": _correlation(rates, changes),
        "decision_time_warning": "Realized funding is accounting outcome data and was not exposed before funding_time.",
    }


def _positioning_analysis(records: Sequence[PositioningRatioRecord]) -> dict[str, object]:
    ratios = [item.long_short_ratio for item in records]
    return {
        "observations": len(records),
        "mean_global_long_short_ratio": _mean(ratios),
        "minimum_global_long_short_ratio": min(ratios) if ratios else None,
        "maximum_global_long_short_ratio": max(ratios) if ratios else None,
        "last_global_long_short_ratio": ratios[-1] if ratios else None,
        "long_ratio_above_one_count": sum(value > 1 for value in ratios),
        "short_ratio_above_one_count": sum(value < 1 for value in ratios),
        "warning": "Crowding is context: high long is not automatically SHORT and high short is not automatically LONG.",
        "top_trader_account_ratio": "UNAVAILABLE_PUBLIC_ONLY_X_MBX_APIKEY_REQUIRED",
        "top_trader_position_ratio": "UNAVAILABLE_PUBLIC_ONLY_X_MBX_APIKEY_REQUIRED",
    }


def _cvd_analysis(archive: ParquetRawArchive, manifest: RawArchiveManifest) -> dict[str, object]:
    raw = archive.replay(manifest)
    records = tuple(
        parse_binance_aggregate_trade(
            event.payload,
            received_time=event.received_time,
            stored_time=event.stored_time,
            symbol=event.symbol,
            dataset_id=manifest.dataset_id,
            dataset_version=manifest.dataset_version,
            point_in_time_available_at=event.point_in_time_available_at,
        )
        for event in raw
    )
    bars = aggregate_trade_flow(records, "1m", rolling_window_bars=5)
    minute_returns: list[float] = []
    deltas: list[float] = []
    for bar in bars:
        trades = [
            item for item in records if bar.start_time <= item.trade_time < bar.end_time
        ]
        if len(trades) >= 2:
            minute_returns.append(trades[-1].price / trades[0].price - 1.0)
            deltas.append(bar.delta_notional)
    buy = sum(item.notional for item in records if item.signed_notional > 0)
    sell = sum(item.notional for item in records if item.signed_notional < 0)
    return {
        "dataset_id": manifest.dataset_id,
        "dataset_version": manifest.dataset_version,
        "fingerprint": manifest.fingerprint,
        "start": manifest.requested_start,
        "end": manifest.requested_end,
        "aggregate_trade_count": len(records),
        "one_minute_bar_count": len(bars),
        "aggressive_buy_notional": buy,
        "aggressive_sell_notional": sell,
        "ending_continuous_cvd_notional": (
            None if not bars else bars[-1].continuous_cvd_notional
        ),
        "one_minute_return_vs_delta_notional_pearson": _correlation(
            minute_returns, deltas
        ),
        "scope_warning": "Five-minute recent sample only; not evidence of stable expectancy.",
    }


def _order_book_analysis(
    archive: ParquetRawArchive, manifest: RawArchiveManifest
) -> dict[str, object]:
    raw = archive.replay(manifest)
    event = raw[-1]
    snapshot = parse_binance_depth_snapshot(
        event.payload,
        symbol=event.symbol,
        received_time=event.received_time,
        stored_time=event.stored_time,
        dataset_id=manifest.dataset_id,
        dataset_version=manifest.dataset_version,
    )
    book = LocalOrderBook(event.symbol)
    result = book.apply_snapshot(snapshot)
    features = calculate_order_book_features(
        book.current_book(), as_of=event.received_time, stale_after_seconds=2.0
    )
    return {
        "dataset_id": manifest.dataset_id,
        "fingerprint": manifest.fingerprint,
        "observed_at": features.observed_at,
        "sync_state": result.state.value,
        "best_bid": features.best_bid,
        "best_ask": features.best_ask,
        "spread_bps": features.spread_bps,
        "microprice": features.microprice,
        "obi_20": features.obi_20,
        "bid_depth_20": features.bid_depth_20,
        "ask_depth_20": features.ask_depth_20,
        "scope_warning": "One snapshot is descriptive only; spoofing/hidden intent is not inferred.",
    }


def _observations_for_row(
    *,
    at: datetime,
    oi: OpenInterestRecord,
    previous_oi: OpenInterestRecord | None,
    taker: TakerBuySellRecord | None,
    positioning: PositioningRatioRecord | None,
    funding: FundingRateRecord | None,
    basis,
    oi_dataset_id: str,
    taker_dataset_id: str,
    positioning_dataset_id: str,
    funding_dataset_id: str,
    basis_dataset_id: str,
) -> list[FeatureObservation]:
    observations = [
        FeatureObservation(
            "open_interest",
            oi.open_interest_value if oi.open_interest_value is not None else oi.open_interest,
            oi.timestamp,
            oi.metadata.point_in_time_available_at,
            oi_dataset_id,
            source=oi.metadata.source,
        )
    ]
    if previous_oi is not None and previous_oi.open_interest > 0:
        observations.append(
            FeatureObservation(
                "oi_change",
                oi.open_interest / previous_oi.open_interest - 1.0,
                oi.timestamp,
                oi.metadata.point_in_time_available_at,
                oi_dataset_id,
                source=oi.metadata.source,
            )
        )
    if taker is not None:
        observations.extend(
            (
                FeatureObservation(
                    "taker_ratio",
                    taker.buy_sell_ratio,
                    taker.timestamp,
                    taker.metadata.point_in_time_available_at,
                    taker_dataset_id,
                    source=taker.metadata.source,
                ),
                FeatureObservation(
                    "taker_delta",
                    taker.imbalance,
                    taker.timestamp,
                    taker.metadata.point_in_time_available_at,
                    taker_dataset_id,
                    source=taker.metadata.source,
                ),
            )
        )
    if positioning is not None:
        observations.append(
            FeatureObservation(
                "global_ls_ratio",
                positioning.long_short_ratio,
                positioning.timestamp,
                positioning.metadata.point_in_time_available_at,
                positioning_dataset_id,
                source=positioning.metadata.source,
            )
        )
    if funding is not None:
        observations.append(
            FeatureObservation(
                "funding",
                funding.funding_rate,
                funding.funding_time,
                funding.funding_time,
                funding_dataset_id,
                source=funding.source,
            )
        )
    if basis is not None:
        observations.append(
            FeatureObservation(
                "basis",
                basis.basis_pct,
                basis.timestamp,
                basis.timestamp,
                basis_dataset_id,
                source=basis.source,
            )
        )
    return observations


def _build_feature_rows(
    feature_store: SQLiteDerivativesFeatureStore,
    *,
    symbol: str,
    oi_result: ArchiveResult,
    taker_result: ArchiveResult,
    positioning_result: ArchiveResult,
    funding_dataset,
    basis_records,
    basis_dataset_id: str,
) -> dict[str, object]:
    oi = tuple(item for item in oi_result.records if isinstance(item, OpenInterestRecord))
    taker = tuple(item for item in taker_result.records if isinstance(item, TakerBuySellRecord))
    positioning = tuple(
        item for item in positioning_result.records if isinstance(item, PositioningRatioRecord)
    )
    funding = tuple(funding_dataset.records)
    taker_index = positioning_index = funding_index = basis_index = 0
    latest_taker = latest_positioning = latest_funding = latest_basis = None
    rows = []
    for index, current_oi in enumerate(oi):
        at = current_oi.metadata.point_in_time_available_at
        while taker_index < len(taker) and taker[taker_index].metadata.point_in_time_available_at <= at:
            latest_taker = taker[taker_index]
            taker_index += 1
        while positioning_index < len(positioning) and positioning[positioning_index].metadata.point_in_time_available_at <= at:
            latest_positioning = positioning[positioning_index]
            positioning_index += 1
        while funding_index < len(funding) and funding[funding_index].funding_time <= at:
            latest_funding = funding[funding_index]
            funding_index += 1
        while basis_index < len(basis_records) and basis_records[basis_index].timestamp <= at:
            latest_basis = basis_records[basis_index]
            basis_index += 1
        observations = _observations_for_row(
            at=at,
            oi=current_oi,
            previous_oi=None if index == 0 else oi[index - 1],
            taker=latest_taker,
            positioning=latest_positioning,
            funding=latest_funding,
            basis=latest_basis,
            oi_dataset_id=oi_result.run.dataset_id,
            taker_dataset_id=taker_result.run.dataset_id,
            positioning_dataset_id=positioning_result.run.dataset_id,
            funding_dataset_id=funding_dataset.metadata.dataset_id,
            basis_dataset_id=basis_dataset_id,
        )
        snapshot = build_derivatives_snapshot(
            symbol,
            at,
            observations,
            freshness_limits={
                "open_interest": timedelta(minutes=30),
                "oi_change": timedelta(minutes=30),
                "taker_ratio": timedelta(minutes=30),
                "taker_delta": timedelta(minutes=30),
                "global_ls_ratio": timedelta(minutes=30),
                "funding": timedelta(hours=9),
                "basis": timedelta(minutes=30),
            },
        )
        row = DerivativesFeatureRow.from_snapshot(snapshot)
        rows.append(feature_store.save(row))
    stored = feature_store.rows(symbol=symbol, start=START, end=END)
    return {
        "row_count": len(stored),
        "new_rows_written": sum(bool(item) for item in rows),
        "fingerprint": feature_dataset_fingerprint(stored),
        "minimum_coverage_score": min((item.coverage_score for item in stored), default=0.0),
        "mean_coverage_score": _mean(item.coverage_score for item in stored),
        "maximum_coverage_score": max((item.coverage_score for item in stored), default=0.0),
    }


def run_phase4b_research(root: Path) -> dict[str, object]:
    paths = Phase4BResearchPaths.under(root)
    low_store = DerivativesArchiveStore(paths.intelligence_db)
    raw_archive = ParquetRawArchive(paths.raw_root)
    derivatives = DerivativesHistoricalDataService(paths.derivatives_db)
    feature_store = SQLiteDerivativesFeatureStore(paths.feature_db)
    created_at = datetime.now(timezone.utc)
    created_at = created_at.replace(
        microsecond=(created_at.microsecond // 1_000) * 1_000
    )
    report: dict[str, object] = {
        "phase": "PHASE_4B_DERIVATIVES_INTELLIGENCE",
        "research_version": PHASE4B_RESEARCH_VERSION,
        "created_at": created_at,
        "research_only": True,
        "models_retrained": False,
        "trading_enabled": False,
        "evaluation_label": "RECENT_SOURCE_LIMITED_DESCRIPTIVE_RESEARCH",
        "period": {"start": START, "end": END, "timeframe": TIMEFRAME},
        "aggregate_trade_period": {"start": AGG_START, "end": AGG_END},
        "alfred_derivatives_archive_start": raw_archive.archive_start,
        "sources": {
            "open_interest": "/futures/data/openInterestHist (latest one month)",
            "taker_flow": "/futures/data/takerlongshortRatio (latest 30 days)",
            "global_positioning": "/futures/data/globalLongShortAccountRatio (latest 30 days)",
            "aggregate_trades": "/fapi/v1/aggTrades (latest 48 hours)",
            "depth_snapshot": "/fapi/v1/depth",
            "depth_diff": "wss://fstream.binance.com/public/ws/{symbol}@depth@100ms",
            "liquidations": "wss://fstream.binance.com/market/ws/{symbol}@forceOrder",
            "perpetual_candles": "/fapi/v1/klines",
            "index_candles": "/fapi/v1/indexPriceKlines",
            "funding": "/fapi/v1/fundingRate",
        },
        "symbols": {},
        "limitations": [
            "Open-interest history is source-limited to the latest one month.",
            "Taker and global positioning histories are source-limited to the latest 30 days.",
            "Aggregate-trade REST history is source-limited to the latest 48 hours; this report uses five minutes.",
            "Binance top-trader account and position ratios currently require X-MBX-APIKEY and are unavailable in public-only ALFRED.",
            "No public historical order-book reconstruction exists; durable coverage begins with ALFRED's archive.",
            "forceOrder is a latest-per-symbol 1000ms snapshot, not a complete liquidation tape, and no event was observed in the short verification window.",
            "Correlations are descriptive, sample-specific and non-causal; no strategy threshold was tuned.",
            "Phase 3 Entry/Exit models were not retrained and do not consume derivatives-features-v1.",
        ],
    }

    for symbol in SYMBOLS:
        oi_result = _latest_low_frequency(low_store, symbol, ArchiveStream.OPEN_INTEREST_HISTORY)
        taker_result = _latest_low_frequency(low_store, symbol, ArchiveStream.TAKER_BUY_SELL)
        positioning_result = _latest_low_frequency(low_store, symbol, ArchiveStream.GLOBAL_ACCOUNT_RATIO)
        oi = tuple(item for item in oi_result.records if isinstance(item, OpenInterestRecord))
        taker = tuple(item for item in taker_result.records if isinstance(item, TakerBuySellRecord))
        positioning = tuple(
            item for item in positioning_result.records if isinstance(item, PositioningRatioRecord)
        )
        bundle = derivatives.get_bundle(symbol, TIMEFRAME, START, END)
        funding_dataset = derivatives.get_funding_rate_dataset(symbol, START, END)
        basis = build_basis_records(
            bundle.perpetual_candles, bundle.index_price_candles, require_complete=True
        )
        index_metadata = next(
            item for item in bundle.datasets if item.kind.value == "INDEX_PRICE_CANDLES"
        )
        perpetual_metadata = next(
            item for item in bundle.datasets if item.kind.value == "PERPETUAL_CANDLES"
        )
        basis_dataset_id = f"basis-{perpetual_metadata.dataset_id}-{index_metadata.dataset_id}"
        agg_manifest = _latest_raw(
            raw_archive,
            symbol,
            RawStream.AGGREGATE_TRADE,
            start=AGG_START,
            end=AGG_END,
            require_rows=True,
        )
        depth_manifest = _latest_raw(
            raw_archive, symbol, RawStream.DEPTH_SNAPSHOT, require_rows=True
        )
        if agg_manifest is None or depth_manifest is None:
            raise RuntimeError(f"Required recent raw archives are missing for {symbol}.")
        raw_health = {
            stream.value: asdict(raw_archive.health(symbol=symbol, stream=stream))
            for stream in (
                RawStream.AGGREGATE_TRADE,
                RawStream.FORCE_ORDER,
                RawStream.DEPTH_SNAPSHOT,
                RawStream.DEPTH_DIFF,
            )
        }
        report["symbols"][symbol] = {  # type: ignore[index]
            "datasets": {
                "open_interest": asdict(oi_result.run),
                "taker": asdict(taker_result.run),
                "global_positioning": asdict(positioning_result.run),
                "perpetual_candles": asdict(perpetual_metadata),
                "index_candles": asdict(index_metadata),
                "funding": asdict(funding_dataset.metadata),
                "aggregate_trades": asdict(agg_manifest),
                "depth_snapshot": asdict(depth_manifest),
            },
            "coverage": {
                "open_interest": _coverage(oi, START, END),
                "taker": _coverage(taker, START, END),
                "global_positioning": _coverage(positioning, START, END),
                "perpetual_candles": _coverage(bundle.perpetual_candles, START, END),
            },
            "price_vs_open_interest": _price_oi_analysis(bundle.perpetual_candles, oi),
            "price_vs_taker_flow": _price_taker_analysis(bundle.perpetual_candles, taker),
            "funding_vs_open_interest": _funding_oi_analysis(bundle.funding_rates, oi),
            "positioning": _positioning_analysis(positioning),
            "basis": {
                "observations": len(basis),
                "mean_basis_pct": _mean(item.basis_pct for item in basis),
                "minimum_basis_pct": min((item.basis_pct for item in basis), default=None),
                "maximum_basis_pct": max((item.basis_pct for item in basis), default=None),
            },
            "cvd": _cvd_analysis(raw_archive, agg_manifest),
            "order_book_snapshot": _order_book_analysis(raw_archive, depth_manifest),
            "liquidations": {
                "observed_events": raw_health[RawStream.FORCE_ORDER.value]["row_count"],
                "status": "SOURCE_LIMITED_SHORT_WINDOW_NO_EVENT_OBSERVED",
                "not_interpreted_as_zero": True,
            },
            "raw_archive_health": raw_health,
            "feature_store": _build_feature_rows(
                feature_store,
                symbol=symbol,
                oi_result=oi_result,
                taker_result=taker_result,
                positioning_result=positioning_result,
                funding_dataset=funding_dataset,
                basis_records=basis,
                basis_dataset_id=basis_dataset_id,
            ),
        }

    all_feature_rows = feature_store.rows(start=START, end=END)
    report["feature_store"] = {
        "path": paths.feature_db,
        "row_count": len(all_feature_rows),
        "feature_version": "derivatives-features-v1",
        "schema_version": "derivatives-feature-row-v1",
        "fingerprint": feature_dataset_fingerprint(all_feature_rows),
    }
    canonical_without_fingerprint = json.dumps(
        report,
        default=_json_default,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    report["content_fingerprint"] = hashlib.sha256(canonical_without_fingerprint).hexdigest()
    paths.output_file.parent.mkdir(parents=True, exist_ok=True)
    paths.output_file.write_text(
        json.dumps(
            report,
            default=_json_default,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    report["output_file"] = paths.output_file
    report["artifact_sha256"] = hashlib.sha256(paths.output_file.read_bytes()).hexdigest()
    return report


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    report = run_phase4b_research(root)
    print(
        json.dumps(
            {
                "output_file": report["output_file"],
                "artifact_sha256": report["artifact_sha256"],
                "content_fingerprint": report["content_fingerprint"],
                "feature_store": report["feature_store"],
            },
            default=_json_default,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - research CLI
    raise SystemExit(main())


__all__ = [
    "AGG_END",
    "AGG_START",
    "END",
    "PHASE4B_RESEARCH_VERSION",
    "START",
    "SYMBOLS",
    "TIMEFRAME",
    "Phase4BResearchPaths",
    "run_phase4b_research",
]
