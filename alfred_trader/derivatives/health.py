"""Fast archive-health and coverage reporting for the Phase 4C service."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .archive import ArchiveRunStatus, ArchiveStream, DerivativesArchiveStore
from .events import DataQualityStatus
from .models import BINANCE_USDTM_SOURCE, DatasetKind
from .operations import (
    ArchiveOperationsStore,
    DailyArchiveSummary,
    FeedHealth,
    RuntimeState,
    coverage_pct,
)
from .raw_archive import ParquetRawArchive, RawStream
from .storage import SQLiteDerivativesStore


SUPPORTED_HEALTH_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
PERIOD_SECONDS = {
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ArchiveStreamHealth:
    symbol: str
    source: str
    stream: str
    archive_start: datetime | None
    archive_end: datetime | None
    days_collected: float
    last_event: datetime | None
    expected_rows: int | None
    observed_rows: int
    coverage_pct: float | None
    freshness_seconds: float | None
    gap_count: int
    unresolved_gap_count: int
    largest_gap_seconds: float
    reconnect_count: int
    orderbook_resync_count: int
    status: FeedHealth
    reasons: tuple[str, ...]
    first_sequence: int | None = None
    last_sequence: int | None = None
    total_unresolved_gap_seconds: float = 0.0


@dataclass(frozen=True)
class SymbolArchiveHealth:
    symbol: str
    archive_start: datetime | None
    archive_end: datetime | None
    days_collected: float
    oi_coverage_pct: float | None
    taker_coverage_pct: float | None
    agg_trade_connected_pct: float | None
    liquidation_connected_pct: float | None
    orderbook_valid_pct: float | None
    unresolved_gaps: int
    last_update: datetime | None
    status: FeedHealth
    streams: tuple[ArchiveStreamHealth, ...]
    global_positioning_coverage_pct: float | None = None
    funding_coverage_pct: float | None = None


def _union_seconds(boundaries: Iterable[tuple[datetime, datetime]]) -> float:
    ordered = sorted((start, end) for start, end in boundaries if end > start)
    if not ordered:
        return 0.0
    total = 0.0
    current_start, current_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += (current_end - current_start).total_seconds()
            current_start, current_end = start, end
    return total + (current_end - current_start).total_seconds()


def _status(
    *,
    observed: int,
    coverage: float | None,
    freshness: float | None,
    unresolved: int,
    source_limited: bool,
    stale_after_seconds: float,
) -> tuple[FeedHealth, tuple[str, ...]]:
    reasons: list[str] = []
    if freshness is not None and freshness > stale_after_seconds:
        reasons.append("SOURCE_STALE")
        return FeedHealth.STALE, tuple(reasons)
    if observed == 0 and coverage is None:
        if source_limited:
            return FeedHealth.SOURCE_LIMITED, ("SOURCE_LIMITED",)
        return FeedHealth.UNAVAILABLE, ("NO_ARCHIVED_EVIDENCE",)
    if unresolved:
        reasons.append(f"{unresolved}_UNRESOLVED_GAPS")
    if coverage is not None and coverage < 95.0:
        reasons.append("COVERAGE_BELOW_95_PERCENT")
    if reasons:
        return FeedHealth.DEGRADED, tuple(reasons)
    return FeedHealth.HEALTHY, ()


class ArchiveHealthService:
    """Build indexed health views without replaying 90 days of raw Parquet."""

    def __init__(
        self,
        *,
        operations: ArchiveOperationsStore,
        low_frequency: DerivativesArchiveStore | None = None,
        raw_archive: ParquetRawArchive | None = None,
        historical_store: SQLiteDerivativesStore | None = None,
        clock=_utc_now,
        stale_after: timedelta = timedelta(minutes=30),
    ) -> None:
        self.operations = operations
        self.low_frequency = low_frequency
        self.raw_archive = raw_archive
        self.historical_store = historical_store
        self.clock = clock
        self.stale_after = stale_after

    def _phase4c_historical_metadata(self, kind: DatasetKind):
        """Return reference datasets retrieved by the permanent archive era.

        The Phase 4A store also contains older, intentionally discontinuous
        research-period datasets.  Mixing those into operational coverage
        would invent a multi-year archive start and understate current
        continuity. ``retrieved_at`` is immutable provenance, while the raw
        archive start is the permanent Phase 4C boundary.
        """

        if self.historical_store is None:
            return ()
        boundary = (
            None if self.raw_archive is None else self.raw_archive.archive_start
        )
        return tuple(
            value for value in self.historical_store.list_metadata(kind=kind)
            if boundary is None or value.retrieved_at >= boundary
        )

    def _low_frequency_health(
        self,
        symbol: str,
        stream: ArchiveStream,
        *,
        period: str,
    ) -> ArchiveStreamHealth:
        runs = () if self.low_frequency is None else tuple(
            run for run in self.low_frequency.runs()
            if run.symbol == symbol and run.stream is stream and run.period == period
        )
        successful = tuple(
            run for run in runs
            if run.status in {ArchiveRunStatus.COMPLETE, ArchiveRunStatus.SOURCE_LIMITED}
            and run.row_count > 0
        )
        start = min((run.requested_start for run in successful), default=None)
        end = max((run.requested_end for run in successful), default=None)
        observed_times: set[datetime] = set()
        if self.low_frequency is not None:
            for run in successful:
                for record in self.low_frequency.load(run.run_id).records:
                    observed_times.add(record.timestamp)
        expected = None
        coverage = None
        if start is not None and end is not None:
            expected = max(1, int((end - start).total_seconds() // PERIOD_SECONDS[period]))
            coverage = min(100.0, 100.0 * len(observed_times) / expected)
        last_event = max(observed_times, default=None)
        now = self.clock().astimezone(timezone.utc)
        freshness = None if last_event is None else max(0.0, (now - last_event).total_seconds())
        gaps = self.operations.gaps(symbol=symbol, stream=stream.value)
        unresolved = tuple(gap for gap in gaps if gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"})
        status, reasons = _status(
            observed=len(observed_times), coverage=coverage, freshness=freshness,
            unresolved=len(unresolved), source_limited=any(
                run.quality_status is DataQualityStatus.SOURCE_LIMITED for run in runs
            ), stale_after_seconds=self.stale_after.total_seconds(),
        )
        return ArchiveStreamHealth(
            symbol=symbol, source=BINANCE_USDTM_SOURCE, stream=stream.value,
            archive_start=start, archive_end=end,
            days_collected=0.0 if start is None or end is None else (end-start).total_seconds()/86400,
            last_event=last_event, expected_rows=expected, observed_rows=len(observed_times),
            coverage_pct=coverage, freshness_seconds=freshness, gap_count=len(gaps),
            unresolved_gap_count=len(unresolved),
            largest_gap_seconds=max((gap.duration_seconds for gap in gaps), default=0.0),
            reconnect_count=0, orderbook_resync_count=0, status=status, reasons=reasons,
            total_unresolved_gap_seconds=_union_seconds(
                (gap.start_time, gap.end_time) for gap in unresolved
            ),
        )

    def _funding_health(self, symbol: str) -> ArchiveStreamHealth:
        metadata = tuple(
            value for value in self._phase4c_historical_metadata(
                DatasetKind.FUNDING_RATES
            )
            if value.symbol == symbol
        )
        start = min((value.start_time for value in metadata), default=None)
        end = max((value.end_time for value in metadata), default=None)
        event_times: set[datetime] = set()
        if self.historical_store is not None:
            for value in metadata:
                dataset = self.historical_store.load_dataset(
                    value.dataset_id, value.dataset_version
                )
                event_times.update(record.funding_time for record in dataset.records)
        coverage = (
            None
            if start is None or end is None
            else coverage_pct(
                tuple((value.start_time, value.end_time) for value in metadata),
                start=start,
                end=end,
            )
        )
        now = self.clock().astimezone(timezone.utc)
        freshness = None if end is None else max(0.0, (now - end).total_seconds())
        gaps = self.operations.gaps(
            symbol=symbol, stream=DatasetKind.FUNDING_RATES.value
        )
        unresolved = tuple(
            gap for gap in gaps
            if gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"}
        )
        status, reasons = _status(
            observed=max(len(event_times), len(metadata)), coverage=coverage,
            freshness=freshness, unresolved=len(unresolved), source_limited=False,
            stale_after_seconds=self.stale_after.total_seconds(),
        )
        return ArchiveStreamHealth(
            symbol=symbol, source=BINANCE_USDTM_SOURCE,
            stream=DatasetKind.FUNDING_RATES.value,
            archive_start=start, archive_end=end,
            days_collected=(
                0.0 if start is None or end is None
                else (end - start).total_seconds() / 86400
            ),
            last_event=max(event_times, default=None), expected_rows=None,
            observed_rows=len(event_times), coverage_pct=coverage,
            freshness_seconds=freshness, gap_count=len(gaps),
            unresolved_gap_count=len(unresolved),
            largest_gap_seconds=max(
                (gap.duration_seconds for gap in gaps), default=0.0
            ),
            reconnect_count=0, orderbook_resync_count=0,
            status=status, reasons=reasons,
            total_unresolved_gap_seconds=_union_seconds(
                (gap.start_time, gap.end_time) for gap in unresolved
            ),
        )

    def _raw_health(
        self,
        symbol: str,
        stream: RawStream,
        *,
        runtime_state: RuntimeState = RuntimeState.CONNECTED,
    ) -> ArchiveStreamHealth:
        manifests = () if self.raw_archive is None else self.raw_archive.manifests(symbol=symbol, stream=stream)
        intervals = self.operations.runtime_intervals(symbol=symbol, stream=stream.value, state=runtime_state)
        all_runtime = (
            self.operations.runtime_intervals(symbol=symbol, stream=stream.value)
            if runtime_state is RuntimeState.BOOK_VALID
            else intervals
        )
        boundaries = [(value.start_time, value.end_time) for value in intervals]
        manifest_starts = [value.requested_start for value in manifests]
        manifest_ends = [value.requested_end for value in manifests]
        start = min(manifest_starts + [v.start_time for v in all_runtime], default=None)
        end = max(manifest_ends + [v.end_time for v in all_runtime], default=None)
        connected = None if start is None or end is None else coverage_pct(boundaries, start=start, end=end)
        index_stats = (
            None
            if self.raw_archive is None
            else self.raw_archive.event_index_stats(symbol, stream)
        )
        observed = 0 if index_stats is None else index_stats.count
        last_event = None if index_stats is None else index_stats.max_event_time
        now = self.clock().astimezone(timezone.utc)
        freshness = None if last_event is None else max(0.0, (now-last_event).total_seconds())
        gaps = self.operations.gaps(symbol=symbol, stream=stream.value)
        unresolved = tuple(gap for gap in gaps if gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"})
        source_limited = stream is RawStream.FORCE_ORDER and bool(intervals or manifests)
        status, reasons = _status(
            observed=max(observed, len(intervals)), coverage=connected, freshness=freshness,
            unresolved=len(unresolved), source_limited=source_limited,
            stale_after_seconds=self.stale_after.total_seconds(),
        )
        return ArchiveStreamHealth(
            symbol=symbol, source=BINANCE_USDTM_SOURCE, stream=stream.value,
            archive_start=start, archive_end=end,
            days_collected=0.0 if start is None or end is None else (end-start).total_seconds()/86400,
            last_event=last_event, expected_rows=None, observed_rows=observed,
            coverage_pct=connected, freshness_seconds=freshness, gap_count=len(gaps),
            unresolved_gap_count=len(unresolved),
            largest_gap_seconds=max((gap.duration_seconds for gap in gaps), default=0.0),
            reconnect_count=sum(value.reconnect_count for value in manifests),
            orderbook_resync_count=sum(value.resync_count for value in manifests),
            status=status, reasons=reasons,
            first_sequence=None if index_stats is None else index_stats.min_sequence,
            last_sequence=None if index_stats is None else index_stats.max_sequence,
            total_unresolved_gap_seconds=_union_seconds(
                (gap.start_time, gap.end_time) for gap in unresolved
            ),
        )

    def stream_health(self, symbol: str, *, period: str = "15m") -> tuple[ArchiveStreamHealth, ...]:
        normalized = symbol.upper()
        return (
            self._low_frequency_health(normalized, ArchiveStream.OPEN_INTEREST_HISTORY, period=period),
            self._low_frequency_health(normalized, ArchiveStream.TAKER_BUY_SELL, period=period),
            self._raw_health(normalized, RawStream.AGGREGATE_TRADE),
            self._raw_health(normalized, RawStream.FORCE_ORDER),
            self._low_frequency_health(
                normalized, ArchiveStream.GLOBAL_ACCOUNT_RATIO, period=period
            ),
            self._funding_health(normalized),
            self._raw_health(normalized, RawStream.DEPTH_DIFF, runtime_state=RuntimeState.BOOK_VALID),
        )

    def symbol_health(self, symbol: str, *, period: str = "15m") -> SymbolArchiveHealth:
        streams = self.stream_health(symbol, period=period)
        by_name = {value.stream: value for value in streams}
        starts = [value.archive_start for value in streams if value.archive_start is not None]
        ends = [value.archive_end for value in streams if value.archive_end is not None]
        last = [value.last_event for value in streams if value.last_event is not None]
        start = min(starts, default=None)
        end = max(ends, default=None)
        ranking = {
            FeedHealth.HEALTHY: 0, FeedHealth.SOURCE_LIMITED: 1,
            FeedHealth.DEGRADED: 2, FeedHealth.STALE: 3,
            FeedHealth.UNAVAILABLE: 4, FeedHealth.FAILED: 5,
        }
        status = max((value.status for value in streams), key=ranking.get, default=FeedHealth.UNAVAILABLE)
        return SymbolArchiveHealth(
            symbol=symbol.upper(), archive_start=start, archive_end=end,
            days_collected=0.0 if start is None or end is None else (end-start).total_seconds()/86400,
            oi_coverage_pct=by_name[ArchiveStream.OPEN_INTEREST_HISTORY.value].coverage_pct,
            taker_coverage_pct=by_name[ArchiveStream.TAKER_BUY_SELL.value].coverage_pct,
            agg_trade_connected_pct=by_name[RawStream.AGGREGATE_TRADE.value].coverage_pct,
            liquidation_connected_pct=by_name[RawStream.FORCE_ORDER.value].coverage_pct,
            orderbook_valid_pct=by_name[RawStream.DEPTH_DIFF.value].coverage_pct,
            unresolved_gaps=sum(value.unresolved_gap_count for value in streams),
            last_update=max(last, default=None), status=status, streams=streams,
            global_positioning_coverage_pct=by_name[
                ArchiveStream.GLOBAL_ACCOUNT_RATIO.value
            ].coverage_pct,
            funding_coverage_pct=by_name[DatasetKind.FUNDING_RATES.value].coverage_pct,
        )

    def all_symbols(self, *, period: str = "15m") -> tuple[SymbolArchiveHealth, ...]:
        return tuple(self.symbol_health(symbol, period=period) for symbol in SUPPORTED_HEALTH_SYMBOLS)

    @staticmethod
    def _overlaps_day(value, start: datetime, end: datetime) -> bool:
        if value.start_time == value.end_time:
            return start <= value.start_time < end
        return value.start_time < end and value.end_time > start

    def _daily_gaps(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        stream: str | None = None,
    ):
        return tuple(
            gap for gap in self.operations.gaps(symbol=symbol, stream=stream)
            if self._overlaps_day(gap, start, end)
        )

    def _daily_low_frequency_coverage(
        self,
        symbol: str,
        stream: ArchiveStream,
        *,
        period: str,
        start: datetime,
        end: datetime,
    ) -> tuple[float | None, FeedHealth, int]:
        if self.low_frequency is None:
            return None, FeedHealth.UNAVAILABLE, 0
        runs = tuple(
            run for run in self.low_frequency.runs()
            if run.symbol == symbol
            and run.stream is stream
            and run.period == period
            and run.requested_start < end
            and run.requested_end > start
        )
        usable = tuple(
            run for run in runs
            if run.status in {ArchiveRunStatus.COMPLETE, ArchiveRunStatus.SOURCE_LIMITED}
        )
        observed_times: set[datetime] = set()
        for run in usable:
            for record in self.low_frequency.load(run.run_id).records:
                if start <= record.timestamp < end:
                    observed_times.add(record.timestamp)
        expected = max(1, int((end - start).total_seconds() // PERIOD_SECONDS[period]))
        coverage = (
            None if not usable
            else min(100.0, 100.0 * len(observed_times) / expected)
        )
        gaps = self._daily_gaps(
            symbol, start=start, end=end, stream=stream.value
        )
        unresolved = sum(
            gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"}
            for gap in gaps
        )
        status, _ = _status(
            observed=len(observed_times), coverage=coverage, freshness=None,
            unresolved=unresolved,
            source_limited=any(
                run.quality_status is DataQualityStatus.SOURCE_LIMITED for run in runs
            ),
            stale_after_seconds=self.stale_after.total_seconds(),
        )
        return coverage, status, len(observed_times)

    def _daily_funding_coverage(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
    ) -> tuple[float | None, FeedHealth, int]:
        if self.historical_store is None:
            return None, FeedHealth.UNAVAILABLE, 0
        metadata = tuple(
            value for value in self._phase4c_historical_metadata(
                DatasetKind.FUNDING_RATES
            )
            if value.symbol == symbol
            and value.start_time < end
            and value.end_time > start
        )
        event_times: set[datetime] = set()
        for value in metadata:
            dataset = self.historical_store.load_dataset(
                value.dataset_id, value.dataset_version
            )
            event_times.update(
                record.funding_time for record in dataset.records
                if start <= record.funding_time < end
            )
        coverage = (
            None if not metadata else coverage_pct(
                tuple((value.start_time, value.end_time) for value in metadata),
                start=start, end=end,
            )
        )
        gaps = self._daily_gaps(
            symbol, start=start, end=end, stream=DatasetKind.FUNDING_RATES.value
        )
        unresolved = sum(
            gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"}
            for gap in gaps
        )
        status, _ = _status(
            observed=max(len(event_times), len(metadata)), coverage=coverage,
            freshness=None, unresolved=unresolved, source_limited=False,
            stale_after_seconds=self.stale_after.total_seconds(),
        )
        return coverage, status, len(event_times)

    def _daily_raw_coverage(
        self,
        symbol: str,
        stream: RawStream,
        *,
        start: datetime,
        end: datetime,
        runtime_state: RuntimeState = RuntimeState.CONNECTED,
    ) -> tuple[float | None, FeedHealth, int]:
        manifests = () if self.raw_archive is None else tuple(
            manifest for manifest in self.raw_archive.manifests(symbol=symbol, stream=stream)
            if manifest.requested_start < end and manifest.requested_end > start
        )
        intervals = tuple(
            value for value in self.operations.runtime_intervals(
                symbol=symbol, stream=stream.value, state=runtime_state,
                start=start, end=end,
            )
            if self._overlaps_day(value, start, end)
        )
        all_runtime = (
            tuple(
                value for value in self.operations.runtime_intervals(
                    symbol=symbol, stream=stream.value, start=start, end=end,
                )
                if self._overlaps_day(value, start, end)
            )
            if runtime_state is RuntimeState.BOOK_VALID else intervals
        )
        has_evidence = bool(manifests or all_runtime)
        coverage = (
            coverage_pct(
                tuple((value.start_time, value.end_time) for value in intervals),
                start=start, end=end,
            )
            if has_evidence else None
        )
        gaps = self._daily_gaps(
            symbol, start=start, end=end, stream=stream.value
        )
        unresolved = sum(
            gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"}
            for gap in gaps
        )
        observed = (
            0
            if self.raw_archive is None
            else self.raw_archive.unique_event_count(
                symbol, stream, start=start, end=end
            )
        )
        status, _ = _status(
            observed=max(observed, len(intervals)),
            coverage=coverage, freshness=None, unresolved=unresolved,
            source_limited=stream is RawStream.FORCE_ORDER and has_evidence,
            stale_after_seconds=self.stale_after.total_seconds(),
        )
        return coverage, status, observed

    def _daily_fingerprints(
        self, symbol: str, *, start: datetime, end: datetime
    ) -> tuple[str, ...]:
        values: set[str] = set()
        if self.low_frequency is not None:
            values.update(
                run.fingerprint for run in self.low_frequency.runs()
                if run.symbol == symbol
                and run.requested_start < end
                and run.requested_end > start
            )
        if self.raw_archive is not None:
            values.update(
                manifest.fingerprint for manifest in self.raw_archive.manifests(
                    symbol=symbol
                )
                if manifest.requested_start < end
                and manifest.requested_end > start
            )
        if self.historical_store is not None:
            values.update(
                value.fingerprint
                for kind in DatasetKind
                for value in self._phase4c_historical_metadata(kind)
                if value.symbol == symbol
                and value.start_time < end
                and value.end_time > start
            )
        return tuple(sorted(values))

    def generate_daily_summary(
        self, symbol: str, day: date, *, period: str = "15m"
    ) -> DailyArchiveSummary:
        if isinstance(day, datetime) or not isinstance(day, date):
            raise TypeError("day must be a date without a time component.")
        if period not in PERIOD_SECONDS:
            raise ValueError(f"Unsupported health period {period!r}.")
        normalized = symbol.upper()
        start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        oi, oi_status, oi_rows = self._daily_low_frequency_coverage(
            normalized, ArchiveStream.OPEN_INTEREST_HISTORY,
            period=period, start=start, end=end,
        )
        taker, taker_status, taker_rows = self._daily_low_frequency_coverage(
            normalized, ArchiveStream.TAKER_BUY_SELL,
            period=period, start=start, end=end,
        )
        positioning, positioning_status, positioning_rows = (
            self._daily_low_frequency_coverage(
                normalized, ArchiveStream.GLOBAL_ACCOUNT_RATIO,
                period=period, start=start, end=end,
            )
        )
        funding, funding_status, funding_rows = self._daily_funding_coverage(
            normalized, start=start, end=end,
        )
        agg, agg_status, agg_rows = self._daily_raw_coverage(
            normalized, RawStream.AGGREGATE_TRADE, start=start, end=end,
        )
        liquidations, liquidation_status, liquidation_rows = self._daily_raw_coverage(
            normalized, RawStream.FORCE_ORDER, start=start, end=end,
        )
        orderbook, orderbook_status, orderbook_rows = self._daily_raw_coverage(
            normalized, RawStream.DEPTH_DIFF, start=start, end=end,
            runtime_state=RuntimeState.BOOK_VALID,
        )
        gaps = self._daily_gaps(normalized, start=start, end=end)
        ranking = {
            FeedHealth.HEALTHY: 0, FeedHealth.SOURCE_LIMITED: 1,
            FeedHealth.DEGRADED: 2, FeedHealth.STALE: 3,
            FeedHealth.UNAVAILABLE: 4, FeedHealth.FAILED: 5,
        }
        status = max(
            (
                oi_status, taker_status, positioning_status, funding_status,
                agg_status, liquidation_status, orderbook_status,
            ),
            key=ranking.get,
        )

        def clipped_gap_seconds(gap) -> float:
            return max(
                0.0,
                (min(end, gap.end_time) - max(start, gap.start_time)).total_seconds(),
            )

        summary = DailyArchiveSummary(
            day=day, symbol=normalized, oi_coverage_pct=oi,
            taker_coverage_pct=taker, agg_trade_connected_pct=agg,
            liquidation_connected_pct=liquidations,
            orderbook_valid_pct=orderbook, gap_count=len(gaps),
            largest_gap_seconds=max((clipped_gap_seconds(gap) for gap in gaps), default=0.0),
            status=status, created_at=self.clock(),
            row_counts_by_stream={
                ArchiveStream.OPEN_INTEREST_HISTORY.value: oi_rows,
                ArchiveStream.TAKER_BUY_SELL.value: taker_rows,
                ArchiveStream.GLOBAL_ACCOUNT_RATIO.value: positioning_rows,
                DatasetKind.FUNDING_RATES.value: funding_rows,
                RawStream.AGGREGATE_TRADE.value: agg_rows,
                RawStream.FORCE_ORDER.value: liquidation_rows,
                RawStream.DEPTH_DIFF.value: orderbook_rows,
            },
            coverage_by_stream={
                ArchiveStream.OPEN_INTEREST_HISTORY.value: oi,
                ArchiveStream.TAKER_BUY_SELL.value: taker,
                ArchiveStream.GLOBAL_ACCOUNT_RATIO.value: positioning,
                DatasetKind.FUNDING_RATES.value: funding,
                RawStream.AGGREGATE_TRADE.value: agg,
                RawStream.FORCE_ORDER.value: liquidations,
                RawStream.DEPTH_DIFF.value: orderbook,
            },
            dataset_fingerprints=self._daily_fingerprints(
                normalized, start=start, end=end
            ),
        )
        self.operations.save_daily_summary(summary)
        return summary


def _format_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2f}%"


def human_health_report(rows: Iterable[SymbolArchiveHealth]) -> str:
    blocks: list[str] = []
    for row in rows:
        blocks.extend((
            row.symbol,
            f"OI             {_format_pct(row.oi_coverage_pct)}",
            f"Taker          {_format_pct(row.taker_coverage_pct)}",
            f"Positioning    {_format_pct(row.global_positioning_coverage_pct)}",
            f"Funding        {_format_pct(row.funding_coverage_pct)}",
            f"AggTrades      {_format_pct(row.agg_trade_connected_pct)}",
            f"Liquidations   {_format_pct(row.liquidation_connected_pct)}",
            f"Orderbook      {_format_pct(row.orderbook_valid_pct)}",
            f"Unresolved gaps: {row.unresolved_gaps}",
            f"Status: {row.status.value}",
            "",
        ))
    return "\n".join(blocks).rstrip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect ALFRED derivatives archive health without starting collectors.")
    parser.add_argument("--database", default=os.environ.get("ALFRED_DERIVATIVES_INTELLIGENCE_DB", "data/alfred_derivatives_intelligence.sqlite3"))
    parser.add_argument("--raw-root", default=os.environ.get("ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"))
    parser.add_argument("--operations-db", default=os.environ.get("ALFRED_DERIVATIVES_OPERATIONS_DB", "data/derivatives_intelligence/operations.sqlite3"))
    parser.add_argument("--derivatives-db", default=os.environ.get("ALFRED_DERIVATIVES_DB", "data/alfred_derivatives.sqlite3"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    low = DerivativesArchiveStore(args.database) if Path(args.database).exists() else None
    raw_manifest = Path(args.raw_root) / "manifest.sqlite3"
    raw = ParquetRawArchive(args.raw_root) if raw_manifest.exists() else None
    historical = (
        SQLiteDerivativesStore(args.derivatives_db)
        if Path(args.derivatives_db).exists() else None
    )
    service = ArchiveHealthService(
        operations=ArchiveOperationsStore(args.operations_db), low_frequency=low,
        raw_archive=raw, historical_store=historical,
    )
    rows = service.all_symbols()
    if args.json:
        def encode(value):
            if isinstance(value, datetime):
                return value.isoformat()
            if hasattr(value, "value"):
                return value.value
            raise TypeError(type(value).__name__)
        print(json.dumps([asdict(row) for row in rows], default=encode, indent=2, sort_keys=True))
    else:
        print(human_health_report(rows))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "ArchiveHealthService", "ArchiveStreamHealth", "SymbolArchiveHealth",
    "human_health_report", "main",
]
