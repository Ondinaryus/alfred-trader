from __future__ import annotations

import json
import math
import socket
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from json import JSONDecodeError
from pathlib import Path
from time import sleep as _sleep
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .domain import Candle


BINANCE_HISTORICAL_SOURCE = "binance_public_spot"
SUPPORTED_HISTORICAL_TIMEFRAMES: Mapping[str, timedelta] = {
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
}

_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class HistoricalDataError(RuntimeError):
    """Human-readable failure while loading public historical candles."""


class HistoricalDataNetworkError(HistoricalDataError):
    """A public market-data request failed after its bounded retries."""


class HistoricalDataValidationError(HistoricalDataError):
    """Historical candles failed structural or point-in-time validation."""


class DuplicateCandleError(HistoricalDataValidationError):
    """Two candles have the same source/symbol/timeframe/open timestamp."""


class MissingCandleError(HistoricalDataValidationError):
    """A requested historical range contains one or more missing candles."""


def timeframe_delta(timeframe: str) -> timedelta:
    """Return the fixed duration for one supported historical timeframe."""

    try:
        return SUPPORTED_HISTORICAL_TIMEFRAMES[timeframe]
    except KeyError as exc:
        supported = ", ".join(SUPPORTED_HISTORICAL_TIMEFRAMES)
        raise HistoricalDataValidationError(
            f"Unsupported historical timeframe: {timeframe}. Supported: {supported}."
        ) from exc


def _timeframe_milliseconds(timeframe: str) -> int:
    return int(timeframe_delta(timeframe).total_seconds() * 1_000)


def _normalize_symbol(symbol: str) -> str:
    normalized = symbol.strip().upper()
    if not normalized or not normalized.isalnum():
        raise HistoricalDataValidationError(
            "Symbol must contain only letters and numbers."
        )
    return normalized


def _utc_datetime(value: datetime, label: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise HistoricalDataValidationError(
            f"{label} must be a timezone-aware datetime."
        )
    normalized = value.astimezone(timezone.utc)
    if normalized.microsecond % 1_000:
        raise HistoricalDataValidationError(
            f"{label} must have millisecond precision or coarser."
        )
    return normalized


def _datetime_to_milliseconds(value: datetime, label: str = "timestamp") -> int:
    normalized = _utc_datetime(value, label)
    elapsed = normalized - _UTC_EPOCH
    return (
        elapsed.days * 86_400_000
        + elapsed.seconds * 1_000
        + elapsed.microseconds // 1_000
    )


def _milliseconds_to_datetime(value: int) -> datetime:
    return _UTC_EPOCH + timedelta(milliseconds=value)


def _normalize_range(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    normalized_start = _utc_datetime(start, "start")
    normalized_end = _utc_datetime(end, "end")
    if normalized_start >= normalized_end:
        raise HistoricalDataValidationError("Historical range must satisfy start < end.")
    return normalized_start, normalized_end


def _expected_open_milliseconds(
    timeframe: str, start: datetime, end: datetime
) -> range:
    start_ms = _datetime_to_milliseconds(start, "start")
    end_ms = _datetime_to_milliseconds(end, "end")
    interval_ms = _timeframe_milliseconds(timeframe)
    first_open_ms = -(-start_ms // interval_ms) * interval_ms
    return range(first_open_ms, end_ms, interval_ms)


def _normalize_and_validate_candle(
    candle: Candle, *, symbol: str, timeframe: str
) -> Candle:
    if not isinstance(candle, Candle):
        raise HistoricalDataValidationError("Historical data contains a non-Candle row.")
    if candle.symbol != symbol:
        raise HistoricalDataValidationError(
            f"Candle symbol {candle.symbol!r} does not match {symbol!r}."
        )
    if candle.timeframe != timeframe:
        raise HistoricalDataValidationError(
            f"Candle timeframe {candle.timeframe!r} does not match {timeframe!r}."
        )

    open_time = _utc_datetime(candle.open_time, "candle open_time")
    close_time = _utc_datetime(candle.close_time, "candle close_time")
    open_ms = _datetime_to_milliseconds(open_time, "candle open_time")
    close_ms = _datetime_to_milliseconds(close_time, "candle close_time")
    interval_ms = _timeframe_milliseconds(timeframe)

    if open_ms % interval_ms:
        raise HistoricalDataValidationError(
            f"Candle open_time {open_time.isoformat()} is not on a {timeframe} boundary."
        )
    # Binance uses interval-end minus 1 ms. The exact next boundary is also
    # accepted so existing typed Candle producers remain interoperable.
    if close_ms not in {open_ms + interval_ms - 1, open_ms + interval_ms}:
        raise HistoricalDataValidationError(
            f"Candle at {open_time.isoformat()} has an invalid close_time."
        )

    prices = (candle.open, candle.high, candle.low, candle.close)
    if any(not math.isfinite(value) or value <= 0 for value in prices):
        raise HistoricalDataValidationError(
            f"Candle at {open_time.isoformat()} has a non-positive or non-finite price."
        )
    if not math.isfinite(candle.volume) or candle.volume < 0:
        raise HistoricalDataValidationError(
            f"Candle at {open_time.isoformat()} has invalid volume."
        )
    if (
        candle.high < max(candle.open, candle.close)
        or candle.low > min(candle.open, candle.close)
        or candle.low > candle.high
    ):
        raise HistoricalDataValidationError(
            f"Candle at {open_time.isoformat()} has inconsistent OHLC prices."
        )

    return Candle(
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        close_time=close_time,
        open=float(candle.open),
        high=float(candle.high),
        low=float(candle.low),
        close=float(candle.close),
        volume=float(candle.volume),
    )


def validate_historical_candles(
    candles: Iterable[Candle],
    *,
    symbol: str,
    timeframe: str,
    start: datetime | None = None,
    end: datetime | None = None,
    require_contiguous: bool = True,
) -> tuple[Candle, ...]:
    """Validate, UTC-normalize, and chronologically sort historical candles.

    When ``start`` and ``end`` are supplied they use strict ``[start, end)``
    candle-open semantics. Every timeframe boundary in that range must exist;
    missing data is reported and is never fabricated. Duplicate open timestamps
    always raise, even if their OHLC values happen to be identical.
    """

    normalized_symbol = _normalize_symbol(symbol)
    timeframe_delta(timeframe)
    if (start is None) != (end is None):
        raise HistoricalDataValidationError(
            "start and end must either both be provided or both be omitted."
        )

    normalized = [
        _normalize_and_validate_candle(
            candle, symbol=normalized_symbol, timeframe=timeframe
        )
        for candle in candles
    ]
    seen: set[int] = set()
    for candle in normalized:
        open_ms = _datetime_to_milliseconds(candle.open_time)
        if open_ms in seen:
            raise DuplicateCandleError(
                f"Duplicate {normalized_symbol} {timeframe} candle at "
                f"{candle.open_time.isoformat()}."
            )
        seen.add(open_ms)
    normalized.sort(key=lambda candle: candle.open_time)

    if start is not None and end is not None:
        normalized_start, normalized_end = _normalize_range(start, end)
        expected = _expected_open_milliseconds(
            timeframe, normalized_start, normalized_end
        )
        expected_set = set(expected)
        actual = [
            _datetime_to_milliseconds(candle.open_time) for candle in normalized
        ]
        unexpected = next((value for value in actual if value not in expected_set), None)
        if unexpected is not None:
            raise HistoricalDataValidationError(
                "Historical response included an out-of-range candle at "
                f"{_milliseconds_to_datetime(unexpected).isoformat()}."
            )
        if require_contiguous:
            actual_set = set(actual)
            missing = next((value for value in expected if value not in actual_set), None)
            if missing is not None:
                raise MissingCandleError(
                    f"Missing {normalized_symbol} {timeframe} candle at "
                    f"{_milliseconds_to_datetime(missing).isoformat()}; no data was fabricated."
                )
    elif require_contiguous and len(normalized) > 1:
        interval_ms = _timeframe_milliseconds(timeframe)
        for previous, current in zip(normalized, normalized[1:]):
            previous_ms = _datetime_to_milliseconds(previous.open_time)
            current_ms = _datetime_to_milliseconds(current.open_time)
            if current_ms - previous_ms != interval_ms:
                expected = _milliseconds_to_datetime(previous_ms + interval_ms)
                raise MissingCandleError(
                    f"Missing {normalized_symbol} {timeframe} candle at "
                    f"{expected.isoformat()}; no data was fabricated."
                )

    return tuple(normalized)


class BinanceHistoricalClient:
    """Download unauthenticated Binance spot candles with bounded retries.

    Only public ``/api/v3/klines`` data is read. ``opener`` and ``sleep`` are
    injectable so pagination and retry behavior can be tested without a network.
    Subclasses may alternatively override :meth:`_get_json`.
    """

    source = BINANCE_HISTORICAL_SOURCE
    display_source = "Binance public spot candles"
    PAGE_LIMIT = 1_000

    def __init__(
        self,
        *,
        base_url: str = "https://api.binance.com/api/v3",
        timeout_seconds: float = 10.0,
        max_retries: int = 4,
        backoff_seconds: float = 0.5,
        max_retry_delay_seconds: float = 60.0,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = _sleep,
    ) -> None:
        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise ValueError("timeout_seconds must be finite and positive.")
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative.")
        if backoff_seconds < 0 or not math.isfinite(backoff_seconds):
            raise ValueError("backoff_seconds must be finite and non-negative.")
        if max_retry_delay_seconds < 0 or not math.isfinite(max_retry_delay_seconds):
            raise ValueError(
                "max_retry_delay_seconds must be finite and non-negative."
            )
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds
        self._opener = opener
        self._sleep = sleep

    def fetch_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...]:
        """Return complete Binance candles whose opens fall in ``[start, end)``."""

        normalized_symbol = _normalize_symbol(symbol)
        normalized_start, normalized_end = _normalize_range(start, end)
        interval_ms = _timeframe_milliseconds(timeframe)
        expected = _expected_open_milliseconds(
            timeframe, normalized_start, normalized_end
        )
        if len(expected) == 0:
            return ()

        end_ms = _datetime_to_milliseconds(normalized_end, "end")
        cursor_ms = expected.start
        candles: list[Candle] = []
        seen: set[int] = set()

        while cursor_ms < end_ms:
            payload = self._get_json(
                {
                    "symbol": normalized_symbol,
                    "interval": timeframe,
                    "startTime": cursor_ms,
                    # Binance endTime is inclusive; our public contract is not.
                    "endTime": end_ms - 1,
                    "limit": self.PAGE_LIMIT,
                }
            )
            if not isinstance(payload, list):
                raise HistoricalDataValidationError(
                    "Binance returned an invalid historical-candle response."
                )
            if not payload:
                break

            page = [
                self._parse_candle(row, normalized_symbol, timeframe)
                for row in payload
            ]
            page_open_ms = [
                _datetime_to_milliseconds(candle.open_time) for candle in page
            ]
            for candle, open_ms in zip(page, page_open_ms):
                if open_ms in seen:
                    raise DuplicateCandleError(
                        f"Binance returned duplicate {normalized_symbol} {timeframe} "
                        f"candle at {candle.open_time.isoformat()}."
                    )
                seen.add(open_ms)
                candles.append(candle)

            next_cursor_ms = max(page_open_ms) + interval_ms
            if next_cursor_ms <= cursor_ms:
                raise HistoricalDataValidationError(
                    "Binance historical pagination made no chronological progress."
                )
            cursor_ms = next_cursor_ms

        return validate_historical_candles(
            candles,
            symbol=normalized_symbol,
            timeframe=timeframe,
            start=normalized_start,
            end=normalized_end,
        )

    # Friendly synonym for command-line callers and future connector interfaces.
    download = fetch_candles

    def _get_json(self, params: Mapping[str, object]) -> Any:
        url = f"{self.base_url}/klines?{urlencode(params)}"
        request = Request(
            url,
            headers={"User-Agent": "ALFRED-Trader-Backtest/2.0"},
        )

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
                    if isinstance(raw, bytes):
                        text = raw.decode("utf-8")
                    elif isinstance(raw, str):
                        text = raw
                    else:
                        raise HistoricalDataValidationError(
                            "Binance returned an unreadable historical response."
                        )
                    return json.loads(text)
                except (JSONDecodeError, UnicodeDecodeError) as exc:
                    raise HistoricalDataValidationError(
                        "Binance returned an unreadable historical response."
                    ) from exc
            except HTTPError as exc:
                retryable = exc.code in {418, 429} or 500 <= exc.code <= 599
                if not retryable or attempt >= self.max_retries:
                    detail = self._http_error_detail(exc)
                    raise HistoricalDataNetworkError(
                        f"Binance historical request failed with HTTP {exc.code}: {detail}"
                    ) from exc
                self._sleep(self._retry_delay(attempt, exc.headers))
            except (URLError, TimeoutError, socket.timeout) as exc:
                if attempt >= self.max_retries:
                    raise HistoricalDataNetworkError(
                        "Could not reach Binance historical market data after "
                        f"{attempt + 1} attempts."
                    ) from exc
                self._sleep(self._retry_delay(attempt, None))

        raise HistoricalDataNetworkError(
            "Binance historical request exhausted its retry budget."
        )

    def _retry_delay(
        self, attempt: int, headers: Mapping[str, str] | None
    ) -> float:
        retry_after = self._parse_retry_after(headers)
        delay = (
            retry_after
            if retry_after is not None
            else self.backoff_seconds * (2**attempt)
        )
        return min(max(delay, 0.0), self.max_retry_delay_seconds)

    @staticmethod
    def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
        if headers is None:
            return None
        value = headers.get("Retry-After")
        if value is None:
            return None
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
            detail = payload.get("msg") if isinstance(payload, dict) else None
        except (JSONDecodeError, UnicodeDecodeError, OSError):
            detail = None
        return str(detail or exc.reason or "unknown Binance error")

    @staticmethod
    def _parse_candle(row: Any, symbol: str, timeframe: str) -> Candle:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            raise HistoricalDataValidationError(
                "Binance returned a malformed historical candle."
            )
        try:
            open_ms = int(row[0])
            close_ms = int(row[6])
            candle = Candle(
                symbol=symbol,
                timeframe=timeframe,
                open_time=_milliseconds_to_datetime(open_ms),
                close_time=_milliseconds_to_datetime(close_ms),
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise HistoricalDataValidationError(
                "Binance returned a malformed historical candle."
            ) from exc
        return _normalize_and_validate_candle(
            candle, symbol=symbol, timeframe=timeframe
        )


class HistoricalCandleClient(Protocol):
    source: str

    def fetch_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...]: ...


class SQLiteHistoricalCandleStore:
    """A separate, incremental SQLite cache for immutable market candles.

    SQLite is deliberately used instead of Parquet in this MVP: it is in the
    Python standard library, needs no PyArrow dependency, provides a uniqueness
    constraint, and supports small incremental range queries. Callers should use
    a database path distinct from the paper-trading journal.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _create_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS historical_candles (
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    open_time_ms INTEGER NOT NULL,
                    close_time_ms INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    PRIMARY KEY (source, symbol, timeframe, open_time_ms)
                ) WITHOUT ROWID
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_historical_candle_range
                ON historical_candles (source, symbol, timeframe, open_time_ms)
                """
            )

    def add_candles(
        self, source: str, candles: Sequence[Candle]
    ) -> None:
        """Cache candles without silently replacing a prior raw observation."""

        if not source.strip():
            raise HistoricalDataValidationError("Historical source cannot be empty.")
        if not candles:
            return
        symbol = _normalize_symbol(candles[0].symbol)
        timeframe = candles[0].timeframe
        validated = validate_historical_candles(
            candles,
            symbol=symbol,
            timeframe=timeframe,
        )

        with self._connect() as connection:
            for candle in validated:
                values = self._candle_values(source, candle)
                existing = connection.execute(
                    """
                    SELECT close_time_ms, open, high, low, close, volume
                    FROM historical_candles
                    WHERE source = ? AND symbol = ? AND timeframe = ?
                      AND open_time_ms = ?
                    """,
                    values[:4],
                ).fetchone()
                if existing is not None:
                    observed = tuple(existing)
                    incoming = values[4:]
                    if observed != incoming:
                        raise HistoricalDataValidationError(
                            "Cached historical candle conflicts with a prior immutable "
                            f"observation at {candle.open_time.isoformat()}."
                        )
                    continue
                connection.execute(
                    """
                    INSERT INTO historical_candles (
                        source, symbol, timeframe, open_time_ms, close_time_ms,
                        open, high, low, close, volume
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )

    # Concise synonym for storage-adapter callers.
    put = add_candles

    def count_rows(self) -> int:
        """Return cached candle count without changing any stored evidence."""
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM historical_candles").fetchone()[0])

    @staticmethod
    def _candle_values(source: str, candle: Candle) -> tuple[object, ...]:
        return (
            source,
            candle.symbol,
            candle.timeframe,
            _datetime_to_milliseconds(candle.open_time),
            _datetime_to_milliseconds(candle.close_time),
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            candle.volume,
        )

    def load_range(
        self,
        source: str,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> tuple[Candle, ...]:
        """Load cached candles in chronological order using ``[start, end)``."""

        normalized_symbol = _normalize_symbol(symbol)
        normalized_start, normalized_end = _normalize_range(start, end)
        timeframe_delta(timeframe)
        start_ms = _datetime_to_milliseconds(normalized_start)
        end_ms = _datetime_to_milliseconds(normalized_end)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM historical_candles
                WHERE source = ? AND symbol = ? AND timeframe = ?
                  AND open_time_ms >= ? AND open_time_ms < ?
                ORDER BY open_time_ms ASC
                """,
                (source, normalized_symbol, timeframe, start_ms, end_ms),
            ).fetchall()
        candles = tuple(self._row_to_candle(row) for row in rows)
        return validate_historical_candles(
            candles,
            symbol=normalized_symbol,
            timeframe=timeframe,
            start=normalized_start,
            end=normalized_end,
            require_contiguous=False,
        )

    get = load_range

    @staticmethod
    def _row_to_candle(row: sqlite3.Row) -> Candle:
        return Candle(
            symbol=str(row["symbol"]),
            timeframe=str(row["timeframe"]),
            open_time=_milliseconds_to_datetime(int(row["open_time_ms"])),
            close_time=_milliseconds_to_datetime(int(row["close_time_ms"])),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )


class HistoricalDataService:
    """Serve complete ranges from cache, downloading only missing runs."""

    def __init__(
        self,
        store: SQLiteHistoricalCandleStore | str | Path,
        client: HistoricalCandleClient | None = None,
    ) -> None:
        self.store = (
            store
            if isinstance(store, SQLiteHistoricalCandleStore)
            else SQLiteHistoricalCandleStore(store)
        )
        self.client = client or BinanceHistoricalClient()

    def get_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[Candle, ...]:
        """Return a validated complete range; never synthesize missing candles."""

        normalized_symbol = _normalize_symbol(symbol)
        normalized_start, normalized_end = _normalize_range(start, end)
        expected = _expected_open_milliseconds(
            timeframe, normalized_start, normalized_end
        )
        if len(expected) == 0:
            return ()

        cached = self.store.load_range(
            self.client.source,
            normalized_symbol,
            timeframe,
            normalized_start,
            normalized_end,
        )
        cached_open_ms = {
            _datetime_to_milliseconds(candle.open_time) for candle in cached
        }
        missing = [value for value in expected if value not in cached_open_ms]

        if missing:
            interval_ms = _timeframe_milliseconds(timeframe)
            requested_end_ms = _datetime_to_milliseconds(normalized_end)
            for first_ms, last_ms in self._contiguous_runs(missing, interval_ms):
                run_start = _milliseconds_to_datetime(first_ms)
                run_end = _milliseconds_to_datetime(
                    min(last_ms + interval_ms, requested_end_ms)
                )
                downloaded = self.client.fetch_candles(
                    normalized_symbol, timeframe, run_start, run_end
                )
                self.store.add_candles(self.client.source, downloaded)

        result = self.store.load_range(
            self.client.source,
            normalized_symbol,
            timeframe,
            normalized_start,
            normalized_end,
        )
        return validate_historical_candles(
            result,
            symbol=normalized_symbol,
            timeframe=timeframe,
            start=normalized_start,
            end=normalized_end,
        )

    # Convenient name for backtest/UI callers.
    load = get_candles

    @staticmethod
    def _contiguous_runs(
        values: Sequence[int], interval_ms: int
    ) -> tuple[tuple[int, int], ...]:
        if not values:
            return ()
        runs: list[tuple[int, int]] = []
        first = previous = values[0]
        for value in values[1:]:
            if value != previous + interval_ms:
                runs.append((first, previous))
                first = value
            previous = value
        runs.append((first, previous))
        return tuple(runs)


# Clear compatibility names for callers that prefer explicit adapter/store terms.
BinanceHistoricalData = BinanceHistoricalClient
HistoricalCandleStore = SQLiteHistoricalCandleStore
