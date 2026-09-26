"""Public, read-only Binance USD-M perpetual historical-data adapter.

No authenticated endpoint, API key, account route, or order route is exposed.
"""

from __future__ import annotations

import json
import math
import socket
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from json import JSONDecodeError
from time import sleep as _sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .models import (
    BINANCE_USDTM_SOURCE,
    DERIVATIVES_DATASET_VERSION,
    FundingRateRecord,
    IndexPriceCandle,
    MarkPriceCandle,
    PerpetualCandle,
)
from .validation import (
    DerivativesNetworkError,
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    from_milliseconds,
    milliseconds,
    normalize_range,
    normalize_symbol,
    timeframe_delta,
    validate_funding_records,
    validate_index_price_candles,
    validate_mark_price_candles,
    validate_perpetual_candles,
)


class BinancePerpetualHistoricalClient:
    """Download Binance USD-M perpetual public history with bounded retries."""

    source = BINANCE_USDTM_SOURCE
    display_source = "Binance public USD-M perpetual futures"
    KLINE_LIMIT = 1_500
    FUNDING_LIMIT = 1_000

    def __init__(
        self,
        *,
        base_url: str = "https://fapi.binance.com",
        timeout_seconds: float = 10.0,
        max_retries: int = 4,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 60.0,
        dataset_version: str = DERIVATIVES_DATASET_VERSION,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = _sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise ValueError("timeout_seconds must be finite and positive.")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative.")
        if backoff_seconds < 0 or not math.isfinite(backoff_seconds):
            raise ValueError("backoff_seconds must be finite and non-negative.")
        if max_retry_delay_seconds < 0 or not math.isfinite(max_retry_delay_seconds):
            raise ValueError("max_retry_delay_seconds must be finite and non-negative.")
        if not dataset_version.strip():
            raise ValueError("dataset_version cannot be empty.")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds
        self.dataset_version = dataset_version
        self._opener = opener
        self._sleep = sleep
        self._clock = clock

    def fetch_perpetual_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[PerpetualCandle, ...]:
        rows = self._fetch_kline_rows("/fapi/v1/klines", symbol, timeframe, start, end)
        candles = tuple(
            self._parse_perpetual_candle(row, normalize_symbol(symbol), timeframe)
            for row in rows
        )
        return validate_perpetual_candles(
            candles,
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
            reject_inversions=False,
        )

    fetch_candles = fetch_perpetual_candles

    def fetch_mark_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[MarkPriceCandle, ...]:
        rows = self._fetch_kline_rows(
            "/fapi/v1/markPriceKlines", symbol, timeframe, start, end
        )
        candles = tuple(
            self._parse_mark_price_candle(row, normalize_symbol(symbol), timeframe)
            for row in rows
        )
        return validate_mark_price_candles(
            candles,
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
        )

    def fetch_index_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[IndexPriceCandle, ...]:
        rows = self._fetch_kline_rows(
            "/fapi/v1/indexPriceKlines", symbol, timeframe, start, end,
            symbol_parameter="pair",
        )
        candles = tuple(
            self._parse_index_price_candle(row, normalize_symbol(symbol), timeframe)
            for row in rows
        )
        return validate_index_price_candles(
            candles,
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
        )

    def fetch_funding_rates(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        validate_expected_interval: bool = True,
    ) -> tuple[FundingRateRecord, ...]:
        normalized_symbol = normalize_symbol(symbol)
        normalized_start, normalized_end = normalize_range(start, end)
        start_ms = milliseconds(normalized_start)
        end_ms = milliseconds(normalized_end)
        cursor = start_ms
        raw_rows: list[Any] = []
        seen: set[int] = set()
        while cursor < end_ms:
            payload = self._get_json(
                "/fapi/v1/fundingRate",
                {
                    "symbol": normalized_symbol,
                    "startTime": cursor,
                    "endTime": end_ms - 1,
                    "limit": self.FUNDING_LIMIT,
                },
            )
            if not isinstance(payload, list):
                raise DerivativesValidationError("Binance returned an invalid funding response.")
            if not payload:
                break
            page_times: list[int] = []
            for row in payload:
                if not isinstance(row, Mapping):
                    raise DerivativesValidationError("Binance returned a malformed funding event.")
                try:
                    event_time = int(row["fundingTime"])
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise DerivativesValidationError("Binance returned a malformed funding event.") from exc
                if event_time in seen:
                    raise DuplicateDerivativeRecordError(
                        f"Binance returned duplicate funding event at {from_milliseconds(event_time).isoformat()}."
                    )
                seen.add(event_time)
                page_times.append(event_time)
                raw_rows.append(row)
            next_cursor = max(page_times) + 1
            if next_cursor <= cursor:
                raise DerivativesValidationError("Funding pagination made no chronological progress.")
            cursor = next_cursor
            if len(payload) < self.FUNDING_LIMIT:
                break

        retrieved_at = self._clock().astimezone(timezone.utc)
        retrieved_at = retrieved_at.replace(
            microsecond=(retrieved_at.microsecond // 1_000) * 1_000
        )
        records = tuple(
            self._parse_funding_record(
                row,
                normalized_symbol,
                retrieved_at=retrieved_at,
                dataset_version=self.dataset_version,
            )
            for row in raw_rows
        )
        return validate_funding_records(
            records,
            symbol=normalized_symbol,
            start=normalized_start,
            end=normalized_end,
            expected_interval=(
                timeframe_delta("4h") * 2 if validate_expected_interval else None
            ),
            reject_inversions=False,
        )

    def _fetch_kline_rows(
        self,
        path: str,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        symbol_parameter: str = "symbol",
    ) -> tuple[Any, ...]:
        normalized_symbol = normalize_symbol(symbol)
        normalized_start, normalized_end = normalize_range(start, end)
        interval_ms = int(timeframe_delta(timeframe).total_seconds() * 1_000)
        start_ms = milliseconds(normalized_start)
        end_ms = milliseconds(normalized_end)
        cursor = -(-start_ms // interval_ms) * interval_ms
        rows: list[Any] = []
        seen: set[int] = set()
        while cursor < end_ms:
            payload = self._get_json(
                path,
                {
                    symbol_parameter: normalized_symbol,
                    "interval": timeframe,
                    "startTime": cursor,
                    "endTime": end_ms - 1,
                    "limit": self.KLINE_LIMIT,
                },
            )
            if not isinstance(payload, list):
                raise DerivativesValidationError("Binance returned an invalid kline response.")
            if not payload:
                break
            page_times: list[int] = []
            for row in payload:
                if not isinstance(row, (list, tuple)) or len(row) < 7:
                    raise DerivativesValidationError("Binance returned a malformed derivative kline.")
                try:
                    open_ms = int(row[0])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise DerivativesValidationError("Binance returned a malformed derivative kline.") from exc
                if open_ms in seen:
                    raise DuplicateDerivativeRecordError(
                        f"Binance returned duplicate derivative kline at {from_milliseconds(open_ms).isoformat()}."
                    )
                seen.add(open_ms)
                page_times.append(open_ms)
                rows.append(row)
            next_cursor = max(page_times) + interval_ms
            if next_cursor <= cursor:
                raise DerivativesValidationError("Derivative kline pagination made no chronological progress.")
            cursor = next_cursor
            if len(payload) < self.KLINE_LIMIT:
                break
        return tuple(rows)

    def _get_json(self, path: str, params: Mapping[str, object]) -> Any:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        request = Request(url, headers={"User-Agent": "ALFRED-Trader-Perpetual-Research/4A"})
        for attempt in range(self.max_retries + 1):
            try:
                response = self._opener(request, timeout=self.timeout_seconds)
                try:
                    raw = response.read()
                finally:
                    close = getattr(response, "close", None)
                    if callable(close):
                        close()
                try:
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    return json.loads(text)
                except (JSONDecodeError, UnicodeDecodeError) as exc:
                    raise DerivativesValidationError("Binance returned an unreadable response.") from exc
            except HTTPError as exc:
                retryable = exc.code in {418, 429} or 500 <= exc.code <= 599
                if not retryable or attempt >= self.max_retries:
                    raise DerivativesNetworkError(
                        f"Binance perpetual request failed with HTTP {exc.code}: {self._http_error_detail(exc)}"
                    ) from exc
                self._sleep(self._retry_delay(attempt, exc.headers))
            except (URLError, TimeoutError, socket.timeout) as exc:
                if attempt >= self.max_retries:
                    raise DerivativesNetworkError(
                        "Could not reach Binance perpetual public data after "
                        f"{attempt + 1} attempts."
                    ) from exc
                self._sleep(self._retry_delay(attempt, None))
        raise DerivativesNetworkError("Binance perpetual request exhausted its retry budget.")

    def _retry_delay(self, attempt: int, headers: Mapping[str, str] | None) -> float:
        retry_after = self._parse_retry_after(headers)
        delay = retry_after if retry_after is not None else self.backoff_seconds * (2**attempt)
        return min(max(delay, 0.0), self.max_retry_delay_seconds)

    @staticmethod
    def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
        if headers is None or headers.get("Retry-After") is None:
            return None
        value = headers["Retry-After"]
        try:
            return max(float(value), 0.0)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max((retry_at - datetime.now(timezone.utc)).total_seconds(), 0.0)
            except (TypeError, ValueError, OverflowError):
                return None

    @staticmethod
    def _http_error_detail(exc: HTTPError) -> str:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            message = payload.get("msg") if isinstance(payload, dict) else None
        except (JSONDecodeError, UnicodeDecodeError, OSError):
            message = None
        return str(message or exc.reason or "unknown Binance error")

    @staticmethod
    def _parse_ohlc(row: Any) -> tuple[datetime, datetime, float, float, float, float]:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            raise DerivativesValidationError("Binance returned a malformed derivative kline.")
        try:
            return (
                from_milliseconds(int(row[0])),
                from_milliseconds(int(row[6])),
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError("Binance returned a malformed derivative kline.") from exc

    @classmethod
    def _parse_perpetual_candle(
        cls, row: Any, symbol: str, timeframe: str
    ) -> PerpetualCandle:
        open_time, close_time, open_price, high, low, close = cls._parse_ohlc(row)
        try:
            volume = float(row[5])
        except (TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError("Binance returned malformed perpetual volume.") from exc
        return PerpetualCandle(
            symbol=symbol,
            timeframe=timeframe,
            open_time=open_time,
            close_time=close_time,
            open=open_price,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )

    @classmethod
    def _parse_mark_price_candle(
        cls, row: Any, symbol: str, timeframe: str
    ) -> MarkPriceCandle:
        values = cls._parse_ohlc(row)
        return MarkPriceCandle(symbol, timeframe, *values)

    @classmethod
    def _parse_index_price_candle(
        cls, row: Any, symbol: str, timeframe: str
    ) -> IndexPriceCandle:
        values = cls._parse_ohlc(row)
        return IndexPriceCandle(symbol, timeframe, *values)

    @staticmethod
    def _parse_funding_record(
        row: Any,
        symbol: str,
        *,
        retrieved_at: datetime,
        dataset_version: str,
    ) -> FundingRateRecord:
        if not isinstance(row, Mapping):
            raise DerivativesValidationError("Binance returned a malformed funding event.")
        try:
            raw_mark = row.get("markPrice")
            mark = None if raw_mark in (None, "") else float(raw_mark)
            return FundingRateRecord(
                symbol=symbol,
                funding_time=from_milliseconds(int(row["fundingTime"])),
                funding_rate=float(row["fundingRate"]),
                mark_price_at_funding=mark,
                source=BINANCE_USDTM_SOURCE,
                retrieved_at=retrieved_at,
                dataset_version=dataset_version,
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError("Binance returned a malformed funding event.") from exc


BinancePerpetualClient = BinancePerpetualHistoricalClient


__all__ = ["BinancePerpetualClient", "BinancePerpetualHistoricalClient"]
