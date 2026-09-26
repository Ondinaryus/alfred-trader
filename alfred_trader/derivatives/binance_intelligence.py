"""Public Binance USD-M positioning and taker-flow research adapter.

The adapter intentionally uses only endpoints that require no credentials.
Binance currently documents both top-trader ratio routes as requiring an
``X-MBX-APIKEY`` header.  Those families therefore return explicit
``UNAVAILABLE`` batches in public-only ALFRED instead of reading a secret or
silently substituting the global-account ratio.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .events import DataQualityStatus, DerivativesEventMetadata
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    OpenInterestRecord,
    PositioningRatioFamily,
    PositioningRatioRecord,
    ResearchDataBatch,
    SUPPORTED_INTELLIGENCE_PERIODS,
    TakerBuySellRecord,
)
from .transport import BinancePublicRestTransport
from .validation import (
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
    from_milliseconds,
    milliseconds,
    normalize_range,
    normalize_symbol,
)


BINANCE_RESEARCH_RETENTION_DAYS = 30
BINANCE_RESEARCH_LIMIT = 500
_PERIODS = {
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
    "2h": timedelta(hours=2),
    "4h": timedelta(hours=4),
    "6h": timedelta(hours=6),
    "12h": timedelta(hours=12),
    "1d": timedelta(days=1),
}


def _utc_now_milliseconds() -> datetime:
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


def _period_delta(period: str) -> timedelta:
    if period not in SUPPORTED_INTELLIGENCE_PERIODS:
        supported = ", ".join(sorted(SUPPORTED_INTELLIGENCE_PERIODS))
        raise DerivativesValidationError(
            f"Unsupported Binance research period {period!r}. Supported: {supported}."
        )
    return _PERIODS[period]


def _retrieval_clock(clock: Callable[[], datetime]) -> datetime:
    return utc_datetime(clock(), "retrieved_at").replace(
        microsecond=(clock().astimezone(timezone.utc).microsecond // 1_000) * 1_000
    )


@dataclass(frozen=True)
class _Coverage:
    requested_start: datetime
    requested_end: datetime
    effective_start: datetime | None
    effective_end: datetime | None
    clipped: bool
    note: str | None


class BinanceDerivativesIntelligenceClient:
    """Read-only public REST client for low-frequency Phase 4B source series."""

    source = BINANCE_USDTM_SOURCE
    dataset_version = DERIVATIVES_INTELLIGENCE_DATASET_VERSION
    retention_days = BINANCE_RESEARCH_RETENTION_DAYS
    limit = BINANCE_RESEARCH_LIMIT

    def __init__(
        self,
        *,
        transport: BinancePublicRestTransport | None = None,
        clock: Callable[[], datetime] = _utc_now_milliseconds,
    ) -> None:
        self.transport = transport or BinancePublicRestTransport()
        self._clock = clock

    def fetch_current_open_interest(self, symbol: str) -> OpenInterestRecord:
        normalized = normalize_symbol(symbol)
        received = self._now()
        payload = self.transport.get_json(
            "/fapi/v1/openInterest", {"symbol": normalized}, weight=1
        )
        if not isinstance(payload, Mapping):
            raise DerivativesValidationError("Binance returned invalid current open interest.")
        self._validate_payload_symbol(payload, normalized)
        try:
            event_time = from_milliseconds(int(payload["time"]))
            open_interest = float(payload["openInterest"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError(
                "Binance returned malformed current open interest."
            ) from exc
        stored = max(received, event_time)
        metadata = DerivativesEventMetadata(
            source=self.source,
            symbol=normalized,
            market_type=MarketType.PERPETUAL,
            event_type="OPEN_INTEREST",
            event_time=event_time,
            received_time=received,
            stored_time=stored,
            point_in_time_available_at=stored,
        )
        return OpenInterestRecord(metadata, open_interest, None, None)

    def fetch_open_interest_history(
        self, symbol: str, period: str, start: datetime, end: datetime
    ) -> ResearchDataBatch[OpenInterestRecord]:
        normalized = normalize_symbol(symbol)
        _period_delta(period)
        retrieved = self._now()
        coverage = self._coverage(start, end, retrieved)
        if coverage.effective_start is None or coverage.effective_end is None:
            return self._unavailable_batch(coverage, source_limited=True)
        rows = self._fetch_periodic_rows(
            "/futures/data/openInterestHist",
            normalized,
            period,
            coverage.effective_start,
            coverage.effective_end,
        )
        records: list[OpenInterestRecord] = []
        partial = False
        for row in rows:
            event_time = self._row_time(row)
            if event_time > retrieved:
                partial = True
                continue
            self._validate_payload_symbol(row, normalized)
            try:
                value_raw = row.get("sumOpenInterestValue")
                supply_raw = row.get("CMCCirculatingSupply")
                records.append(
                    OpenInterestRecord(
                        metadata=self._historical_metadata(
                            normalized,
                            "OPEN_INTEREST_HISTORY",
                            event_time,
                            event_time,
                            retrieved,
                        ),
                        open_interest=float(row["sumOpenInterest"]),
                        open_interest_value=(
                            None if value_raw in (None, "") else float(value_raw)
                        ),
                        period=period,
                        circulating_supply=(
                            None if supply_raw in (None, "") else float(supply_raw)
                        ),
                    )
                )
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise DerivativesValidationError(
                    "Binance returned malformed historical open interest."
                ) from exc
        return self._batch(tuple(records), coverage, partial=partial)

    def fetch_taker_buy_sell_history(
        self, symbol: str, period: str, start: datetime, end: datetime
    ) -> ResearchDataBatch[TakerBuySellRecord]:
        normalized = normalize_symbol(symbol)
        interval = _period_delta(period)
        retrieved = self._now()
        coverage = self._coverage(start, end, retrieved)
        if coverage.effective_start is None or coverage.effective_end is None:
            return self._unavailable_batch(coverage, source_limited=True)
        rows = self._fetch_periodic_rows(
            "/futures/data/takerlongshortRatio",
            normalized,
            period,
            coverage.effective_start,
            coverage.effective_end,
        )
        records: list[TakerBuySellRecord] = []
        partial = False
        for row in rows:
            event_time = self._row_time(row)
            available_at = event_time + interval
            # Binance timestamps taker bars at interval start; an unfinished
            # bar is not a point-in-time observation and is not archived.
            if available_at > retrieved:
                partial = True
                continue
            try:
                records.append(
                    TakerBuySellRecord(
                        metadata=self._historical_metadata(
                            normalized,
                            "TAKER_BUY_SELL_VOLUME",
                            event_time,
                            available_at,
                            retrieved,
                        ),
                        period=period,
                        buy_volume=float(row["buyVol"]),
                        sell_volume=float(row["sellVol"]),
                        buy_sell_ratio=float(row["buySellRatio"]),
                    )
                )
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise DerivativesValidationError(
                    "Binance returned malformed taker buy/sell volume."
                ) from exc
        return self._batch(tuple(records), coverage, partial=partial)

    def fetch_positioning_history(
        self,
        symbol: str,
        period: str,
        start: datetime,
        end: datetime,
        *,
        family: PositioningRatioFamily,
    ) -> ResearchDataBatch[PositioningRatioRecord]:
        normalized = normalize_symbol(symbol)
        _period_delta(period)
        selected = PositioningRatioFamily(family)
        retrieved = self._now()
        coverage = self._coverage(start, end, retrieved)
        if selected in {
            PositioningRatioFamily.TOP_TRADER_ACCOUNTS,
            PositioningRatioFamily.TOP_TRADER_POSITIONS,
        }:
            note = (
                "Binance currently documents this USD-M MARKET_DATA endpoint as "
                "requiring X-MBX-APIKEY; ALFRED public-only mode does not use "
                "credentials, so this source is UNAVAILABLE rather than zero."
            )
            return ResearchDataBatch(
                (),
                coverage.requested_start,
                coverage.requested_end,
                None,
                None,
                DataQualityStatus.UNAVAILABLE,
                self.retention_days,
                (note,),
            )
        if coverage.effective_start is None or coverage.effective_end is None:
            return self._unavailable_batch(coverage, source_limited=True)
        rows = self._fetch_periodic_rows(
            "/futures/data/globalLongShortAccountRatio",
            normalized,
            period,
            coverage.effective_start,
            coverage.effective_end,
        )
        records = self.parse_positioning_rows(
            rows,
            symbol=normalized,
            period=period,
            family=selected,
            retrieved_at=retrieved,
        )
        return self._batch(records, coverage)

    @classmethod
    def parse_positioning_rows(
        cls,
        rows: Sequence[Mapping[str, object]],
        *,
        symbol: str,
        period: str,
        family: PositioningRatioFamily,
        retrieved_at: datetime,
    ) -> tuple[PositioningRatioRecord, ...]:
        """Parse all three ratio schemas for replay/import without network auth."""

        normalized = normalize_symbol(symbol)
        _period_delta(period)
        retrieved = utc_datetime(retrieved_at, "retrieved_at")
        selected = PositioningRatioFamily(family)
        event_type = {
            PositioningRatioFamily.GLOBAL_ACCOUNTS: "GLOBAL_LONG_SHORT_ACCOUNT_RATIO",
            PositioningRatioFamily.TOP_TRADER_ACCOUNTS: "TOP_TRADER_LONG_SHORT_ACCOUNT_RATIO",
            PositioningRatioFamily.TOP_TRADER_POSITIONS: "TOP_TRADER_LONG_SHORT_POSITION_RATIO",
        }[selected]
        values: list[PositioningRatioRecord] = []
        previous: datetime | None = None
        seen: set[datetime] = set()
        for row in rows:
            cls._validate_payload_symbol(row, normalized)
            try:
                event_time = from_milliseconds(int(row["timestamp"]))
                if event_time in seen:
                    raise DuplicateDerivativeRecordError(
                        f"Duplicate positioning timestamp {event_time.isoformat()}."
                    )
                if previous is not None and event_time <= previous:
                    raise TimestampInversionError(
                        "Positioning rows are not strictly chronological."
                    )
                seen.add(event_time)
                previous = event_time
                # Binance uses longAccount/shortAccount for all current USD-M
                # response families even when the documented meaning is a
                # position proportion.
                long_raw = row.get("longAccount", row.get("longPosition"))
                short_raw = row.get("shortAccount", row.get("shortPosition"))
                metadata = DerivativesEventMetadata(
                    source=BINANCE_USDTM_SOURCE,
                    symbol=normalized,
                    market_type=MarketType.PERPETUAL,
                    event_type=event_type,
                    event_time=event_time,
                    received_time=retrieved,
                    stored_time=retrieved,
                    point_in_time_available_at=event_time,
                )
                values.append(
                    PositioningRatioRecord(
                        metadata=metadata,
                        family=selected,
                        period=period,
                        long_share=float(long_raw),
                        short_share=float(short_raw),
                        long_short_ratio=float(row["longShortRatio"]),
                    )
                )
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                if isinstance(
                    exc, (DuplicateDerivativeRecordError, TimestampInversionError)
                ):
                    raise
                raise DerivativesValidationError(
                    "Binance returned malformed positioning-ratio data."
                ) from exc
        return tuple(values)

    def _fetch_periodic_rows(
        self,
        path: str,
        symbol: str,
        period: str,
        start: datetime,
        end: datetime,
    ) -> tuple[Mapping[str, object], ...]:
        start_ms = milliseconds(start)
        end_ms = milliseconds(end)
        # Binance's research endpoints return the *latest* ``limit`` rows in
        # the requested range.  Paginate backwards by exclusive end time;
        # forward pagination would silently keep only the newest 500 rows.
        upper_bound = end_ms
        pages: list[list[Mapping[str, object]]] = []
        seen: set[int] = set()
        while upper_bound > start_ms:
            payload = self.transport.get_json(
                path,
                {
                    "symbol": symbol,
                    "period": period,
                    "startTime": start_ms,
                    "endTime": upper_bound - 1,
                    "limit": self.limit,
                },
                weight=1,
            )
            if not isinstance(payload, list):
                raise DerivativesValidationError(
                    "Binance returned an invalid periodic research response."
                )
            if not payload:
                break
            page_times: list[int] = []
            page_rows: list[Mapping[str, object]] = []
            page_previous: int | None = None
            for raw in payload:
                if not isinstance(raw, Mapping):
                    raise DerivativesValidationError(
                        "Binance returned a malformed periodic research row."
                    )
                try:
                    event_ms = int(raw["timestamp"])
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise DerivativesValidationError(
                        "Binance returned a malformed periodic timestamp."
                    ) from exc
                # The endpoint can include the interval whose *opening* time
                # equals an exclusive ``endTime`` boundary.  It is outside
                # this page by definition, so exclude it before duplicate
                # validation; no value is fabricated or shifted.
                if event_ms < start_ms or event_ms >= upper_bound:
                    continue
                if event_ms in seen:
                    raise DuplicateDerivativeRecordError(
                        f"Binance returned duplicate research row at {from_milliseconds(event_ms).isoformat()}."
                    )
                if page_previous is not None and event_ms <= page_previous:
                    raise TimestampInversionError(
                        "Binance periodic research rows are out of order."
                    )
                seen.add(event_ms)
                page_previous = event_ms
                page_times.append(event_ms)
                page_rows.append(raw)
            if not page_times:
                break
            pages.append(page_rows)
            next_upper_bound = min(page_times)
            if next_upper_bound >= upper_bound:
                raise DerivativesValidationError(
                    "Binance research pagination made no chronological progress."
                )
            upper_bound = next_upper_bound
            if len(payload) < self.limit or upper_bound <= start_ms:
                break
        rows = [row for page in reversed(pages) for row in page]
        return tuple(rows)

    def _coverage(self, start: datetime, end: datetime, now: datetime) -> _Coverage:
        requested_start, requested_end = normalize_range(start, end)
        floor = now - timedelta(days=self.retention_days)
        effective_start = max(requested_start, floor)
        effective_end = min(requested_end, now)
        clipped = effective_start != requested_start or effective_end != requested_end
        if effective_start >= effective_end:
            return _Coverage(
                requested_start,
                requested_end,
                None,
                None,
                True,
                "Requested interval is outside Binance's latest-30-day public research retention window.",
            )
        note = (
            "Requested interval was clipped to Binance's latest-30-day public research retention window."
            if clipped
            else None
        )
        return _Coverage(
            requested_start,
            requested_end,
            effective_start,
            effective_end,
            clipped,
            note,
        )

    def _batch(
        self,
        records: tuple[Any, ...],
        coverage: _Coverage,
        *,
        partial: bool = False,
    ) -> ResearchDataBatch[Any]:
        notes = tuple(note for note in (coverage.note,) if note is not None)
        if coverage.clipped:
            quality = DataQualityStatus.SOURCE_LIMITED
        elif partial:
            quality = DataQualityStatus.PARTIAL
            notes += ("An unfinished source interval was excluded.",)
        elif records:
            quality = DataQualityStatus.VALID
        else:
            quality = DataQualityStatus.UNAVAILABLE
            notes += ("The public source returned no records for the effective interval.",)
        return ResearchDataBatch(
            records,
            coverage.requested_start,
            coverage.requested_end,
            coverage.effective_start,
            coverage.effective_end,
            quality,
            self.retention_days,
            notes,
        )

    def _unavailable_batch(
        self, coverage: _Coverage, *, source_limited: bool
    ) -> ResearchDataBatch[Any]:
        quality = (
            DataQualityStatus.SOURCE_LIMITED
            if source_limited
            else DataQualityStatus.UNAVAILABLE
        )
        notes = tuple(note for note in (coverage.note,) if note is not None)
        return ResearchDataBatch(
            (),
            coverage.requested_start,
            coverage.requested_end,
            None,
            None,
            quality,
            self.retention_days,
            notes,
        )

    def _historical_metadata(
        self,
        symbol: str,
        event_type: str,
        event_time: datetime,
        available_at: datetime,
        retrieved_at: datetime,
    ) -> DerivativesEventMetadata:
        return DerivativesEventMetadata(
            source=self.source,
            symbol=symbol,
            market_type=MarketType.PERPETUAL,
            event_type=event_type,
            event_time=event_time,
            received_time=retrieved_at,
            stored_time=retrieved_at,
            point_in_time_available_at=available_at,
        )

    @staticmethod
    def _row_time(row: Mapping[str, object]) -> datetime:
        try:
            return from_milliseconds(int(row["timestamp"]))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError(
                "Binance returned a malformed research timestamp."
            ) from exc

    @staticmethod
    def _validate_payload_symbol(
        payload: Mapping[str, object], expected_symbol: str
    ) -> None:
        raw = payload.get("symbol")
        if raw is not None and str(raw).upper() != expected_symbol:
            raise DerivativesValidationError(
                "Binance research payload symbol does not match the request."
            )

    def _now(self) -> datetime:
        current = utc_datetime(self._clock(), "clock")
        return current.replace(microsecond=(current.microsecond // 1_000) * 1_000)


__all__ = [
    "BINANCE_RESEARCH_LIMIT",
    "BINANCE_RESEARCH_RETENTION_DAYS",
    "BinanceDerivativesIntelligenceClient",
]
