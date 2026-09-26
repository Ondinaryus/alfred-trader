from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from alfred_trader.derivatives.basis import basis_as_of, build_basis_records
from alfred_trader.derivatives.binance import BinancePerpetualHistoricalClient
from alfred_trader.derivatives.features import (
    DERIVATIVES_FEATURE_VERSION,
    build_derivatives_features,
)
from alfred_trader.derivatives.funding import (
    fetch_current_published_funding_estimate,
    published_estimate_as_of,
    published_estimates_as_of,
    realized_as_of,
)
from alfred_trader.derivatives.historical import DerivativesHistoricalDataService
from alfred_trader.derivatives.mark_price import (
    align_mark_price_candles,
    build_mark_price_records,
)
from alfred_trader.derivatives.models import (
    BINANCE_USDTM_SOURCE,
    BasisRecord,
    DatasetKind,
    FundingRateRecord,
    IndexPriceCandle,
    MarketType,
    MarkPriceCandle,
    PerpetualCandle,
    PublishedFundingEstimate,
    VersionedDataset,
    make_dataset_metadata,
)
from alfred_trader.derivatives.storage import SQLiteDerivativesStore
from alfred_trader.derivatives.validation import (
    DatasetConflictError,
    DerivativesValidationError,
    DuplicateDerivativeRecordError,
    MissingDerivativeRecordError,
    TimestampInversionError,
    milliseconds,
    validate_mark_price_candles,
    validate_perpetual_candles,
)


UTC = timezone.utc
START = datetime(2024, 1, 1, tzinfo=UTC)
RETRIEVED = datetime(2026, 9, 23, 9, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)


def perpetual(index: int, *, close: float | None = None) -> PerpetualCandle:
    opened = START + index * STEP
    price = 100.0 + index if close is None else close
    return PerpetualCandle(
        symbol="BTCUSDT",
        timeframe="5m",
        open_time=opened,
        close_time=opened + STEP - timedelta(milliseconds=1),
        open=price,
        high=price + 1.0,
        low=price - 1.0,
        close=price,
        volume=10.0,
    )


def mark(index: int, *, close: float | None = None) -> MarkPriceCandle:
    opened = START + index * STEP
    price = 100.0 + index if close is None else close
    return MarkPriceCandle(
        symbol="BTCUSDT",
        timeframe="5m",
        open_time=opened,
        close_time=opened + STEP - timedelta(milliseconds=1),
        open=price,
        high=price + 1.0,
        low=price - 1.0,
        close=price,
    )


def index(index_value: int, *, close: float | None = None) -> IndexPriceCandle:
    opened = START + index_value * STEP
    price = 99.0 + index_value if close is None else close
    return IndexPriceCandle(
        symbol="BTCUSDT",
        timeframe="5m",
        open_time=opened,
        close_time=opened + STEP - timedelta(milliseconds=1),
        open=price,
        high=price + 1.0,
        low=price - 1.0,
        close=price,
    )


def funding(hour: int, rate: float) -> FundingRateRecord:
    return FundingRateRecord(
        symbol="BTCUSDT",
        funding_time=START + timedelta(hours=hour),
        funding_rate=rate,
        mark_price_at_funding=100.0,
        source=BINANCE_USDTM_SOURCE,
        retrieved_at=RETRIEVED,
        dataset_version="derivatives-dataset-v1",
    )


def estimate(published_hour: int, target_hour: int, rate: float) -> PublishedFundingEstimate:
    return PublishedFundingEstimate(
        symbol="BTCUSDT",
        published_at=START + timedelta(hours=published_hour),
        funding_time=START + timedelta(hours=target_hour),
        predicted_funding_rate=rate,
        source=BINANCE_USDTM_SOURCE,
        retrieved_at=RETRIEVED,
        dataset_version="derivatives-dataset-v1",
    )


def test_candle_validation_rejects_timestamp_inversion_and_duplicates():
    with pytest.raises(TimestampInversionError):
        validate_perpetual_candles(
            (perpetual(1), perpetual(0)),
            symbol="BTCUSDT",
            timeframe="5m",
            require_contiguous=False,
            reject_inversions=True,
        )
    with pytest.raises(DuplicateDerivativeRecordError):
        validate_mark_price_candles(
            (mark(0), mark(0)),
            symbol="BTCUSDT",
            timeframe="5m",
            require_contiguous=False,
        )


def test_spot_and_perpetual_market_types_cannot_be_mixed():
    spot_mark = replace(mark(0), market_type=MarketType.SPOT)
    with pytest.raises(DerivativesValidationError, match="Spot and perpetual"):
        validate_mark_price_candles(
            (spot_mark,), symbol="BTCUSDT", timeframe="5m", require_contiguous=False
        )
    with pytest.raises(ValueError, match="PERPETUAL"):
        replace(perpetual(0), market_type=MarketType.SPOT)


def test_mark_alignment_is_exact_and_never_substitutes_trade_price():
    references = (perpetual(0), perpetual(1))
    aligned = align_mark_price_candles(references, (mark(0), mark(1)))
    assert tuple(item.open_time for item in aligned) == tuple(
        item.open_time for item in references
    )
    with pytest.raises(MissingDerivativeRecordError, match="not substituted"):
        align_mark_price_candles(references, (mark(0),))


def test_mark_and_index_alignment_uses_only_completed_matching_bars():
    records = build_mark_price_records((mark(0, close=101.0),), (index(0, close=100.0),))
    assert records[0].timestamp == mark(0).close_time
    assert records[0].mark_price == 101.0
    assert records[0].index_price == 100.0
    with pytest.raises(MissingDerivativeRecordError, match="Index price unavailable"):
        build_mark_price_records((mark(0), mark(1)), (index(0),))


def test_realized_funding_and_published_estimates_have_separate_clocks():
    at = START + timedelta(hours=12)
    assert realized_as_of((funding(8, 0.001), funding(16, 0.009)), at) == (
        funding(8, 0.001),
    )
    publications = (estimate(10, 16, 0.002), estimate(13, 16, 0.003))
    assert published_estimate_as_of(
        publications, at, START + timedelta(hours=16)
    ) == publications[0]
    assert published_estimates_as_of(publications, at) == (publications[0],)
    with pytest.raises(DerivativesValidationError, match="cannot be relabeled"):
        published_estimate_as_of((funding(8, 0.001),), at)  # type: ignore[arg-type]


def test_current_binance_premium_index_is_captured_as_published_estimate():
    class FakeClient:
        source = BINANCE_USDTM_SOURCE
        dataset_version = "derivatives-dataset-v1"

        def __init__(self):
            self.calls = []

        def _get_json(self, path, params):
            self.calls.append((path, params))
            return {
                "symbol": "BTCUSDT",
                "lastFundingRate": "0.00042",
                "nextFundingTime": milliseconds(START + timedelta(hours=8)),
            }

    client = FakeClient()
    record = fetch_current_published_funding_estimate(
        "btcusdt", client=client, clock=lambda: START + timedelta(hours=7)
    )
    assert client.calls == [("/fapi/v1/premiumIndex", {"symbol": "BTCUSDT"})]
    assert record.published_at == START + timedelta(hours=7)
    assert record.funding_time == START + timedelta(hours=8)
    assert record.predicted_funding_rate == pytest.approx(0.00042)


def test_basis_is_aligned_and_available_only_after_bar_close():
    records = build_basis_records(
        (perpetual(0, close=101.0),), (index(0, close=100.0),)
    )
    assert records[0].basis == pytest.approx(1.0)
    assert records[0].basis_pct == pytest.approx(0.01)
    assert basis_as_of(records, START + timedelta(minutes=4)) is None
    assert basis_as_of(records, START + STEP) == records[0]


def test_derivatives_features_are_versioned_and_ignore_future_realized_funding():
    mark_records = build_mark_price_records(
        (mark(0, close=101.0),), (index(0, close=100.0),)
    )
    at = START + timedelta(hours=12)
    common = dict(
        symbol="BTCUSDT",
        as_of=at,
        mark_price_records=mark_records,
        funding_rates=(funding(8, 0.001), funding(16, 0.009)),
        published_funding_estimates=(estimate(10, 16, 0.002),),
    )
    first = build_derivatives_features(**common)
    changed_future = build_derivatives_features(
        **{**common, "funding_rates": (funding(8, 0.001), funding(16, -0.5))}
    )
    assert first == changed_future
    assert first.feature_version == DERIVATIVES_FEATURE_VERSION
    assert first.last_realized_funding_rate == pytest.approx(0.001)
    assert first.published_funding_estimate == pytest.approx(0.002)
    assert first.basis_pct == pytest.approx(0.01)
    with pytest.raises(ValueError, match="Unsupported derivatives feature version"):
        build_derivatives_features(**common, feature_version="phase3-feature-v1")


def test_sqlite_dataset_fingerprint_is_immutable_and_tampering_is_detected(tmp_path):
    record = BasisRecord("BTCUSDT", START, 101.0, 100.0, 1.0, 0.01)
    metadata = make_dataset_metadata(
        dataset_id="basis-fixed",
        dataset_version="v1",
        kind=DatasetKind.BASIS,
        source=BINANCE_USDTM_SOURCE,
        symbol="BTCUSDT",
        timeframe="5m",
        start_time=START,
        end_time=START + STEP,
        retrieved_at=RETRIEVED,
        records=(record,),
    )
    dataset = VersionedDataset(metadata, (record,))
    store = SQLiteDerivativesStore(tmp_path / "derivatives.sqlite3")
    store.save_dataset(dataset)
    assert store.load_dataset("basis-fixed", "v1") == dataset

    changed = replace(record, perpetual_price=102.0, basis=2.0, basis_pct=0.02)
    changed_metadata = make_dataset_metadata(
        dataset_id="basis-fixed",
        dataset_version="v1",
        kind=DatasetKind.BASIS,
        source=BINANCE_USDTM_SOURCE,
        symbol="BTCUSDT",
        timeframe="5m",
        start_time=START,
        end_time=START + STEP,
        retrieved_at=RETRIEVED,
        records=(changed,),
    )
    with pytest.raises(DatasetConflictError):
        store.save_dataset(VersionedDataset(changed_metadata, (changed,)))

    with store._connect() as connection:
        connection.execute(
            "UPDATE derivative_dataset_rows SET payload_json = ?",
            (json.dumps({"tampered": True}),),
        )
    with pytest.raises(DerivativesValidationError, match="corrupt"):
        store.load_dataset("basis-fixed", "v1")


def test_historical_bundle_caches_each_exact_versioned_dataset_once(tmp_path):
    class FakeClient:
        source = "test_public_perpetual"
        dataset_version = "test-dataset-v1"

        def __init__(self):
            self.calls = {"perpetual": 0, "mark": 0, "index": 0, "funding": 0}

        def fetch_perpetual_candles(self, symbol, timeframe, start, end):
            self.calls["perpetual"] += 1
            return (perpetual(0), perpetual(1))

        def fetch_mark_price_candles(self, symbol, timeframe, start, end):
            self.calls["mark"] += 1
            return (mark(0), mark(1))

        def fetch_index_price_candles(self, symbol, timeframe, start, end):
            self.calls["index"] += 1
            return (index(0), index(1))

        def fetch_funding_rates(self, symbol, start, end):
            self.calls["funding"] += 1
            return (funding(0, 0.001),)

    client = FakeClient()
    service = DerivativesHistoricalDataService(
        tmp_path / "bundle.sqlite3", client, clock=lambda: RETRIEVED
    )
    first = service.get_bundle("btcusdt", "5m", START, START + 2 * STEP)
    second = service.get_bundle("BTCUSDT", "5m", START, START + 2 * STEP)
    assert first == second
    assert client.calls == {"perpetual": 1, "mark": 1, "index": 1, "funding": 1}
    assert tuple(item.kind for item in first.datasets) == (
        DatasetKind.PERPETUAL_CANDLES,
        DatasetKind.MARK_PRICE_CANDLES,
        DatasetKind.INDEX_PRICE_CANDLES,
        DatasetKind.FUNDING_RATES,
    )
    assert all(len(item.fingerprint) == 64 for item in first.datasets)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def close(self):
        return None


def _kline(opened: datetime, close: float) -> list[object]:
    opened_ms = milliseconds(opened)
    return [
        opened_ms,
        str(close),
        str(close + 1),
        str(close - 1),
        str(close),
        "10",
        opened_ms + 5 * 60_000 - 1,
    ]


def test_binance_kline_pagination_advances_without_overlap():
    calls: list[int] = []
    rows = [_kline(START + index_value * STEP, 100 + index_value) for index_value in range(3)]

    def opener(request, timeout):
        start_ms = int(parse_qs(urlparse(request.full_url).query)["startTime"][0])
        calls.append(start_ms)
        return _Response(rows[:2] if len(calls) == 1 else rows[2:])

    client = BinancePerpetualHistoricalClient(
        opener=opener, sleep=lambda _: None, clock=lambda: RETRIEVED
    )
    client.KLINE_LIMIT = 2
    result = client.fetch_perpetual_candles(
        "BTCUSDT", "5m", START, START + 3 * STEP
    )
    assert len(result) == 3
    assert calls == [milliseconds(START), milliseconds(START + 2 * STEP)]


def test_binance_pagination_rejects_duplicate_rows_across_pages():
    rows = [_kline(START + index_value * STEP, 100 + index_value) for index_value in range(2)]
    call_count = 0

    def opener(request, timeout):
        nonlocal call_count
        call_count += 1
        return _Response(rows if call_count == 1 else [rows[-1]])

    client = BinancePerpetualHistoricalClient(
        opener=opener, sleep=lambda _: None, clock=lambda: RETRIEVED
    )
    client.KLINE_LIMIT = 2
    with pytest.raises(DuplicateDerivativeRecordError):
        client.fetch_perpetual_candles("BTCUSDT", "5m", START, START + 3 * STEP)
