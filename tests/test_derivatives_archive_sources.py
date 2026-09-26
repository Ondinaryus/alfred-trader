import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from alfred_trader.derivatives.archive import (
    ArchiveResult,
    ArchiveRun,
    ArchiveRunStatus,
    ArchiveStream,
    DerivativesArchiveJob,
    DerivativesArchiveStore,
    archive_records_fingerprint,
)
from alfred_trader.derivatives.binance_intelligence import (
    BinanceDerivativesIntelligenceClient,
)
from alfred_trader.derivatives.events import (
    DataQualityStatus,
    DerivativesEventMetadata,
)
from alfred_trader.derivatives.models import BINANCE_USDTM_SOURCE, MarketType
from alfred_trader.derivatives.positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    CrowdingState,
    FlowState,
    OpenInterestRecord,
    PositioningRatioFamily,
    PositioningRatioRecord,
    ResearchDataBatch,
    TakerBuySellRecord,
    TrendState,
    build_open_interest_features,
    build_positioning_features,
    build_taker_flow_features,
)
from alfred_trader.derivatives.transport import (
    BinancePublicRestTransport,
    RateLimitPolicy,
    SlidingWindowRateLimiter,
)
from alfred_trader.derivatives.validation import (
    DatasetConflictError,
    DuplicateDerivativeRecordError,
    TimestampInversionError,
)


NOW = datetime(2026, 9, 23, 12, tzinfo=timezone.utc)
START = NOW - timedelta(hours=2)


def ms(value: datetime) -> int:
    return int(value.timestamp() * 1_000)


def metadata(
    event_type: str,
    at: datetime,
    *,
    available_at: datetime | None = None,
    dataset_id: str | None = None,
) -> DerivativesEventMetadata:
    return DerivativesEventMetadata(
        source=BINANCE_USDTM_SOURCE,
        symbol="btcusdt",
        market_type=MarketType.PERPETUAL,
        event_type=event_type,
        event_time=at,
        received_time=NOW,
        stored_time=NOW,
        point_in_time_available_at=available_at or at,
        dataset_id=dataset_id,
        dataset_version=(
            DERIVATIVES_INTELLIGENCE_DATASET_VERSION
            if dataset_id is not None
            else None
        ),
    )


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get_json(self, path, params, *, weight=1):
        self.calls.append((path, params, weight))
        if not self.responses:
            raise AssertionError("Unexpected transport call")
        return self.responses.pop(0)


def test_common_event_metadata_normalizes_identity_and_gates_availability():
    item = metadata("open_interest_history", START, available_at=START + timedelta(minutes=5))
    assert item.symbol == "BTCUSDT"
    assert item.event_type == "OPEN_INTEREST_HISTORY"
    assert not item.available_as_of(START + timedelta(minutes=4, seconds=59))
    assert item.available_as_of(START + timedelta(minutes=5))


def test_common_event_metadata_rejects_spot_bad_clocks_and_partial_lineage():
    common = dict(
        source="source",
        symbol="BTCUSDT",
        event_type="TEST",
        event_time=START,
        received_time=NOW,
        stored_time=NOW,
        point_in_time_available_at=START,
    )
    with pytest.raises(ValueError, match="PERPETUAL"):
        DerivativesEventMetadata(market_type=MarketType.SPOT, **common)
    with pytest.raises(ValueError, match="received_time"):
        DerivativesEventMetadata(
            market_type=MarketType.PERPETUAL,
            **{**common, "received_time": NOW + timedelta(seconds=1)},
        )
    with pytest.raises(ValueError, match="both be set"):
        DerivativesEventMetadata(
            market_type=MarketType.PERPETUAL, dataset_id="only-id", **common
        )


def test_current_open_interest_is_available_only_when_received():
    event_time = NOW - timedelta(milliseconds=100)
    transport = FakeTransport(
        [{"symbol": "BTCUSDT", "openInterest": "10659.509", "time": ms(event_time)}]
    )
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    result = client.fetch_current_open_interest("btcusdt")
    assert result.open_interest == pytest.approx(10659.509)
    assert result.open_interest_value is None
    assert result.metadata.point_in_time_available_at == NOW
    assert transport.calls[0][0] == "/fapi/v1/openInterest"


def test_open_interest_history_paginates_and_marks_source_retention_clipping():
    old_start = NOW - timedelta(days=35)
    effective_start = NOW - timedelta(days=30)
    rows = [
        {
            "symbol": "BTCUSDT",
            "sumOpenInterest": str(100 + index),
            "sumOpenInterestValue": str(1000 + index),
            "timestamp": ms(effective_start + timedelta(minutes=5 * (index + 1))),
        }
        for index in range(3)
    ]
    transport = FakeTransport([rows[1:], rows[:1]])
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    client.limit = 2
    batch = client.fetch_open_interest_history(
        "BTCUSDT", "5m", old_start, NOW
    )
    assert batch.row_count == 3
    assert batch.quality_status is DataQualityStatus.SOURCE_LIMITED
    assert batch.effective_start == effective_start
    assert len(transport.calls) == 2
    first_query = transport.calls[0][1]
    second_query = transport.calls[1][1]
    assert first_query["startTime"] == ms(effective_start)
    assert first_query["endTime"] == ms(NOW) - 1
    assert second_query["startTime"] == ms(effective_start)
    assert second_query["endTime"] == rows[1]["timestamp"] - 1


def test_interval_entirely_before_retention_is_explicit_and_not_requested():
    transport = FakeTransport([])
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    batch = client.fetch_open_interest_history(
        "BTCUSDT", "5m", NOW - timedelta(days=50), NOW - timedelta(days=40)
    )
    assert batch.records == ()
    assert batch.quality_status is DataQualityStatus.SOURCE_LIMITED
    assert "latest-30-day" in batch.notes[0]
    assert transport.calls == []


def test_duplicate_and_out_of_order_periodic_rows_are_rejected():
    row = {
        "symbol": "BTCUSDT",
        "sumOpenInterest": "100",
        "sumOpenInterestValue": "1000",
        "timestamp": ms(START + timedelta(minutes=5)),
    }
    duplicate_client = BinanceDerivativesIntelligenceClient(
        transport=FakeTransport([[row, row]]), clock=lambda: NOW
    )
    with pytest.raises(DuplicateDerivativeRecordError):
        duplicate_client.fetch_open_interest_history("BTCUSDT", "5m", START, NOW)

    later = {**row, "timestamp": ms(START + timedelta(minutes=10))}
    inverted_client = BinanceDerivativesIntelligenceClient(
        transport=FakeTransport([[later, row]]), clock=lambda: NOW
    )
    with pytest.raises(TimestampInversionError):
        inverted_client.fetch_open_interest_history("BTCUSDT", "5m", START, NOW)


def test_taker_interval_is_not_available_at_its_start_timestamp():
    row_time = START
    transport = FakeTransport(
        [[{"buySellRatio": "1.5", "buyVol": "15", "sellVol": "10", "timestamp": ms(row_time)}]]
    )
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    batch = client.fetch_taker_buy_sell_history("BTCUSDT", "5m", START, NOW)
    record = batch.records[0]
    assert record.metadata.event_time == row_time
    assert record.metadata.point_in_time_available_at == row_time + timedelta(minutes=5)
    assert not record.metadata.available_as_of(row_time + timedelta(minutes=4))


def test_incomplete_taker_interval_is_excluded_and_reported_partial():
    row_time = NOW - timedelta(minutes=4)
    transport = FakeTransport(
        [[{"buySellRatio": "1.5", "buyVol": "15", "sellVol": "10", "timestamp": ms(row_time)}]]
    )
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    batch = client.fetch_taker_buy_sell_history(
        "BTCUSDT", "5m", NOW - timedelta(minutes=10), NOW
    )
    assert batch.records == ()
    assert batch.quality_status is DataQualityStatus.PARTIAL
    assert "unfinished" in batch.notes[0]


@pytest.mark.parametrize(
    "family",
    (
        PositioningRatioFamily.TOP_TRADER_ACCOUNTS,
        PositioningRatioFamily.TOP_TRADER_POSITIONS,
    ),
)
def test_top_trader_ratio_sources_are_unavailable_without_api_keys(family):
    transport = FakeTransport([])
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    batch = client.fetch_positioning_history(
        "BTCUSDT", "5m", START, NOW, family=family
    )
    assert batch.quality_status is DataQualityStatus.UNAVAILABLE
    assert batch.records == ()
    assert "X-MBX-APIKEY" in batch.notes[0]
    assert transport.calls == []


@pytest.mark.parametrize(
    ("family", "expected_type"),
    (
        (PositioningRatioFamily.GLOBAL_ACCOUNTS, "GLOBAL_LONG_SHORT_ACCOUNT_RATIO"),
        (
            PositioningRatioFamily.TOP_TRADER_ACCOUNTS,
            "TOP_TRADER_LONG_SHORT_ACCOUNT_RATIO",
        ),
        (
            PositioningRatioFamily.TOP_TRADER_POSITIONS,
            "TOP_TRADER_LONG_SHORT_POSITION_RATIO",
        ),
    ),
)
def test_all_positioning_families_have_distinct_typed_records(family, expected_type):
    rows = [
        {
            "symbol": "BTCUSDT",
            "longShortRatio": "1.5",
            "longAccount": "0.6",
            "shortAccount": "0.4",
            "timestamp": ms(START),
        }
    ]
    result = BinanceDerivativesIntelligenceClient.parse_positioning_rows(
        rows,
        symbol="BTCUSDT",
        period="5m",
        family=family,
        retrieved_at=NOW,
    )
    assert result[0].family is family
    assert result[0].metadata.event_type == expected_type


def test_global_positioning_fetch_uses_public_endpoint():
    row = {
        "symbol": "BTCUSDT",
        "longShortRatio": "1.5",
        "longAccount": "0.6",
        "shortAccount": "0.4",
        "timestamp": ms(START + timedelta(minutes=5)),
    }
    transport = FakeTransport([[row]])
    client = BinanceDerivativesIntelligenceClient(
        transport=transport, clock=lambda: NOW
    )
    batch = client.fetch_positioning_history(
        "BTCUSDT",
        "5m",
        START,
        NOW,
        family=PositioningRatioFamily.GLOBAL_ACCOUNTS,
    )
    assert batch.quality_status is DataQualityStatus.VALID
    assert batch.records[0].long_short_ratio == pytest.approx(1.5)
    assert transport.calls[0][0] == "/futures/data/globalLongShortAccountRatio"


def test_open_interest_features_are_point_in_time_and_future_changes_do_not_leak():
    records = (
        OpenInterestRecord(metadata("OPEN_INTEREST_HISTORY", START), 100, 1000, "5m"),
        OpenInterestRecord(
            metadata("OPEN_INTEREST_HISTORY", START + timedelta(minutes=5)),
            110,
            1100,
            "5m",
        ),
        OpenInterestRecord(
            metadata("OPEN_INTEREST_HISTORY", START + timedelta(minutes=10)),
            90,
            900,
            "5m",
        ),
    )
    as_of = START + timedelta(minutes=5)
    first = build_open_interest_features(records, symbol="BTCUSDT", as_of=as_of)
    changed_future = replace(records[-1], open_interest=10000)
    second = build_open_interest_features(
        (*records[:-1], changed_future), symbol="BTCUSDT", as_of=as_of
    )
    assert first == second
    assert first.change_pct == pytest.approx(0.1)
    assert first.state is TrendState.RISING


def test_open_interest_feature_acceleration_and_unavailable_state():
    empty = build_open_interest_features((), symbol="BTCUSDT", as_of=NOW)
    assert empty.state is TrendState.UNAVAILABLE
    records = tuple(
        OpenInterestRecord(
            metadata("OPEN_INTEREST_HISTORY", START + timedelta(minutes=5 * index)),
            value,
            value * 10,
            "5m",
        )
        for index, value in enumerate((100, 102, 107))
    )
    features = build_open_interest_features(records, symbol="BTCUSDT", as_of=NOW)
    assert features.acceleration == pytest.approx(3)


def test_taker_flow_features_preserve_signed_imbalance_and_state():
    records = (
        TakerBuySellRecord(
            metadata("TAKER_BUY_SELL_VOLUME", START), "5m", 10, 10, 1
        ),
        TakerBuySellRecord(
            metadata("TAKER_BUY_SELL_VOLUME", START + timedelta(minutes=5)),
            "5m",
            18,
            12,
            1.5,
        ),
    )
    features = build_taker_flow_features(records, symbol="BTCUSDT", as_of=NOW)
    assert features.net_aggressive_volume == pytest.approx(6)
    assert features.imbalance == pytest.approx(0.2)
    assert features.imbalance_change == pytest.approx(0.2)
    assert features.state is FlowState.BUY_DOMINANT


def test_positioning_crowding_is_family_specific():
    record = PositioningRatioRecord(
        metadata("TOP_TRADER_LONG_SHORT_POSITION_RATIO", START),
        PositioningRatioFamily.TOP_TRADER_POSITIONS,
        "5m",
        0.65,
        0.35,
        0.65 / 0.35,
    )
    top = build_positioning_features(
        (record,),
        symbol="BTCUSDT",
        family=PositioningRatioFamily.TOP_TRADER_POSITIONS,
        as_of=NOW,
    )
    global_features = build_positioning_features(
        (record,),
        symbol="BTCUSDT",
        family=PositioningRatioFamily.GLOBAL_ACCOUNTS,
        as_of=NOW,
    )
    assert top.crowding_state is CrowdingState.LONG_CROWDED
    assert global_features.crowding_state is CrowdingState.UNAVAILABLE


def test_sliding_window_rate_limiter_waits_for_capacity():
    now = [0.0]
    sleeps = []

    def clock():
        return now[0]

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    limiter = SlidingWindowRateLimiter(
        RateLimitPolicy(max_weight=2, window_seconds=10), clock=clock, sleep=sleep
    )
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()
    assert sleeps == [10.0]


class Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def close(self):
        return None


def test_public_transport_uses_get_without_api_key_and_rejects_trading_routes():
    captured = []

    def opener(request, timeout):
        captured.append(request)
        return Response({"ok": True})

    transport = BinancePublicRestTransport(opener=opener, sleep=lambda _: None)
    assert transport.get_json("/fapi/v1/openInterest", {"symbol": "BTCUSDT"}) == {
        "ok": True
    }
    request = captured[0]
    assert request.method == "GET"
    assert request.get_header("X-mbx-apikey") is None
    assert parse_qs(urlparse(request.full_url).query)["symbol"] == ["BTCUSDT"]
    with pytest.raises(ValueError, match="Authenticated"):
        transport.get_json("/fapi/v1/order", {})


class FakeArchiveClient:
    source = BINANCE_USDTM_SOURCE
    dataset_version = DERIVATIVES_INTELLIGENCE_DATASET_VERSION

    def __init__(self, records, quality=DataQualityStatus.VALID):
        self.records = tuple(records)
        self.quality = quality
        self.calls = 0

    def fetch_open_interest_history(self, symbol, period, start, end):
        self.calls += 1
        return ResearchDataBatch(
            self.records,
            start,
            end,
            start,
            end,
            self.quality,
            30,
            ("source limited",) if self.quality is DataQualityStatus.SOURCE_LIMITED else (),
        )


def test_archive_job_is_durable_fingerprinted_and_idempotent(tmp_path):
    records = (
        OpenInterestRecord(metadata("OPEN_INTEREST_HISTORY", START), 100, 1000, "5m"),
    )
    client = FakeArchiveClient(records)
    store = DerivativesArchiveStore(tmp_path / "archive.sqlite3")
    job = DerivativesArchiveJob(store, client=client, clock=lambda: NOW)
    kwargs = dict(
        symbol="BTCUSDT",
        stream=ArchiveStream.OPEN_INTEREST_HISTORY,
        period="5m",
        start=START,
        end=NOW,
    )
    first = job.run(**kwargs)
    second = job.run(**kwargs)
    assert client.calls == 1
    assert not first.idempotent_replay
    assert second.idempotent_replay
    assert first.run.fingerprint == archive_records_fingerprint(first.records)
    assert first.records[0].metadata.dataset_id == first.run.dataset_id
    assert store.load(first.run.run_id).records == first.records


def test_archive_payload_tampering_is_detected(tmp_path):
    records = (
        OpenInterestRecord(metadata("OPEN_INTEREST_HISTORY", START), 100, 1000, "5m"),
    )
    store = DerivativesArchiveStore(tmp_path / "archive.sqlite3")
    result = DerivativesArchiveJob(
        store, client=FakeArchiveClient(records), clock=lambda: NOW
    ).run(
        symbol="BTCUSDT",
        stream=ArchiveStream.OPEN_INTEREST_HISTORY,
        period="5m",
        start=START,
        end=NOW,
    )
    with store._connect() as connection:
        connection.execute(
            "UPDATE derivatives_archive_events SET payload_json = ?",
            ('{"tampered":true}',),
        )
    with pytest.raises(DatasetConflictError, match="corrupt"):
        store.load(result.run.run_id)


def test_archive_run_conflicting_immutable_evidence_is_rejected(tmp_path):
    records = (
        OpenInterestRecord(
            metadata("OPEN_INTEREST_HISTORY", START, dataset_id="fixed"),
            100,
            1000,
            "5m",
        ),
    )
    store = DerivativesArchiveStore(tmp_path / "archive.sqlite3")
    fingerprint = archive_records_fingerprint(records)
    run = ArchiveRun(
        "run-fixed",
        "fixed",
        DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
        BINANCE_USDTM_SOURCE,
        "BTCUSDT",
        MarketType.PERPETUAL,
        ArchiveStream.OPEN_INTEREST_HISTORY,
        "5m",
        START,
        NOW,
        START,
        NOW,
        NOW,
        NOW,
        ArchiveRunStatus.COMPLETE,
        DataQualityStatus.VALID,
        1,
        fingerprint,
    )
    store.save(ArchiveResult(run, records))
    changed_records = (replace(records[0], open_interest=999),)
    changed_run = replace(
        run, fingerprint=archive_records_fingerprint(changed_records)
    )
    with pytest.raises(DatasetConflictError):
        store.save(ArchiveResult(changed_run, changed_records))


def test_archive_health_reports_start_gaps_and_source_limitations(tmp_path):
    records = (
        OpenInterestRecord(metadata("OPEN_INTEREST_HISTORY", START), 100, 1000, "5m"),
        OpenInterestRecord(
            metadata("OPEN_INTEREST_HISTORY", START + timedelta(minutes=10)),
            101,
            1001,
            "5m",
        ),
    )
    store = DerivativesArchiveStore(tmp_path / "archive.sqlite3")
    DerivativesArchiveJob(
        store,
        client=FakeArchiveClient(records, DataQualityStatus.SOURCE_LIMITED),
        clock=lambda: NOW,
    ).run(
        symbol="BTCUSDT",
        stream=ArchiveStream.OPEN_INTEREST_HISTORY,
        period="5m",
        start=START,
        end=NOW,
    )
    health = store.health(
        symbol="BTCUSDT", stream=ArchiveStream.OPEN_INTEREST_HISTORY, period="5m"
    )
    assert health.archive_start_time == NOW
    assert health.latest_event_time == START + timedelta(minutes=10)
    assert health.source_limited_run_count == 1
    assert health.gap_count == 1
    assert health.duplicate_event_count == 0
