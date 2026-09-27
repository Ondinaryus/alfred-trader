"""Incremental current-data refresh for Phase 8 research consumers.

This module appends current public candles to the existing cache and derives
new feature rows from immutable Phase 4 low-frequency archive runs. It never
rewrites frozen artifacts, raw Parquet, or unresolved collector gaps.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alfred_trader.derivatives.archive import ArchiveStream, DerivativesArchiveStore
from alfred_trader.derivatives.feature_store import SQLiteDerivativesFeatureStore
from alfred_trader.derivatives.positioning import (
    OpenInterestRecord, PositioningRatioRecord, TakerBuySellRecord,
)
from alfred_trader.derivatives.orderbook import LocalOrderBook, calculate_order_book_features, parse_binance_depth_snapshot
from alfred_trader.derivatives.raw_archive import ParquetRawArchive, RawStream
from alfred_trader.derivatives.snapshot import FeatureObservation, build_derivatives_snapshot
from alfred_trader.derivatives.trade_flow import parse_binance_aggregate_trade
from alfred_trader.derivatives.models import DatasetKind, FundingRateRecord
from alfred_trader.derivatives.storage import SQLiteDerivativesStore
from alfred_trader.historical import BinanceHistoricalClient, HistoricalDataService

from .contracts import utc

UTC = timezone.utc
FEATURE_DATASET_VERSION = "derivatives-intelligence-raw-v2"


@dataclass(frozen=True)
class MarketRefreshResult:
    symbols: tuple[str, ...]
    candles_inserted: int
    newest_timestamp: datetime | None
    source: str


@dataclass(frozen=True)
class DerivativesRefreshResult:
    symbols: tuple[str, ...]
    rows_inserted: int
    rows_considered: int
    newest_timestamp: datetime | None
    coverage_by_symbol: dict[str, float]
    source: str


@dataclass(frozen=True)
class CurrentRefreshResult:
    market: MarketRefreshResult
    derivatives: DerivativesRefreshResult
    as_of: datetime


def _floor_15m(value: datetime) -> datetime:
    point = utc(value, "as_of")
    return point.replace(minute=(point.minute // 15) * 15, second=0, microsecond=0)


def refresh_market_candles(
    *,
    as_of: datetime,
    path: str | Path = "data/alfred_historical.sqlite3",
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
    timeframe: str = "15m",
    lookback: timedelta = timedelta(days=3),
    client: Any | None = None,
) -> MarketRefreshResult:
    """Fetch only a bounded recent range through the existing public client."""
    point = utc(as_of, "as_of")
    end = _floor_15m(point)
    start = end - lookback
    service = HistoricalDataService(path, client=client or BinanceHistoricalClient())
    inserted_before = service.store.count_rows() if hasattr(service.store, "count_rows") else None
    newest: list[datetime] = []
    for symbol in symbols:
        candles = service.get_candles(symbol, timeframe, start, end)
        newest.extend(item.close_time for item in candles if item.close_time <= point)
    inserted_after = service.store.count_rows() if hasattr(service.store, "count_rows") else None
    inserted = 0 if inserted_before is None or inserted_after is None else inserted_after - inserted_before
    return MarketRefreshResult(tuple(symbols), inserted, max(newest, default=None), service.client.source)


def _latest_archive(archive: DerivativesArchiveStore, symbol: str, stream: ArchiveStream):
    return archive.latest(symbol=symbol, stream=stream)


def _build_incremental_rows(
    *,
    symbol: str,
    archive: DerivativesArchiveStore,
    destination: SQLiteDerivativesFeatureStore,
) -> tuple[int, int, datetime | None, float]:
    oi_result = _latest_archive(archive, symbol, ArchiveStream.OPEN_INTEREST_HISTORY)
    taker_result = _latest_archive(archive, symbol, ArchiveStream.TAKER_BUY_SELL)
    positioning_result = _latest_archive(archive, symbol, ArchiveStream.GLOBAL_ACCOUNT_RATIO)
    if oi_result is None:
        return 0, 0, None, 0.0
    oi = tuple(sorted((item for item in oi_result.records if isinstance(item, OpenInterestRecord)), key=lambda item: item.timestamp))
    taker = tuple(sorted((item for item in (taker_result.records if taker_result else ()) if isinstance(item, TakerBuySellRecord)), key=lambda item: item.timestamp))
    positioning = tuple(sorted((item for item in (positioning_result.records if positioning_result else ()) if isinstance(item, PositioningRatioRecord)), key=lambda item: item.timestamp))
    prior = destination.rows(symbol=symbol)
    last_timestamp = prior[-1].timestamp if prior else None
    selected = [item for item in oi if last_timestamp is None or item.timestamp > last_timestamp]
    if not selected:
        latest = destination.as_of(symbol, max((item.timestamp for item in oi), default=datetime.min.replace(tzinfo=UTC)))
        return 0, 0, None if latest is None else latest.timestamp, 0.0 if latest is None else latest.coverage_score
    first_index = max(0, oi.index(selected[0]) - 1)
    working = oi[first_index:]
    latest_taker = latest_positioning = None
    taker_index = positioning_index = 0
    rows_inserted = rows_considered = 0
    latest_row = None
    for index, current in enumerate(working):
        at = current.metadata.point_in_time_available_at
        while taker_index < len(taker) and taker[taker_index].metadata.point_in_time_available_at <= at:
            latest_taker = taker[taker_index]
            taker_index += 1
        while positioning_index < len(positioning) and positioning[positioning_index].metadata.point_in_time_available_at <= at:
            latest_positioning = positioning[positioning_index]
            positioning_index += 1
        observations = [FeatureObservation(
            "open_interest", current.open_interest_value if current.open_interest_value is not None else current.open_interest,
            current.timestamp, current.metadata.point_in_time_available_at, oi_result.run.dataset_id,
            source=current.metadata.source,
        )]
        previous = working[index - 1] if index else None
        if previous is not None and previous.open_interest > 0:
            observations.append(FeatureObservation(
                "oi_change", current.open_interest / previous.open_interest - 1,
                current.timestamp, current.metadata.point_in_time_available_at, oi_result.run.dataset_id,
                source=current.metadata.source,
            ))
        if latest_taker is not None:
            observations.extend((
                FeatureObservation("taker_ratio", latest_taker.buy_sell_ratio, latest_taker.timestamp,
                                   latest_taker.metadata.point_in_time_available_at, taker_result.run.dataset_id,
                                   source=latest_taker.metadata.source),
                FeatureObservation("taker_delta", latest_taker.imbalance, latest_taker.timestamp,
                                   latest_taker.metadata.point_in_time_available_at, taker_result.run.dataset_id,
                                   source=latest_taker.metadata.source),
            ))
        if latest_positioning is not None:
            observations.append(FeatureObservation(
                "global_ls_ratio", latest_positioning.long_short_ratio, latest_positioning.timestamp,
                latest_positioning.metadata.point_in_time_available_at, positioning_result.run.dataset_id,
                source=latest_positioning.metadata.source,
            ))
        snapshot = build_derivatives_snapshot(
            symbol, at, observations,
            freshness_limits={
                "open_interest": timedelta(minutes=30), "oi_change": timedelta(minutes=30),
                "taker_ratio": timedelta(minutes=30), "taker_delta": timedelta(minutes=30),
                "global_ls_ratio": timedelta(minutes=30), "funding": timedelta(hours=9),
                "basis": timedelta(minutes=30),
            },
        )
        row = __import__("alfred_trader.derivatives.feature_store", fromlist=["DerivativesFeatureRow"]).DerivativesFeatureRow.from_snapshot(snapshot)
        rows_considered += 1
        rows_inserted += int(destination.save(row))
        latest_row = row
    return rows_inserted, rows_considered, None if latest_row is None else latest_row.timestamp, 0.0 if latest_row is None else latest_row.coverage_score


def _raw_events(raw: ParquetRawArchive, symbol: str, stream: RawStream, *, as_of: datetime):
    """Read recent valid partitions without rebuilding or mutating the index."""
    events = []
    manifests = raw.manifests(symbol=symbol, stream=stream)
    for manifest in manifests[-8:]:
        events.extend(item for item in raw.replay(manifest) if item.point_in_time_available_at <= as_of)
    unique = {(item.event_time, item.sequence, item.stored_time): item for item in events}
    return tuple(sorted(unique.values(), key=lambda item: (item.event_time, item.stored_time)))


def _build_raw_current_row(
    *, symbol: str, as_of: datetime, raw: ParquetRawArchive, archive: DerivativesArchiveStore,
    funding_store: SQLiteDerivativesStore | None,
    destination: SQLiteDerivativesFeatureStore,
) -> tuple[int, int, datetime | None, float]:
    aggregate_events = _raw_events(raw, symbol, RawStream.AGGREGATE_TRADE, as_of=as_of)
    depth_events = _raw_events(raw, symbol, RawStream.DEPTH_SNAPSHOT, as_of=as_of)
    if not aggregate_events and not depth_events:
        return 0, 0, None, 0.0
    observations: list[FeatureObservation] = []
    latest_times = []
    if aggregate_events:
        parsed = []
        for event in aggregate_events[-1_000:]:
            try:
                parsed.append(parse_binance_aggregate_trade(
                    event.payload, received_time=event.received_time, stored_time=event.stored_time,
                    symbol=symbol, dataset_id=f"raw:{event.stream.value}:{symbol}",
                    dataset_version=event.schema_version,
                    point_in_time_available_at=event.point_in_time_available_at,
                ))
            except (TypeError, ValueError, KeyError):
                continue
        if parsed:
            latest = parsed[-1]
            midpoint = max(1, len(parsed) // 2)
            current_cvd = sum(item.signed_notional for item in parsed)
            prior_cvd = sum(item.signed_notional for item in parsed[:midpoint])
            current_part = parsed[midpoint:]
            current_delta = sum(item.signed_notional for item in current_part) if current_part else None
            observations.extend((
                FeatureObservation("cvd", current_cvd, latest.trade_time, latest.metadata.point_in_time_available_at,
                                   f"raw:AGGREGATE_TRADE:{symbol}", source=latest.metadata.source),
                FeatureObservation("cvd_change", None if current_delta is None else current_delta - prior_cvd,
                                   latest.trade_time, latest.metadata.point_in_time_available_at,
                                   f"raw:AGGREGATE_TRADE:{symbol}", source=latest.metadata.source),
            ))
            # The derived row timestamp is the latest point-in-time
            # availability clock, not merely the exchange event time.
            latest_times.append(latest.metadata.point_in_time_available_at)
    if depth_events:
        event = depth_events[-1]
        try:
            snapshot = parse_binance_depth_snapshot(
                event.payload, symbol=symbol, received_time=event.received_time,
                stored_time=event.stored_time, dataset_id=f"raw:DEPTH_SNAPSHOT:{symbol}",
                dataset_version=event.schema_version,
            )
            book = LocalOrderBook(symbol)
            book.apply_snapshot(snapshot)
            features = book.features(as_of=as_of, stale_after_seconds=10_000)
            observations.extend((
                FeatureObservation("book_imbalance", features.obi_20, features.observed_at,
                                   event.point_in_time_available_at, f"raw:DEPTH_SNAPSHOT:{symbol}", source=event.source),
                FeatureObservation("spread_bps", features.spread_bps, features.observed_at,
                                   event.point_in_time_available_at, f"raw:DEPTH_SNAPSHOT:{symbol}", source=event.source),
                FeatureObservation("bid_liquidity", features.bid_depth_20, features.observed_at,
                                   event.point_in_time_available_at, f"raw:DEPTH_SNAPSHOT:{symbol}", source=event.source),
                FeatureObservation("ask_liquidity", features.ask_depth_20, features.observed_at,
                                   event.point_in_time_available_at, f"raw:DEPTH_SNAPSHOT:{symbol}", source=event.source),
            ))
            latest_times.append(event.point_in_time_available_at)
        except (TypeError, ValueError, KeyError, RuntimeError):
            pass
    if not observations or not latest_times:
        return 0, 0, None, 0.0
    # Carry the newest low-frequency archive observations into the same current
    # row. Their own freshness limits decide whether they remain available;
    # absent streams are intentionally left UNKNOWN.
    oi_result = _latest_archive(archive, symbol, ArchiveStream.OPEN_INTEREST_HISTORY)
    if oi_result is not None:
        oi_records = tuple(sorted((item for item in oi_result.records if isinstance(item, OpenInterestRecord)), key=lambda item: item.timestamp))
        if oi_records:
            oi = oi_records[-1]
            observations.append(FeatureObservation("open_interest", oi.open_interest_value if oi.open_interest_value is not None else oi.open_interest,
                                                   oi.timestamp, oi.metadata.point_in_time_available_at, oi_result.run.dataset_id, source=oi.metadata.source))
            if len(oi_records) > 1 and oi_records[-2].open_interest > 0:
                observations.append(FeatureObservation("oi_change", oi.open_interest / oi_records[-2].open_interest - 1,
                                                       oi.timestamp, oi.metadata.point_in_time_available_at, oi_result.run.dataset_id, source=oi.metadata.source))
    taker_result = _latest_archive(archive, symbol, ArchiveStream.TAKER_BUY_SELL)
    if taker_result is not None:
        taker_records = tuple(sorted((item for item in taker_result.records if isinstance(item, TakerBuySellRecord)), key=lambda item: item.timestamp))
        if taker_records:
            taker = taker_records[-1]
            observations.extend((FeatureObservation("taker_ratio", taker.buy_sell_ratio, taker.timestamp, taker.metadata.point_in_time_available_at, taker_result.run.dataset_id, source=taker.metadata.source),
                                 FeatureObservation("taker_delta", taker.imbalance, taker.timestamp, taker.metadata.point_in_time_available_at, taker_result.run.dataset_id, source=taker.metadata.source)))
    positioning_result = _latest_archive(archive, symbol, ArchiveStream.GLOBAL_ACCOUNT_RATIO)
    if positioning_result is not None:
        position_records = tuple(sorted((item for item in positioning_result.records if isinstance(item, PositioningRatioRecord)), key=lambda item: item.timestamp))
        if position_records:
            position = position_records[-1]
            observations.append(FeatureObservation("global_ls_ratio", position.long_short_ratio, position.timestamp, position.metadata.point_in_time_available_at, positioning_result.run.dataset_id, source=position.metadata.source))
    if funding_store is not None:
        funding_metadata = [item for item in funding_store.list_metadata(kind=DatasetKind.FUNDING_RATES) if item.symbol == symbol]
        if funding_metadata:
            funding_dataset = funding_store.load_dataset(funding_metadata[-1].dataset_id, funding_metadata[-1].dataset_version)
            funding_records = tuple(item for item in funding_dataset.records if isinstance(item, FundingRateRecord) and item.retrieved_at <= as_of)
            if funding_records:
                funding = funding_records[-1]
                observations.append(FeatureObservation("funding", funding.funding_rate, funding.funding_time,
                                                       funding.retrieved_at, funding_dataset.metadata.dataset_id,
                                                       source=funding.source))
                latest_times.append(funding.retrieved_at)
    timestamp = max(latest_times)
    snapshot = build_derivatives_snapshot(
        symbol, timestamp, observations,
        freshness_limits={
            "cvd": timedelta(minutes=30), "cvd_change": timedelta(minutes=30),
            "book_imbalance": timedelta(minutes=10), "spread_bps": timedelta(minutes=10),
            "bid_liquidity": timedelta(minutes=10), "ask_liquidity": timedelta(minutes=10),
            "open_interest": timedelta(minutes=30), "oi_change": timedelta(minutes=30),
            "taker_ratio": timedelta(minutes=30), "taker_delta": timedelta(minutes=30),
            "global_ls_ratio": timedelta(minutes=30), "funding": timedelta(hours=9),
            "basis": timedelta(minutes=30),
        },
    )
    from alfred_trader.derivatives.feature_store import DerivativesFeatureRow
    row = DerivativesFeatureRow.from_snapshot(snapshot)
    # Derived evidence is append-only.  A refresh may see the same raw
    # partition again; never attempt to rewrite an existing identity if its
    # content has changed because a newly arriving source was observed at the
    # same availability instant.
    existing_rows = destination.rows(symbol=symbol)
    if existing_rows and row.timestamp <= existing_rows[-1].timestamp:
        latest = existing_rows[-1]
        return 0, 1, latest.timestamp, latest.coverage_score
    return int(destination.save(row)), 1, row.timestamp, row.coverage_score


def refresh_derivatives_features(
    *,
    as_of: datetime,
    archive_path: str | Path = "data/alfred_derivatives_intelligence.sqlite3",
    feature_path: str | Path = "data/alfred_derivatives_features.sqlite3",
    funding_path: str | Path = "data/alfred_derivatives.sqlite3",
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
) -> DerivativesRefreshResult:
    """Derive only feature rows newer than each symbol's feature high-water mark."""
    utc(as_of, "as_of")
    archive = DerivativesArchiveStore(archive_path)
    destination = SQLiteDerivativesFeatureStore(feature_path)
    raw = ParquetRawArchive(Path(archive_path).parent / "derivatives_intelligence") if Path(archive_path).name == "alfred_derivatives_intelligence.sqlite3" else None
    funding_store = SQLiteDerivativesStore(funding_path) if Path(funding_path).exists() else None
    inserted = considered = 0
    newest: list[datetime] = []
    coverage: dict[str, float] = {}
    for symbol in symbols:
        new_rows, rows, timestamp, score = _build_incremental_rows(symbol=symbol, archive=archive, destination=destination)
        inserted += new_rows
        considered += rows
        if timestamp is not None:
            newest.append(timestamp)
            coverage[symbol] = score
        if raw is not None:
            raw_inserted, raw_rows, raw_timestamp, raw_score = _build_raw_current_row(
                symbol=symbol, as_of=utc(as_of, "as_of"), raw=raw, archive=archive, funding_store=funding_store, destination=destination,
            )
            inserted += raw_inserted
            considered += raw_rows
            if raw_timestamp is not None:
                newest.append(raw_timestamp)
                coverage[symbol] = raw_score
    return DerivativesRefreshResult(tuple(symbols), inserted, considered, max(newest, default=None), coverage, "Phase 4 live low-frequency archive")


def refresh_current_inputs(
    *,
    as_of: datetime | None = None,
    historical_path: str | Path = "data/alfred_historical.sqlite3",
    derivatives_archive_path: str | Path = "data/alfred_derivatives_intelligence.sqlite3",
    derivatives_feature_path: str | Path = "data/alfred_derivatives_features.sqlite3",
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT"),
    market_client: Any | None = None,
) -> CurrentRefreshResult:
    point = utc(as_of or datetime.now(UTC), "as_of")
    market = refresh_market_candles(as_of=point, path=historical_path, symbols=symbols, client=market_client)
    derivatives = refresh_derivatives_features(as_of=point, archive_path=derivatives_archive_path, feature_path=derivatives_feature_path, symbols=symbols)
    return CurrentRefreshResult(market, derivatives, point)
