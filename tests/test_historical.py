from __future__ import annotations

import io
import json
import socket
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError

import pytest

from alfred_trader.domain import Candle
from alfred_trader.historical import (
    BINANCE_HISTORICAL_SOURCE,
    BinanceHistoricalClient,
    DuplicateCandleError,
    HistoricalDataNetworkError,
    HistoricalDataService,
    HistoricalDataValidationError,
    MissingCandleError,
    SQLiteHistoricalCandleStore,
    validate_historical_candles,
)


UTC = timezone.utc
START = datetime(2024, 1, 1, tzinfo=UTC)
FIVE_MINUTES = timedelta(minutes=5)
FIVE_MINUTES_MS = 5 * 60 * 1_000


def _milliseconds(value: datetime) -> int:
    return int(value.timestamp() * 1_000)


def _row(index: int, *, start: datetime = START) -> list[object]:
    open_ms = _milliseconds(start) + index * FIVE_MINUTES_MS
    price = 100.0 + index
    return [
        open_ms,
        str(price),
        str(price + 2.0),
        str(price - 2.0),
        str(price + 1.0),
        "10.5",
        open_ms + FIVE_MINUTES_MS - 1,
    ]


def _candle(index: int, *, start: datetime = START) -> Candle:
    return BinanceHistoricalClient._parse_candle(_row(index, start=start), "BTCUSDT", "5m")


class PageClient(BinanceHistoricalClient):
    def __init__(self, rows: list[list[object]]) -> None:
        super().__init__()
        self.rows = rows
        self.params: list[dict[str, object]] = []

    def _get_json(self, params):
        self.params.append(dict(params))
        start_ms = int(params["startTime"])
        end_ms = int(params["endTime"])
        eligible = [row for row in self.rows if start_ms <= int(row[0]) <= end_ms]
        return eligible[: int(params["limit"])]


def test_downloader_sorts_candles_chronologically():
    client = PageClient([_row(2), _row(0), _row(1)])

    candles = client.fetch_candles("btcusdt", "5m", START, START + 3 * FIVE_MINUTES)

    assert [candle.open_time for candle in candles] == [
        START,
        START + FIVE_MINUTES,
        START + 2 * FIVE_MINUTES,
    ]


def test_downloader_rejects_duplicate_candles_explicitly():
    client = PageClient([_row(0), _row(0)])

    with pytest.raises(DuplicateCandleError, match="duplicate"):
        client.fetch_candles("BTCUSDT", "5m", START, START + FIVE_MINUTES)


def test_downloader_rejects_missing_candles_without_fabricating():
    client = PageClient([_row(0), _row(2)])

    with pytest.raises(MissingCandleError, match="Missing.*00:05:00"):
        client.fetch_candles("BTCUSDT", "5m", START, START + 3 * FIVE_MINUTES)


def test_downloader_paginates_at_binance_limit_with_exclusive_end():
    rows = [_row(index) for index in range(1_001)]
    client = PageClient(rows)
    end = START + 1_001 * FIVE_MINUTES

    candles = client.fetch_candles("BTCUSDT", "5m", START, end)

    assert len(candles) == 1_001
    assert len(client.params) == 2
    assert client.params[0]["limit"] == 1_000
    assert client.params[0]["endTime"] == _milliseconds(end) - 1
    assert client.params[1]["startTime"] == _milliseconds(START) + 1_000 * FIVE_MINUTES_MS


def test_timezone_aware_non_utc_range_is_normalized_to_utc():
    turkey = timezone(timedelta(hours=3))
    local_start = datetime(2024, 1, 1, 3, 0, tzinfo=turkey)
    client = PageClient([_row(0)])

    candles = client.fetch_candles(
        "BTCUSDT", "5m", local_start, local_start + FIVE_MINUTES
    )

    assert client.params[0]["startTime"] == _milliseconds(START)
    assert candles[0].open_time == START
    assert candles[0].open_time.tzinfo is UTC


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda row: row.__setitem__(2, "99"), "inconsistent OHLC"),
        (lambda row: row.__setitem__(5, "-1"), "invalid volume"),
        (
            lambda row: row.__setitem__(6, int(row[0]) + 1_000),
            "invalid close_time",
        ),
    ],
)
def test_malformed_ohlc_volume_and_timestamps_are_rejected(mutate, message):
    row = _row(0)
    mutate(row)

    with pytest.raises(HistoricalDataValidationError, match=message):
        BinanceHistoricalClient._parse_candle(row, "BTCUSDT", "5m")


class FakeResponse:
    def __init__(self, payload: object) -> None:
        self.payload = json.dumps(payload).encode("utf-8")
        self.closed = False

    def read(self) -> bytes:
        return self.payload

    def close(self) -> None:
        self.closed = True


def test_unreadable_response_is_reported_as_historical_validation_error():
    response = FakeResponse(None)
    response.payload = b"\xff"
    client = BinanceHistoricalClient(opener=lambda request, timeout: response)

    with pytest.raises(HistoricalDataValidationError, match="unreadable"):
        client.fetch_candles("BTCUSDT", "5m", START, START + FIVE_MINUTES)


def test_temporary_network_and_rate_limit_errors_retry_with_backoff_and_retry_after():
    outcomes: list[object] = [
        URLError("temporary"),
        HTTPError(
            url="https://api.binance.com/api/v3/klines",
            code=429,
            msg="rate limited",
            hdrs={"Retry-After": "3"},
            fp=io.BytesIO(b'{"msg":"slow down"}'),
        ),
        FakeResponse([_row(0)]),
    ]
    attempts: list[str] = []
    delays: list[float] = []

    def opener(request, *, timeout):
        attempts.append(request.full_url)
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    client = BinanceHistoricalClient(
        opener=opener,
        sleep=delays.append,
        max_retries=3,
        backoff_seconds=0.25,
    )

    candles = client.fetch_candles("BTCUSDT", "5m", START, START + FIVE_MINUTES)

    assert len(candles) == 1
    assert len(attempts) == 3
    assert delays == [0.25, 3.0]


def test_retries_are_bounded_when_service_stays_unavailable():
    attempts = 0
    delays: list[float] = []

    def opener(request, *, timeout):
        nonlocal attempts
        attempts += 1
        raise socket.timeout("still unavailable")

    client = BinanceHistoricalClient(
        opener=opener,
        sleep=delays.append,
        max_retries=2,
        backoff_seconds=0.1,
    )

    with pytest.raises(HistoricalDataNetworkError, match="after 3 attempts"):
        client.fetch_candles("BTCUSDT", "5m", START, START + FIVE_MINUTES)

    assert attempts == 3
    assert delays == [0.1, 0.2]


def test_validator_sorts_but_never_silently_removes_duplicates():
    sorted_candles = validate_historical_candles(
        [_candle(1), _candle(0)], symbol="BTCUSDT", timeframe="5m"
    )
    assert [item.open_time for item in sorted_candles] == [START, START + FIVE_MINUTES]

    with pytest.raises(DuplicateCandleError):
        validate_historical_candles(
            [_candle(0), _candle(0)], symbol="BTCUSDT", timeframe="5m"
        )


class RecordingClient:
    source = BINANCE_HISTORICAL_SOURCE

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, datetime, datetime]] = []

    def fetch_candles(self, symbol, timeframe, start, end):
        self.calls.append((symbol, timeframe, start, end))
        count = int((end - start) / FIVE_MINUTES)
        offset = int((start - START) / FIVE_MINUTES)
        return tuple(_candle(offset + index) for index in range(count))


def test_complete_cache_range_is_reused_without_network(tmp_path):
    client = RecordingClient()
    service = HistoricalDataService(tmp_path / "history.sqlite3", client)
    end = START + 4 * FIVE_MINUTES

    first = service.get_candles("BTCUSDT", "5m", START, end)
    second = service.get_candles("BTCUSDT", "5m", START, end)

    assert first == second
    assert len(first) == 4
    assert len(client.calls) == 1


def test_service_downloads_only_contiguous_missing_cache_runs(tmp_path):
    store = SQLiteHistoricalCandleStore(tmp_path / "history.sqlite3")
    store.add_candles(BINANCE_HISTORICAL_SOURCE, [_candle(0), _candle(1)])
    store.add_candles(BINANCE_HISTORICAL_SOURCE, [_candle(4)])
    client = RecordingClient()
    service = HistoricalDataService(store, client)

    candles = service.get_candles(
        "BTCUSDT", "5m", START, START + 5 * FIVE_MINUTES
    )

    assert len(candles) == 5
    assert client.calls == [
        (
            "BTCUSDT",
            "5m",
            START + 2 * FIVE_MINUTES,
            START + 4 * FIVE_MINUTES,
        )
    ]


def test_cache_refuses_conflicting_observation_for_same_candle(tmp_path):
    store = SQLiteHistoricalCandleStore(tmp_path / "history.sqlite3")
    original = _candle(0)
    conflicting = Candle(
        symbol=original.symbol,
        timeframe=original.timeframe,
        open_time=original.open_time,
        close_time=original.close_time,
        open=original.open,
        high=original.high + 1,
        low=original.low,
        close=original.close,
        volume=original.volume,
    )
    store.add_candles(BINANCE_HISTORICAL_SOURCE, [original])

    with pytest.raises(HistoricalDataValidationError, match="conflicts"):
        store.add_candles(BINANCE_HISTORICAL_SOURCE, [conflicting])
