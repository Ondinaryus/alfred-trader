from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from alfred_trader.derivatives import collectors
from alfred_trader.derivatives import service as service_module
from alfred_trader.derivatives.archive import (
    ArchiveRunStatus,
    ArchiveStream,
    DerivativesArchiveJob,
    DerivativesArchiveStore,
)
from alfred_trader.derivatives.binance_intelligence import (
    BINANCE_RESEARCH_RETENTION_DAYS,
)
from alfred_trader.derivatives.collectors import main as collectors_main
from alfred_trader.derivatives.events import (
    DataQualityStatus,
    DerivativesEventMetadata,
)
from alfred_trader.derivatives.models import BINANCE_USDTM_SOURCE, MarketType
from alfred_trader.derivatives.operations import (
    ArchiveOperationsStore,
    CollectorCheckpoint,
    CollectorHeartbeat,
    CollectorMode,
    CollectorStatus,
    DataGap,
    FeedHealth,
    GapReason,
    GapRecoveryStatus,
    RuntimeState,
)
from alfred_trader.derivatives.orderbook import BookSyncState
from alfred_trader.derivatives.positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    ResearchDataBatch,
    TakerBuySellRecord,
)
from alfred_trader.derivatives.raw_archive import (
    PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
    RAW_ARCHIVE_DATASET_VERSION,
    ParquetRawArchive,
    RawArchiveEvent,
    RawStream,
)
from alfred_trader.derivatives.service import (
    ArchiveServiceConfig,
    ArchiveWatchdog,
    ContinuousDerivativesArchiveService,
    CycleCollectionResult,
    DEFAULT_STREAMS,
    _utc,
)
from alfred_trader.derivatives.streaming import (
    PublicStreamKind,
    StreamCoverageGap,
    StreamRunResult,
    public_stream_url,
)
from alfred_trader.derivatives.validation import DerivativesNetworkError


UTC = timezone.utc
T0 = datetime(2026, 9, 23, 12, tzinfo=UTC)


def test_service_clock_boundaries_are_normalized_to_milliseconds():
    value = datetime(2026, 9, 23, 12, 0, 0, 123456, tzinfo=UTC)
    assert _utc(value) == datetime(2026, 9, 23, 12, 0, 0, 123000, tzinfo=UTC)


def _event(sequence=1):
    return RawArchiveEvent(
        "BINANCE_USDTM_PUBLIC", "BTCUSDT", MarketType.PERPETUAL,
        RawStream.AGGREGATE_TRADE, T0, T0, T0, T0,
        {"a": sequence, "p": "1", "q": "1", "m": False}, sequence,
        DataQualityStatus.VALID,
    )


def _stores(tmp_path, clock=lambda: T0):
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=clock)
    low = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    raw = ParquetRawArchive(tmp_path / "raw", clock=clock)
    return operations, low, raw


def _cycle(start=T0, **changes):
    values = dict(
        started_at=start, ended_at=start + timedelta(seconds=1),
        last_successful_timestamps={"BTCUSDT:OI": start.isoformat()},
        last_aggregate_trade_ids={"BTCUSDT": 10},
        orderbook_sequences={"BTCUSDT": 20},
        partition_state={"BTCUSDT:AGG": "part-1"},
        last_events={"BTCUSDT:AGG": start.isoformat()},
        events_received=2, events_written=2,
    )
    values.update(changes)
    return CycleCollectionResult(**values)


def test_once_service_persists_checkpoint_and_releases_lease(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.ONCE, duration_seconds=0),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-test", cycle_runner=lambda _: _cycle(),
        clock=lambda: T0 + timedelta(seconds=2),
    )
    result = service.run()
    assert result.cycles_completed == 1
    assert operations.current_lease(service.config.archive_id) is None
    checkpoint = operations.load_checkpoint(service.config.archive_id)
    assert checkpoint.shutdown_reason == "MODE_COMPLETE"
    assert checkpoint.last_aggregate_trade_ids["BTCUSDT"] == 10


def test_service_final_heartbeat_is_stopped(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.ONCE, duration_seconds=0),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-test", cycle_runner=lambda _: _cycle(),
        clock=lambda: T0 + timedelta(seconds=2),
    )
    service.run()
    assert operations.latest_heartbeat("collector-test").status is CollectorStatus.STOPPED


def test_normal_stop_persists_exactly_one_lifecycle_alert(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("oi",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-normal-stop", cycle_runner=lambda _: _cycle(),
        clock=lambda: T0 + timedelta(seconds=2),
    )

    service.run()

    alerts = tuple(
        value for value in operations.alerts(limit=100)
        if value.event == "COLLECTOR_STOPPED"
    )
    assert len(alerts) == 1
    assert alerts[0].severity.value == "INFO"
    assert alerts[0].collector_id == "collector-normal-stop"
    assert alerts[0].message == "MODE_COMPLETE; cycles=1"


def test_no_cycle_heartbeat_carries_checkpoint_without_claiming_feed_health(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("oi",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-heartbeat", clock=lambda: T0 + timedelta(seconds=2),
    )
    checkpoint = CollectorCheckpoint(
        service.config.archive_id,
        "previous",
        T0,
        last_successful_timestamps={"BTCUSDT:MARK_PRICE_CANDLES": T0.isoformat()},
        last_oi_observation={"BTCUSDT": (T0 - timedelta(minutes=15)).isoformat()},
    )

    starting = service._write_heartbeat(CollectorStatus.STARTING, checkpoint)
    assert starting.rest_health is FeedHealth.UNAVAILABLE
    assert starting.websocket_health is FeedHealth.UNAVAILABLE
    assert starting.last_events["BTCUSDT:MARK_PRICE_CANDLES"] == T0.isoformat()
    assert starting.last_events["BTCUSDT:OPEN_INTEREST_HISTORY"] == (
        T0 - timedelta(minutes=15)
    ).isoformat()

    failed = service._write_heartbeat(CollectorStatus.FAILED, checkpoint)
    assert failed.rest_health is FeedHealth.FAILED
    # No WebSocket source is configured, so that feed class is unavailable,
    # not failed merely because the REST collector failed.
    assert failed.websocket_health is FeedHealth.UNAVAILABLE
    assert failed.stream_health == {
        "BTCUSDT:OPEN_INTEREST_HISTORY": FeedHealth.FAILED
    }


def test_keeper_heartbeat_carries_forward_last_completed_cycle_health(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("oi",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-heartbeat", clock=lambda: T0 + timedelta(seconds=2),
    )
    cycle = _cycle(
        gap_count=1,
        stream_health={
            "BTCUSDT:OPEN_INTEREST_HISTORY": FeedHealth.HEALTHY
        },
    )
    completed = service._write_heartbeat(CollectorStatus.RUNNING, None, cycle)
    keeper = service._write_heartbeat(CollectorStatus.RUNNING, None)

    assert completed.rest_health is FeedHealth.HEALTHY
    assert keeper.rest_health is FeedHealth.HEALTHY
    assert completed.websocket_health is FeedHealth.UNAVAILABLE
    assert keeper.websocket_health is FeedHealth.UNAVAILABLE
    assert keeper.stream_health == completed.stream_health
    assert keeper.last_events == completed.last_events


def test_lease_is_renewed_while_a_collection_cycle_is_slow(tmp_path):
    def now_ms():
        value = datetime.now(UTC)
        return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)

    operations, low, raw = _stores(tmp_path, clock=now_ms)

    def slow_cycle(_):
        start = now_ms()
        # Longer than the service's one-second scheduler-safety floor, so the
        # test still proves that the keeper renews during slow collection.
        time.sleep(1.15)
        return _cycle(start, ended_at=now_ms())

    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.ONCE,
            duration_seconds=0, lease_ttl=timedelta(milliseconds=80),
            heartbeat_interval=timedelta(milliseconds=20),
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="slow-collector", cycle_runner=slow_cycle,
        clock=now_ms,
    )
    result = service.run()
    assert result.cycles_completed == 1
    assert operations.current_lease(service.config.archive_id) is None


def test_service_honors_graceful_stop_requested_during_cycle(tmp_path):
    operations, low, raw = _stores(tmp_path)
    holder = {}

    def run(_):
        holder["service"].request_stop("TEST_SHUTDOWN")
        return _cycle()

    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.CONTINUOUS, duration_seconds=None),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-test", cycle_runner=run,
        clock=lambda: T0 + timedelta(seconds=2),
    )
    holder["service"] = service
    result = service.run()
    assert result.shutdown_reason == "TEST_SHUTDOWN"


def test_abnormal_restart_creates_local_process_gap(tmp_path):
    operations, low, raw = _stores(tmp_path, clock=lambda: T0 + timedelta(minutes=2))
    operations.acquire_lease("alfred-derivatives-public-v1", "dead", ttl=timedelta(seconds=1), now=T0)
    operations.save_checkpoint(CollectorCheckpoint(
        "alfred-derivatives-public-v1", "dead", T0, heartbeat_at=T0
    ))
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.ONCE, duration_seconds=0),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="replacement", cycle_runner=lambda _: _cycle(T0 + timedelta(minutes=2)),
        clock=lambda: T0 + timedelta(minutes=2),
    )
    service.run()
    assert any(gap.reason is GapReason.LOCAL_PROCESS_DOWN for gap in operations.gaps())


def test_clean_restart_also_records_unobserved_high_frequency_downtime(tmp_path):
    now = T0 + timedelta(minutes=2)
    operations, low, raw = _stores(tmp_path, clock=lambda: now)
    operations.save_checkpoint(CollectorCheckpoint(
        "alfred-derivatives-public-v1", "cleanly-stopped", T0,
        heartbeat_at=T0, shutdown_reason="STOP_REQUESTED",
    ))
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("liquidation-live",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="replacement", cycle_runner=lambda _: _cycle(now),
        clock=lambda: now,
    )

    service.run()

    gap = operations.gaps(
        symbol="BTCUSDT", stream=RawStream.FORCE_ORDER.value
    )[0]
    assert gap.reason is GapReason.LOCAL_PROCESS_DOWN
    assert gap.recovery_status.value == "UNRECOVERABLE"
    assert gap.details["restart_kind"] == "PROCESS_NOT_RUNNING"


def test_abnormal_restart_supports_complete_default_stream_contract(tmp_path):
    now = T0 + timedelta(minutes=2)
    operations, low, raw = _stores(tmp_path, clock=lambda: now)
    operations.acquire_lease(
        "alfred-derivatives-public-v1", "dead", ttl=timedelta(seconds=1), now=T0
    )
    operations.save_checkpoint(CollectorCheckpoint(
        "alfred-derivatives-public-v1", "dead", T0, heartbeat_at=T0
    ))
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=DEFAULT_STREAMS,
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        historical=SimpleNamespace(),
        collector_id="replacement", cycle_runner=lambda _: _cycle(now),
        clock=lambda: now,
    )

    service.run()

    gaps = operations.gaps()
    assert {gap.stream for gap in gaps} == {
        "OPEN_INTEREST_HISTORY", "TAKER_BUY_SELL", "GLOBAL_ACCOUNT_RATIO",
        "FUNDING_RATES", "MARK_PRICE_CANDLES", "INDEX_PRICE_CANDLES",
        "AGGREGATE_TRADE", "FORCE_ORDER", "DEPTH_DIFF",
    }
    recoverable = {gap.stream for gap in gaps if gap.recoverable}
    assert {
        "OPEN_INTEREST_HISTORY", "TAKER_BUY_SELL", "GLOBAL_ACCOUNT_RATIO",
        "FUNDING_RATES", "MARK_PRICE_CANDLES", "INDEX_PRICE_CANDLES",
        "AGGREGATE_TRADE",
    } <= recoverable
    aggregate_gap = next(gap for gap in gaps if gap.stream == "AGGREGATE_TRADE")
    assert aggregate_gap.details["configured_labels"] == ["agg", "agg-live"]


def test_book_valid_runtime_excludes_every_stream_disconnect_gap(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("depth-live",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="book-runtime-test", clock=lambda: T0,
    )
    service._orderbooks["BTCUSDT"].state = BookSyncState.SYNCHRONIZED
    service._orderbooks["BTCUSDT"].last_update_id = 42
    gaps = (
        StreamCoverageGap(
            "BTCUSDT", PublicStreamKind.DIFF_DEPTH,
            T0 + timedelta(seconds=3), T0 + timedelta(seconds=4), "first",
            recovered=True,
        ),
        StreamCoverageGap(
            "BTCUSDT", PublicStreamKind.DIFF_DEPTH,
            T0 + timedelta(seconds=7), T0 + timedelta(seconds=8), "second",
            recovered=True,
        ),
    )
    result = StreamRunResult(
        0, 2, gaps, T0, T0 + timedelta(seconds=10), False
    )

    service._persist_stream_runtime(
        "BTCUSDT", RawStream.DEPTH_DIFF, result, (),
        book_valid_from=T0 + timedelta(seconds=1),
    )

    valid = operations.runtime_intervals(
        symbol="BTCUSDT", stream=RawStream.DEPTH_DIFF.value,
        state=RuntimeState.BOOK_VALID,
    )
    assert [(row.start_time, row.end_time) for row in valid] == [
        (T0 + timedelta(seconds=1), T0 + timedelta(seconds=3)),
        (T0 + timedelta(seconds=4), T0 + timedelta(seconds=7)),
        (T0 + timedelta(seconds=8), T0 + timedelta(seconds=10)),
    ]
    for interval in valid:
        assert all(
            interval.end_time <= gap.started_at
            or interval.start_time >= gap.ended_at
            for gap in gaps
        )


@pytest.mark.parametrize(
    ("stream", "expected_recoverable", "expected_status"),
    (
        (RawStream.AGGREGATE_TRADE, True, GapRecoveryStatus.OPEN),
        (RawStream.FORCE_ORDER, False, GapRecoveryStatus.UNRECOVERABLE),
        (RawStream.DEPTH_DIFF, False, GapRecoveryStatus.UNRECOVERABLE),
    ),
)
def test_bounded_session_handoff_is_persisted_as_explicit_gap(
    tmp_path, stream, expected_recoverable, expected_status
):
    operations, low, raw = _stores(tmp_path)
    label = {
        RawStream.AGGREGATE_TRADE: "agg-live",
        RawStream.FORCE_ORDER: "liquidation-live",
        RawStream.DEPTH_DIFF: "depth-live",
    }[stream]
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=(label,),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id=f"handoff-{stream.value}", clock=lambda: T0,
    )

    assert not service._persist_bounded_session_handoff(
        "BTCUSDT", stream,
        started_at=T0, ended_at=T0 + timedelta(seconds=2),
    )
    assert service._persist_bounded_session_handoff(
        "BTCUSDT", stream,
        started_at=T0 + timedelta(seconds=5),
        ended_at=T0 + timedelta(seconds=7),
    )

    disconnected = operations.runtime_intervals(
        symbol="BTCUSDT", stream=stream.value, state=RuntimeState.DISCONNECTED
    )
    assert len(disconnected) == 1
    assert disconnected[0].start_time == T0 + timedelta(seconds=2)
    assert disconnected[0].end_time == T0 + timedelta(seconds=5)
    assert disconnected[0].details["reason"] == "BOUNDED_SESSION_HANDOFF"
    outages = operations.outages(symbol="BTCUSDT", stream=stream.value)
    assert len(outages) == 1
    assert outages[0].disconnected_at == T0 + timedelta(seconds=2)
    assert outages[0].reconnected_at == T0 + timedelta(seconds=5)
    assert outages[0].reason == "BOUNDED_SESSION_HANDOFF"
    gaps = operations.gaps(symbol="BTCUSDT", stream=stream.value)
    assert len(gaps) == 1
    assert gaps[0].reason is GapReason.LOCAL_PROCESS_DOWN
    assert gaps[0].recoverable is expected_recoverable
    assert gaps[0].recovery_status is expected_status


def test_unexpected_exit_releases_lease_and_alerts(tmp_path):
    operations, low, raw = _stores(tmp_path)

    def fail(_):
        raise RuntimeError("boom")

    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(symbols=("BTCUSDT",), streams=("oi",), mode=CollectorMode.ONCE, duration_seconds=0),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-test", cycle_runner=fail, clock=lambda: T0,
    )
    with pytest.raises(RuntimeError, match="boom"):
        service.run()
    assert operations.current_lease(service.config.archive_id) is None
    assert any(value.event == "UNEXPECTED_COLLECTOR_EXIT" for value in operations.alerts())


def test_watchdog_reports_queue_pressure_and_drops():
    heartbeat = CollectorHeartbeat(
        "c", T0, CollectorStatus.RUNNING, FeedHealth.HEALTHY,
        FeedHealth.HEALTHY, FeedHealth.HEALTHY, {}, 9, 10, 1,
    )
    events = {value[0] for value in ArchiveWatchdog().evaluate(heartbeat, now=T0)}
    assert {"QUEUE_PRESSURE", "EVENTS_DROPPED"} <= events


def test_watchdog_detects_depth_staleness_invalid_book_and_resync_storm():
    heartbeat = CollectorHeartbeat(
        "collector", T0, CollectorStatus.RUNNING,
        FeedHealth.HEALTHY, FeedHealth.HEALTHY, FeedHealth.HEALTHY,
        last_events={"BTCUSDT:OPEN_INTEREST_HISTORY": T0.isoformat()},
    )

    events = {
        value[0]
        for value in ArchiveWatchdog(resync_warning_count=2).evaluate(
            heartbeat,
            now=T0,
            depth_expected=True,
            orderbook_states={"BTCUSDT": BookSyncState.INVALID},
            resync_count=2,
        )
    }

    assert {
        "DEPTH_STALE", "ORDERBOOK_INVALID", "ORDERBOOK_REPEATED_RESYNC"
    } <= events


def test_watchdog_checks_each_expected_stream_independently():
    fresh = "BTCUSDT:AGGREGATE_TRADE:LIVE"
    stalled = "ETHUSDT:AGGREGATE_TRADE:LIVE"
    heartbeat = CollectorHeartbeat(
        "collector", T0, CollectorStatus.RUNNING,
        FeedHealth.UNAVAILABLE, FeedHealth.HEALTHY, FeedHealth.HEALTHY,
        last_events={
            fresh: T0.isoformat(),
            stalled: (T0 - timedelta(hours=1)).isoformat(),
        },
        stream_health={
            fresh: FeedHealth.HEALTHY,
            stalled: FeedHealth.HEALTHY,
        },
    )

    alerts = ArchiveWatchdog().evaluate(
        heartbeat,
        now=T0,
        expected_streams=(fresh, stalled),
    )

    stale = tuple(value for value in alerts if value[0] == "SOURCE_STALE")
    assert len(stale) == 1
    assert stalled in stale[0][2]
    assert fresh not in stale[0][2]


def test_watchdog_uses_funding_cadence_between_realized_settlements():
    funding = "BTCUSDT:FUNDING_RATES"
    last_settlement = T0 - timedelta(hours=8)
    heartbeat = CollectorHeartbeat(
        "collector", T0, CollectorStatus.RUNNING,
        FeedHealth.HEALTHY, FeedHealth.UNAVAILABLE, FeedHealth.HEALTHY,
        last_events={funding: last_settlement.isoformat()},
        stream_health={funding: FeedHealth.HEALTHY},
    )
    watchdog = ArchiveWatchdog(stale_after=timedelta(minutes=30))

    # There is no future realized funding row to persist between settlement
    # events.  The last actual event remains healthy through one normal
    # eight-hour cadence plus the configured operational grace period.
    before_deadline = watchdog.evaluate(
        heartbeat,
        now=last_settlement + timedelta(hours=8, minutes=30),
        expected_streams=(funding,),
    )
    assert not any(value[0] == "SOURCE_STALE" for value in before_deadline)

    after_deadline = watchdog.evaluate(
        heartbeat,
        now=last_settlement + timedelta(hours=8, minutes=30, seconds=1),
        expected_streams=(funding,),
    )
    stale = tuple(value for value in after_deadline if value[0] == "SOURCE_STALE")
    assert len(stale) == 1
    assert funding in stale[0][2]


def test_watchdog_funding_probe_health_still_fails_closed_between_settlements():
    funding = "BTCUSDT:FUNDING_RATES"
    heartbeat = CollectorHeartbeat(
        "collector", T0, CollectorStatus.RUNNING,
        FeedHealth.UNAVAILABLE, FeedHealth.UNAVAILABLE, FeedHealth.HEALTHY,
        last_events={funding: T0.isoformat()},
        stream_health={funding: FeedHealth.UNAVAILABLE},
    )

    alerts = ArchiveWatchdog().evaluate(
        heartbeat,
        now=T0 + timedelta(hours=1),
        expected_streams=(funding,),
    )

    assert any(value[0] == "SOURCE_UNAVAILABLE" for value in alerts)


def test_heartbeat_marks_configured_but_unprobed_stream_unavailable(tmp_path):
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("oi", "agg-live"),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="per-stream-heartbeat", clock=lambda: T0,
    )
    cycle = _cycle(stream_health={
        "BTCUSDT:OPEN_INTEREST_HISTORY": FeedHealth.HEALTHY,
    })

    heartbeat = service._write_heartbeat(
        CollectorStatus.RUNNING, None, cycle
    )

    assert heartbeat.stream_health == {
        "BTCUSDT:OPEN_INTEREST_HISTORY": FeedHealth.HEALTHY,
        "BTCUSDT:AGGREGATE_TRADE:LIVE": FeedHealth.UNAVAILABLE,
    }
    assert heartbeat.rest_health is FeedHealth.HEALTHY
    assert heartbeat.websocket_health is FeedHealth.UNAVAILABLE


def test_continuous_mode_rejects_duration():
    with pytest.raises(ValueError, match="no duration"):
        ArchiveServiceConfig(mode=CollectorMode.CONTINUOUS, duration_seconds=1)


def test_bounded_mode_requires_duration():
    with pytest.raises(ValueError, match="requires"):
        ArchiveServiceConfig(mode=CollectorMode.BOUNDED, duration_seconds=None)


def test_low_frequency_poll_revisits_bar_after_close_without_advancing_partial_cursor(
    tmp_path, monkeypatch
):
    current = {"now": T0 + timedelta(minutes=7)}

    class ClosePublishedTakerClient:
        source = BINANCE_USDTM_SOURCE
        dataset_version = DERIVATIVES_INTELLIGENCE_DATASET_VERSION

        def __init__(self):
            self.calls = []

        def fetch_taker_buy_sell_history(self, symbol, period, start, end):
            self.calls.append((start, end))
            if current["now"] < T0 + timedelta(minutes=15):
                return ResearchDataBatch(
                    (), start, end, start, end, DataQualityStatus.PARTIAL,
                    BINANCE_RESEARCH_RETENTION_DAYS,
                    ("The current source interval is not published yet.",),
                )
            record = TakerBuySellRecord(
                DerivativesEventMetadata(
                    source=self.source,
                    symbol=symbol,
                    market_type=MarketType.PERPETUAL,
                    event_type="TAKER_BUY_SELL_VOLUME",
                    event_time=T0,
                    received_time=current["now"],
                    stored_time=current["now"],
                    point_in_time_available_at=T0 + timedelta(minutes=15),
                ),
                period,
                2.0,
                1.0,
                2.0,
            )
            records = (record,) if start <= T0 < end else ()
            return ResearchDataBatch(
                records,
                start,
                end,
                start,
                end,
                (
                    DataQualityStatus.VALID
                    if records
                    else DataQualityStatus.UNAVAILABLE
                ),
                BINANCE_RESEARCH_RETENTION_DAYS,
            )

    operations, low, raw = _stores(tmp_path, clock=lambda: current["now"])
    client = ClosePublishedTakerClient()
    monkeypatch.setattr(
        "alfred_trader.derivatives.service.DerivativesArchiveJob",
        lambda store: DerivativesArchiveJob(
            store, client=client, clock=lambda: current["now"]
        ),
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",),
            streams=("taker",),
            period="15m",
            mode=CollectorMode.ONCE,
            duration_seconds=0,
            rest_lookback=timedelta(hours=1),
        ),
        operations=operations,
        low_store=low,
        raw_archive=raw,
        clock=lambda: current["now"],
    )
    key = "BTCUSDT:TAKER_BUY_SELL"
    checkpoint = CollectorCheckpoint(
        service.config.archive_id,
        "previous",
        T0,
        last_successful_timestamps={key: T0.isoformat()},
    )

    partial = service._default_cycle(checkpoint)
    assert client.calls[-1] == (
        T0 - timedelta(minutes=15),
        T0,
    )
    assert partial.last_successful_timestamps[key] == T0.isoformat()

    current["now"] = T0 + timedelta(minutes=16)
    published = service._default_cycle(
        service._checkpoint_from_cycle(partial, None)
    )
    assert client.calls[-1][1] == T0 + timedelta(minutes=15)
    assert client.calls[-1][0] <= T0
    assert published.last_successful_timestamps[key] == (
        T0 + timedelta(minutes=15)
    ).isoformat()
    assert published.last_taker_observation["BTCUSDT"] == T0.isoformat()

    current["now"] = T0 + timedelta(minutes=17)
    first_overlap = service._default_cycle(
        service._checkpoint_from_cycle(published, None)
    )
    replayed_overlap = service._default_cycle(
        service._checkpoint_from_cycle(first_overlap, None)
    )
    health = low.health(
        symbol="BTCUSDT",
        stream=ArchiveStream.TAKER_BUY_SELL,
        period="15m",
    )
    assert health.row_count - health.duplicate_event_count == 1
    assert first_overlap.events_written == 1
    assert replayed_overlap.events_written == 0


@pytest.mark.parametrize(
    ("quality", "status", "effective"),
    (
        (DataQualityStatus.PARTIAL, ArchiveRunStatus.COMPLETE, True),
        (DataQualityStatus.UNAVAILABLE, ArchiveRunStatus.UNAVAILABLE, False),
        (
            DataQualityStatus.SOURCE_LIMITED,
            ArchiveRunStatus.SOURCE_LIMITED,
            True,
        ),
    ),
)
def test_low_frequency_cursor_does_not_advance_without_proven_coverage(
    tmp_path, monkeypatch, quality, status, effective
):
    requested = []

    class UnprovenJob:
        def __init__(self, store):
            pass

        def run(self, *, symbol, stream, period, start, end):
            requested.append((start, end))
            return SimpleNamespace(
                idempotent_replay=False,
                records=(),
                run=SimpleNamespace(
                    row_count=0,
                    status=status,
                    quality_status=quality,
                    effective_start=(start if effective else None),
                    effective_end=(end if effective else None),
                ),
            )

    monkeypatch.setattr(
        "alfred_trader.derivatives.service.DerivativesArchiveJob", UnprovenJob
    )
    now = T0 + timedelta(minutes=7)
    operations, low, raw = _stores(tmp_path, clock=lambda: now)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("taker",), period="15m",
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: now,
    )
    key = "BTCUSDT:TAKER_BUY_SELL"
    prior = T0 - timedelta(minutes=15)
    checkpoint = CollectorCheckpoint(
        service.config.archive_id, "prior", prior,
        last_successful_timestamps={key: prior.isoformat()},
    )

    cycle = service._default_cycle(checkpoint)

    assert requested[-1][1] == T0
    assert cycle.last_successful_timestamps[key] == prior.isoformat()


def test_funding_poll_uses_stable_funding_boundaries_and_skips_micro_ranges(
    tmp_path,
):
    class EmptyFundingHistorical:
        def __init__(self):
            self.calls = []

        def get_mark_price_candle_dataset(self, *args, **kwargs):
            raise AssertionError("mark collection is disabled in this test")

        def get_index_price_candle_dataset(self, *args, **kwargs):
            raise AssertionError("index collection is disabled in this test")

        def get_funding_rate_dataset(self, symbol, start, end):
            self.calls.append((symbol, start, end))
            return SimpleNamespace(
                metadata=SimpleNamespace(
                    row_count=0,
                    dataset_id=f"funding-{len(self.calls)}",
                ),
                records=(),
            )

    current = {"now": T0 + timedelta(minutes=7)}
    operations, low, raw = _stores(tmp_path, clock=lambda: current["now"])
    historical = EmptyFundingHistorical()
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",),
            streams=("funding",),
            mode=CollectorMode.ONCE,
            duration_seconds=0,
        ),
        operations=operations,
        low_store=low,
        raw_archive=raw,
        historical=historical,
        clock=lambda: current["now"],
    )
    success: dict[str, str] = {}
    partitions: dict[str, str] = {}
    key = "BTCUSDT:FUNDING_RATES"

    service._collect_reference_datasets(
        "BTCUSDT", now=current["now"],
        last_success=success, partitions=partitions,
    )
    assert len(historical.calls) == 1
    first_boundary = T0 - timedelta(hours=4) + timedelta(
        seconds=1, milliseconds=1
    )
    assert historical.calls[0][1] == T0 - timedelta(hours=12)
    assert historical.calls[0][2] == first_boundary
    assert success[key] == first_boundary.isoformat()

    current["now"] = T0 + timedelta(minutes=50)
    service._collect_reference_datasets(
        "BTCUSDT", now=current["now"],
        last_success=success, partitions=partitions,
    )
    assert len(historical.calls) == 1

    current["now"] = T0 + timedelta(hours=4, minutes=5)
    service._collect_reference_datasets(
        "BTCUSDT", now=current["now"],
        last_success=success, partitions=partitions,
    )
    assert len(historical.calls) == 2
    assert historical.calls[-1][2] == T0 + timedelta(
        hours=4, seconds=1, milliseconds=1
    )
    assert historical.calls[-1][1] == T0 - timedelta(hours=12)


def test_funding_restart_recovery_queries_exact_elapsed_tail_before_resolving_gap(
    tmp_path,
):
    previous_heartbeat = datetime(2026, 9, 24, 22, 45, 39, 969000, tzinfo=UTC)
    restarted_at = datetime(2026, 9, 25, 9, 42, 40, 350000, tzinfo=UTC)
    last_settlement = datetime(2026, 9, 25, 8, 0, tzinfo=UTC)

    class FundingHistorical:
        def __init__(self):
            self.calls = []

        def get_mark_price_candle_dataset(self, *args, **kwargs):
            raise AssertionError("mark collection is disabled in this test")

        def get_index_price_candle_dataset(self, *args, **kwargs):
            raise AssertionError("index collection is disabled in this test")

        def get_funding_rate_dataset(self, symbol, start, end):
            self.calls.append((symbol, start, end))
            # The source has a real 08:00 settlement and no later event before
            # restart.  The bounded API response nevertheless proves the
            # queried [start, end) tail; the service must not invent a row.
            return SimpleNamespace(
                metadata=SimpleNamespace(
                    row_count=1,
                    dataset_id="funding-restart-recovery",
                ),
                records=(SimpleNamespace(funding_time=last_settlement),),
            )

    operations, low, raw = _stores(tmp_path, clock=lambda: restarted_at)
    gap = DataGap(
        "funding-restart-gap",
        "BINANCE_USDTM_PUBLIC",
        "BTCUSDT",
        "FUNDING_RATES",
        previous_heartbeat,
        restarted_at,
        GapReason.LOCAL_PROCESS_DOWN,
        True,
        created_at=restarted_at,
    )
    operations.save_gap(gap)
    historical = FundingHistorical()
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",),
            streams=("funding",),
            mode=CollectorMode.ONCE,
            duration_seconds=0,
        ),
        operations=operations,
        low_store=low,
        raw_archive=raw,
        historical=historical,
        clock=lambda: restarted_at,
    )
    key = "BTCUSDT:FUNDING_RATES"
    success = {
        key: (
            last_settlement + timedelta(seconds=1, milliseconds=1)
        ).isoformat()
    }

    count, events = service._collect_reference_datasets(
        "BTCUSDT",
        now=restarted_at,
        last_success=success,
        partitions={},
    )

    assert count == 1
    assert historical.calls == [
        ("BTCUSDT", previous_heartbeat, restarted_at)
    ]
    assert success[key] == restarted_at.isoformat()
    assert events[key] == last_settlement.isoformat()
    stored = operations.gaps(symbol="BTCUSDT", stream="FUNDING_RATES")
    assert len(stored) == 1
    assert stored[0].recovery_status is GapRecoveryStatus.RECOVERED
    assert stored[0].recovery_attempted


def test_phase4a_mark_index_and_funding_ranges_are_checkpointed(tmp_path):
    class FakeHistorical:
        def __init__(self):
            self.calls = []

        def _price(self, kind, symbol, timeframe, start, end):
            self.calls.append((kind, symbol, timeframe, start, end))
            return SimpleNamespace(
                metadata=SimpleNamespace(row_count=1, dataset_id=f"{kind}-dataset"),
                records=(SimpleNamespace(close_time=end - timedelta(milliseconds=1)),),
            )

        def get_mark_price_candle_dataset(self, symbol, timeframe, start, end):
            return self._price("mark", symbol, timeframe, start, end)

        def get_index_price_candle_dataset(self, symbol, timeframe, start, end):
            return self._price("index", symbol, timeframe, start, end)

        def get_funding_rate_dataset(self, symbol, start, end):
            self.calls.append(("funding", symbol, None, start, end))
            return SimpleNamespace(
                metadata=SimpleNamespace(row_count=1, dataset_id="funding-dataset"),
                records=(SimpleNamespace(funding_time=end - timedelta(minutes=30)),),
            )

    operations, low, raw = _stores(tmp_path)
    historical = FakeHistorical()
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("mark", "index", "funding"),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        historical=historical, clock=lambda: T0 + timedelta(minutes=7),
    )
    for stream in ("MARK_PRICE_CANDLES", "INDEX_PRICE_CANDLES"):
        operations.save_gap(DataGap(
            f"restart-{stream}", "BINANCE_USDTM_PUBLIC", "BTCUSDT",
            stream, T0 - timedelta(minutes=10), T0 + timedelta(minutes=7),
            GapReason.LOCAL_PROCESS_DOWN, True, created_at=T0,
        ))
    success: dict[str, str] = {
        # A checkpoint newer than the unresolved gap must not make the older
        # portion impossible to prove/recover.
        "BTCUSDT:MARK_PRICE_CANDLES": (T0 - timedelta(minutes=5)).isoformat(),
        "BTCUSDT:INDEX_PRICE_CANDLES": (T0 - timedelta(minutes=5)).isoformat(),
    }
    partitions: dict[str, str] = {}
    count, events = service._collect_reference_datasets(
        "BTCUSDT", now=T0 + timedelta(minutes=7),
        last_success=success, partitions=partitions,
    )
    assert count == 3
    assert {call[0] for call in historical.calls} == {"mark", "index", "funding"}
    assert success["BTCUSDT:MARK_PRICE_CANDLES"] == T0.isoformat()
    assert success["BTCUSDT:INDEX_PRICE_CANDLES"] == T0.isoformat()
    assert success["BTCUSDT:FUNDING_RATES"] == (
        T0 - timedelta(hours=4) + timedelta(seconds=1, milliseconds=1)
    ).isoformat()
    assert set(partitions) == set(success)
    assert set(events) == set(success)
    assert all(
        gap.recovery_status is GapRecoveryStatus.RECOVERED
        for gap in operations.gaps()
    )


def test_zero_row_exact_aggregate_rest_range_recovers_gap(tmp_path, monkeypatch):
    operations, low, raw = _stores(tmp_path)
    gap = DataGap(
        "agg-gap", "BINANCE_USDTM_PUBLIC", "BTCUSDT",
        RawStream.AGGREGATE_TRADE.value,
        T0 - timedelta(minutes=10), T0 - timedelta(minutes=5),
        GapReason.BINANCE_DISCONNECT, True, created_at=T0,
    )
    operations.save_gap(gap)

    def no_trade_range(
        archive, *, symbol, start, end, dataset_version,
        excluded_sequences=None,
    ):
        return archive.record_unavailable(
            dataset_id="exact-empty-agg-range",
            symbol=symbol,
            stream=RawStream.AGGREGATE_TRADE,
            requested_start=start,
            requested_end=end,
            reason="PUBLIC_SOURCE_RETURNED_NO_AGGREGATE_TRADES",
            dataset_version=dataset_version,
        )

    monkeypatch.setattr(
        "alfred_trader.derivatives.service.archive_aggregate_trades",
        no_trade_range,
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: T0,
    )

    service._default_cycle(None)

    stored = next(value for value in operations.gaps() if value.gap_id == gap.gap_id)
    assert stored.recovery_status is GapRecoveryStatus.RECOVERED
    assert stored.recovery_attempted


def test_verified_raw_manifest_reconciles_stale_aggregate_checkpoint(tmp_path):
    now = T0 + timedelta(minutes=2)
    operations, low, raw = _stores(tmp_path, clock=lambda: now)
    raw.write(
        dataset_id="phase4b-crash-committed",
        dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
        events=(_event(sequence=99),),
        requested_start=T0 - timedelta(minutes=1),
        requested_end=T0 + timedelta(minutes=1),
    )
    checkpoint = CollectorCheckpoint(
        "alfred-derivatives-public-v1", "crashed", T0 - timedelta(minutes=5),
        last_successful_timestamps={
            "BTCUSDT:AGGREGATE_TRADE:REST": (
                T0 - timedelta(minutes=1)
            ).isoformat()
        },
        last_aggregate_trade_ids={"BTCUSDT": 90},
        heartbeat_at=T0 - timedelta(minutes=5),
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: now,
    )
    service._startup_partition_audit()

    reconciled = service._reconcile_checkpoint_from_raw(checkpoint, now)

    assert reconciled is not None
    assert reconciled.updated_at == checkpoint.updated_at
    assert reconciled.last_successful_timestamps[
        "BTCUSDT:AGGREGATE_TRADE:REST"
    ] == (T0 + timedelta(minutes=1)).isoformat()
    assert reconciled.last_aggregate_trade_ids["BTCUSDT"] == 99
    assert any(
        value.event == "CHECKPOINT_RECONCILED"
        for value in operations.alerts()
    )


def test_rest_recovery_excludes_ids_already_archived_by_live_stream(
    tmp_path, monkeypatch
):
    now = T0 + timedelta(minutes=2)
    operations, low, raw = _stores(tmp_path, clock=lambda: now)
    raw.write(
        dataset_id="phase4c-batch-live",
        dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
        events=(_event(sequence=77),),
        requested_start=T0 - timedelta(minutes=1),
        requested_end=T0 + timedelta(minutes=1),
    )
    captured = {}

    def exact_empty_range(
        archive, *, symbol, start, end, dataset_version,
        excluded_sequences=None,
    ):
        captured["excluded"] = frozenset(excluded_sequences or ())
        return archive.record_unavailable(
            dataset_id="rest-filtered-existing-live-id",
            symbol=symbol,
            stream=RawStream.AGGREGATE_TRADE,
            requested_start=start,
            requested_end=end,
            reason="PUBLIC_RANGE_ALREADY_PRESENT_IN_RAW_ARCHIVE",
            dataset_version=dataset_version,
        )

    monkeypatch.setattr(
        "alfred_trader.derivatives.service.archive_aggregate_trades",
        exact_empty_range,
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg",),
            mode=CollectorMode.ONCE, duration_seconds=0,
            rest_lookback=timedelta(minutes=5),
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: now,
    )

    service._default_cycle(None)

    assert captured["excluded"] == frozenset({77})


def test_aggregate_rest_range_uses_fresh_retention_clock_sample(
    tmp_path, monkeypatch
):
    operations, low, raw = _stores(tmp_path)
    clock_values = iter(
        (
            T0,
            T0 + timedelta(seconds=10),
            T0 + timedelta(seconds=20),
            T0 + timedelta(seconds=30),
            T0 + timedelta(seconds=40),
            T0 + timedelta(seconds=50),
        )
    )
    captured = {}

    def exact_empty_range(
        archive, *, symbol, start, end, dataset_version, excluded_sequences=None
    ):
        captured.update(start=start, end=end)
        return archive.record_unavailable(
            dataset_id="fresh-retention-clock",
            symbol=symbol,
            stream=RawStream.AGGREGATE_TRADE,
            requested_start=start,
            requested_end=end,
            reason="PUBLIC_SOURCE_RETURNED_NO_AGGREGATE_TRADES",
            dataset_version=dataset_version,
        )

    monkeypatch.setattr(
        "alfred_trader.derivatives.service.archive_aggregate_trades",
        exact_empty_range,
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: next(clock_values),
    )

    service._default_cycle(None)

    assert captured["end"] == T0 + timedelta(seconds=30)
    assert captured["start"] == T0 + timedelta(seconds=20) - timedelta(hours=1)


def test_aggregate_rest_archiver_filters_existing_source_ids(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    metadata = SimpleNamespace(
        source="BINANCE_USDTM_PUBLIC",
        received_time=T0,
        stored_time=T0,
        point_in_time_available_at=T0,
        quality_status=DataQualityStatus.VALID,
    )

    def record(sequence):
        return SimpleNamespace(
            metadata=metadata,
            symbol="BTCUSDT",
            trade_time=T0,
            aggregate_trade_id=sequence,
            price=100.0,
            quantity=1.0,
            first_trade_id=sequence,
            last_trade_id=sequence,
            buyer_is_maker=False,
        )

    client = SimpleNamespace(fetch=lambda *_: (record(1), record(2)))
    manifest = collectors.archive_aggregate_trades(
        archive,
        symbol="BTCUSDT",
        start=T0 - timedelta(minutes=1),
        end=T0 + timedelta(minutes=1),
        client=client,
        dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
        excluded_sequences=frozenset({1}),
    )

    assert manifest.row_count == 1
    assert [value.sequence for value in archive.replay(manifest)] == [2]


def test_gap_older_than_public_retention_gets_terminal_audit_evidence(tmp_path):
    operations, low, raw = _stores(tmp_path)
    gap = DataGap(
        "expired-gap", "BINANCE_USDTM_PUBLIC", "BTCUSDT",
        RawStream.AGGREGATE_TRADE.value,
        T0 - timedelta(hours=50), T0 - timedelta(hours=49),
        GapReason.LOCAL_PROCESS_DOWN, True, created_at=T0 - timedelta(hours=49),
    )
    operations.save_gap(gap)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        clock=lambda: T0,
    )

    service._expire_retention_limited_gaps(
        "BTCUSDT",
        RawStream.AGGREGATE_TRADE.value,
        retention_floor=T0 - timedelta(hours=48),
        checked_at=T0,
    )

    values = operations.gaps(symbol="BTCUSDT", stream=RawStream.AGGREGATE_TRADE.value)
    original = next(value for value in values if value.gap_id == gap.gap_id)
    evidence = next(
        value for value in values
        if value.reason is GapReason.SOURCE_RETENTION_LIMIT
    )
    assert original.recovery_status is GapRecoveryStatus.UNRECOVERABLE
    assert original.recovery_attempted
    assert evidence.recovery_status is GapRecoveryStatus.UNRECOVERABLE
    assert evidence.details["original_gap_id"] == gap.gap_id
    assert any(
        alert.event == "SOURCE_RETENTION_LIMIT" for alert in operations.alerts()
    )


def test_public_stream_urls_have_no_credentials_or_orders():
    for kind in PublicStreamKind:
        url = public_stream_url("BTCUSDT", kind)
        assert all(token not in url for token in ("apiKey", "signature", "listenKey", "/order"))


def test_phase4c_partitions_use_stream_symbol_day_layout(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.write(
        dataset_id="phase4c-part", dataset_version=PHASE4C_RAW_ARCHIVE_DATASET_VERSION,
        events=(_event(),), requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    assert manifest.relative_path.startswith("raw/aggregate_trade/BTCUSDT/2026-09-23/")


def test_phase4b_partition_layout_remains_unchanged(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.write(
        dataset_id="phase4b-part", dataset_version=RAW_ARCHIVE_DATASET_VERSION,
        events=(_event(),), requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    assert manifest.relative_path.startswith("raw/BTCUSDT/aggregate_trade/")


def test_orphan_partition_is_detected_and_quarantined(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    orphan = archive.root / "raw" / "orphan.parquet"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"orphan")
    issues = archive.audit_partitions(quarantine=True)
    assert issues[0].issue == "ORPHAN_PARTITION"
    assert not orphan.exists()
    assert (archive.root / issues[0].quarantined_path).exists()


def test_temp_partition_is_detected(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    temp = archive.root / "raw" / "part.parquet.tmp"
    temp.parent.mkdir(parents=True)
    temp.write_bytes(b"partial")
    assert archive.audit_partitions()[0].issue == "TEMP_PARTITION"


def test_missing_registered_partition_is_detected(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.write(
        dataset_id="missing", events=(_event(),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    (archive.root / manifest.relative_path).unlink()
    assert any(value.issue == "MISSING_PARTITION" for value in archive.audit_partitions())


def test_corrupt_registered_partition_is_detected(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.write(
        dataset_id="corrupt", events=(_event(),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    (archive.root / manifest.relative_path).write_bytes(b"bad")
    assert any(value.issue == "CORRUPT_OR_MODIFIED" for value in archive.audit_partitions())


def test_quarantined_orphan_is_not_requarantined_on_later_audit(tmp_path):
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    orphan = archive.root / "orphan.parquet"
    orphan.write_bytes(b"unregistered")

    first = archive.audit_partitions(quarantine=True)
    assert len(first) == 1
    assert first[0].issue == "ORPHAN_PARTITION"
    assert first[0].quarantined_path is not None
    assert not orphan.exists()
    assert archive.audit_partitions(quarantine=True) == ()


def test_collector_status_cli_is_read_only(tmp_path, capsys):
    path = tmp_path / "ops.sqlite3"
    assert collectors_main(["status", "--operations-db", str(path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["running"] is False


def test_collector_stop_cli_persists_request(tmp_path, capsys):
    path = tmp_path / "ops.sqlite3"
    assert collectors_main(["stop", "--operations-db", str(path), "--archive-id", "archive"]) == 0
    assert ArchiveOperationsStore(path).stop_requested("archive")
    assert "stop requested" in capsys.readouterr().out.lower()


def test_phase4c_cli_defaults_to_complete_service_stream_contract(monkeypatch):
    captured = {}

    def fake_run(args, *, mode, duration):
        captured["streams"] = tuple(args.streams)
        captured["mode"] = mode
        return 0

    monkeypatch.setattr(collectors, "_run_service", fake_run)
    assert collectors.main(["once"]) == 0
    assert captured == {"streams": DEFAULT_STREAMS, "mode": CollectorMode.ONCE}


def test_live_session_flushes_immutable_batches_before_session_end(tmp_path):
    class Clock:
        def __init__(self):
            self.value = T0

        def __call__(self):
            self.value += timedelta(milliseconds=1)
            return self.value

    class Connection:
        def __init__(self):
            timestamp = int(T0.timestamp() * 1000)
            self.messages = [
                json.dumps({
                    "e": "aggTrade", "E": timestamp, "s": "BTCUSDT",
                    "a": index, "p": "100", "q": "1", "f": index,
                    "l": index, "T": timestamp, "m": False,
                })
                for index in (1, 2, 3)
            ]

        def recv(self, timeout=None):
            return self.messages.pop(0)

        def close(self):
            pass

    clock = Clock()
    operations, low, raw = _stores(tmp_path, clock=clock)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg-live",),
            mode=CollectorMode.ONCE, duration_seconds=0,
            live_chunk_seconds=10, max_events_per_chunk=3,
            queue_capacity=4, batch_size=2,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        connection_factory=lambda _: Connection(), clock=clock,
    )

    session, values = service._collect_live(
        "BTCUSDT", PublicStreamKind.AGG_TRADE
    )

    manifests = raw.manifests(
        symbol="BTCUSDT", stream=RawStream.AGGREGATE_TRADE
    )
    batches = tuple(value for value in manifests if value.row_count)
    assert [value.row_count for value in batches] == [2, 1]
    assert sum(len(raw.replay(value)) for value in batches) == 3
    assert session.row_count == 0
    assert session.historical_coverage_reason == "BOUNDED_SESSION_COVERAGE_SUMMARY"
    assert values["received"] == values["written"] == 3
    assert values["dropped"] == 0


def test_live_batch_storage_failure_is_persisted_before_reraising(
    tmp_path, monkeypatch
):
    class Connection:
        def __init__(self):
            timestamp = int(T0.timestamp() * 1000)
            self.messages = [
                json.dumps({
                    "e": "aggTrade", "E": timestamp, "s": "BTCUSDT",
                    "a": index, "p": "100", "q": "1", "f": index,
                    "l": index, "T": timestamp, "m": False,
                })
                for index in (1, 2)
            ]

        def recv(self, timeout=None):
            return self.messages.pop(0)

        def close(self):
            pass

    operations, low, raw = _stores(tmp_path)

    def fail_write(**_):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(raw, "write", fail_write)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("agg-live",),
            mode=CollectorMode.ONCE, duration_seconds=0,
            live_chunk_seconds=10, max_events_per_chunk=2,
            queue_capacity=4, batch_size=2,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="collector-storage-failure",
        connection_factory=lambda _: Connection(), clock=lambda: T0,
    )

    with pytest.raises(OSError, match="simulated disk failure"):
        service._collect_live("BTCUSDT", PublicStreamKind.AGG_TRADE)

    gaps = operations.gaps(
        symbol="BTCUSDT", stream=RawStream.AGGREGATE_TRADE.value
    )
    storage_gaps = tuple(
        value for value in gaps if value.reason is GapReason.STORAGE_FAILURE
    )
    assert len(storage_gaps) == 1
    assert storage_gaps[0].recoverable
    assert storage_gaps[0].details["phase"] == "LIVE_BATCH_WRITE"
    assert storage_gaps[0].details["events_at_risk"] == 2
    runtime = operations.runtime_intervals(
        symbol="BTCUSDT",
        stream=RawStream.AGGREGATE_TRADE.value,
        state=RuntimeState.DISCONNECTED,
    )
    storage_runtime = tuple(
        value for value in runtime
        if value.details.get("reason") == GapReason.STORAGE_FAILURE.value
    )
    assert len(storage_runtime) == 1
    alerts = tuple(
        value for value in operations.alerts(limit=100)
        if value.event == "STORAGE_FAILURE"
    )
    assert len(alerts) == 1


@pytest.mark.parametrize(
    ("error", "reason", "classification"),
    (
        (
            DerivativesNetworkError("public REST unavailable"),
            GapReason.NETWORK_OUTAGE,
            "REST_NETWORK",
        ),
        (
            ValueError("malformed public snapshot"),
            GapReason.UNKNOWN,
            "SOURCE_VALIDATION",
        ),
    ),
)
def test_depth_snapshot_source_failure_is_not_labeled_storage(
    tmp_path, monkeypatch, error, reason, classification
):
    operations, low, raw = _stores(tmp_path)

    def fail_fetch(**_):
        raise error

    monkeypatch.setattr(
        service_module, "fetch_depth_snapshot_event", fail_fetch
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("depth-snapshot",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="snapshot-source-failure", clock=lambda: T0,
    )

    with pytest.raises(type(error), match=str(error)):
        service._default_cycle(None)

    gaps = operations.gaps(
        symbol="BTCUSDT", stream=RawStream.DEPTH_SNAPSHOT.value
    )
    assert len(gaps) == 1
    assert gaps[0].reason is reason
    assert gaps[0].recoverable
    assert gaps[0].details["classification"] == classification
    assert all(gap.reason is not GapReason.STORAGE_FAILURE for gap in gaps)
    alerts = operations.alerts(limit=100)
    assert any(
        value.event == "DEPTH_SNAPSHOT_SOURCE_FAILURE" for value in alerts
    )
    assert all(value.event != "STORAGE_FAILURE" for value in alerts)


def test_depth_snapshot_write_failure_is_labeled_storage(
    tmp_path, monkeypatch
):
    operations, low, raw = _stores(tmp_path)
    snapshot_event = RawArchiveEvent(
        source="BINANCE_USDTM_PUBLIC",
        symbol="BTCUSDT",
        market_type=MarketType.PERPETUAL,
        stream=RawStream.DEPTH_SNAPSHOT,
        event_time=T0,
        received_time=T0,
        stored_time=T0,
        point_in_time_available_at=T0,
        payload={
            "lastUpdateId": 100,
            "E": int(T0.timestamp() * 1_000),
            "T": int(T0.timestamp() * 1_000) - 1,
            "symbol": "BTCUSDT",
            "bids": [["100", "1"]],
            "asks": [["101", "1"]],
        },
        sequence=100,
        quality_status=DataQualityStatus.VALID,
    )
    monkeypatch.setattr(
        service_module,
        "fetch_depth_snapshot_event",
        lambda **_: snapshot_event,
    )

    def fail_write(*_, **__):
        raise OSError("snapshot disk failure")

    monkeypatch.setattr(
        service_module, "write_depth_snapshot_event", fail_write
    )
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("depth-snapshot",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="snapshot-storage-failure", clock=lambda: T0,
    )

    with pytest.raises(OSError, match="snapshot disk failure"):
        service._default_cycle(None)

    gaps = operations.gaps(
        symbol="BTCUSDT", stream=RawStream.DEPTH_SNAPSHOT.value
    )
    assert len(gaps) == 1
    assert gaps[0].reason is GapReason.STORAGE_FAILURE
    assert not gaps[0].recoverable
    assert gaps[0].details["classification"] == "LOCAL_STORAGE"
    assert any(
        value.event == "STORAGE_FAILURE"
        for value in operations.alerts(limit=100)
    )


def test_depth_snapshot_service_adapts_clock_to_millisecond_precision(
    tmp_path, monkeypatch
):
    operations, low, raw = _stores(tmp_path)
    observed = {}

    def fail_fetch(*, symbol, clock, **_):
        observed["clock"] = clock()
        raise RuntimeError("stop after clock inspection")

    monkeypatch.setattr(service_module, "fetch_depth_snapshot_event", fail_fetch)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("depth-snapshot",),
            mode=CollectorMode.ONCE, duration_seconds=0,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="snapshot-clock-precision", clock=lambda: T0.replace(microsecond=123456),
    )

    with pytest.raises(RuntimeError, match="clock inspection"):
        service._default_cycle(None)

    assert observed["clock"].microsecond == 123000


def test_depth_snapshot_writer_uses_event_quality_status(tmp_path):
    _, _, raw = _stores(tmp_path)
    event = RawArchiveEvent(
        source="BINANCE_USDTM_PUBLIC",
        symbol="BTCUSDT",
        market_type=MarketType.PERPETUAL,
        stream=RawStream.DEPTH_SNAPSHOT,
        event_time=T0,
        received_time=T0,
        stored_time=T0,
        point_in_time_available_at=T0,
        payload={"lastUpdateId": 100, "bids": [], "asks": []},
        sequence=100,
        quality_status=DataQualityStatus.VALID,
    )

    manifest = collectors.write_depth_snapshot_event(raw, event=event)

    assert manifest.row_count == 1
    assert manifest.quality_status is DataQualityStatus.VALID


def test_live_depth_snapshot_network_failure_keeps_source_classification(
    tmp_path, monkeypatch
):
    timestamp = int(T0.timestamp() * 1_000)

    class Connection:
        def recv(self, timeout=None):
            return json.dumps({
                "e": "depthUpdate",
                "E": timestamp,
                "T": timestamp,
                "s": "BTCUSDT",
                "U": 101,
                "u": 101,
                "pu": 100,
                "b": [["100", "1"]],
                "a": [["101", "1"]],
            })

        def close(self):
            pass

    def fail_fetch(**_):
        raise DerivativesNetworkError("snapshot endpoint unavailable")

    monkeypatch.setattr(
        service_module, "fetch_depth_snapshot_event", fail_fetch
    )
    operations, low, raw = _stores(tmp_path)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=("BTCUSDT",), streams=("depth-live",),
            mode=CollectorMode.ONCE, duration_seconds=0,
            live_chunk_seconds=1, max_events_per_chunk=1,
            queue_capacity=2, batch_size=1,
        ),
        operations=operations, low_store=low, raw_archive=raw,
        collector_id="live-snapshot-network-failure",
        connection_factory=lambda _: Connection(), clock=lambda: T0,
    )

    with pytest.raises(
        DerivativesNetworkError, match="snapshot endpoint unavailable"
    ):
        service._collect_live("BTCUSDT", PublicStreamKind.DIFF_DEPTH)

    snapshot_gaps = operations.gaps(
        symbol="BTCUSDT", stream=RawStream.DEPTH_SNAPSHOT.value
    )
    assert len(snapshot_gaps) == 1
    assert snapshot_gaps[0].reason is GapReason.NETWORK_OUTAGE
    assert all(
        value.reason is not GapReason.STORAGE_FAILURE
        for value in snapshot_gaps
    )
    assert all(
        value.event != "STORAGE_FAILURE"
        for value in operations.alerts(limit=100)
    )
