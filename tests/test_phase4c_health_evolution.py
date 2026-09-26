from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from alfred_trader.derivatives.archive import (
    ArchiveResult,
    ArchiveRun,
    ArchiveRunStatus,
    ArchiveStream,
    DerivativesArchiveStore,
    archive_records_fingerprint,
)
from alfred_trader.derivatives.events import DataQualityStatus, DerivativesEventMetadata
from alfred_trader.derivatives.health import ArchiveHealthService, human_health_report
from alfred_trader.derivatives.models import BINANCE_USDTM_SOURCE, MarketType
from alfred_trader.derivatives.operations import (
    ArchiveOperationsStore,
    DataGap,
    FeedHealth,
    GapReason,
    RuntimeState,
    StreamRuntimeInterval,
)
from alfred_trader.derivatives.positioning import (
    DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    OpenInterestRecord,
    PositioningRatioFamily,
    PositioningRatioRecord,
    TakerBuySellRecord,
)
from alfred_trader.derivatives.raw_archive import (
    ParquetRawArchive,
    RawArchiveEvent,
    RawStream,
)
from alfred_trader.derivatives.readiness import (
    ComponentArchiveSnapshot,
    ReadinessComponent,
    evaluate_derivatives_data_readiness,
)
from alfred_trader.evolution.bootstrap import FOUNDATION_HYPOTHESIS_ID, bootstrap_evolution_foundation
from alfred_trader.evolution.experiments import ExperimentService
from alfred_trader.evolution.gates import PromotionGateEngine
from alfred_trader.evolution.memory import EvolutionMemory
from alfred_trader.evolution.models import (
    AuditActor,
    CandidateArtifact,
    CandidateArtifactType,
    CandidateStatus,
    ChangeLevel,
    Experiment,
    ExperimentStatus,
    GateDefinition,
    GateType,
    PromotionGateSet,
)
from alfred_trader.evolution.phase4b import PHASE4B_EXPERIMENT_ID, PHASE4B_GATE_SET_ID
from alfred_trader.evolution.phase4c import register_phase4c_data_health_observation
from alfred_trader.evolution.registry import ComponentRegistry


UTC = timezone.utc
T0 = datetime(2026, 9, 23, 12, tzinfo=UTC)
START = T0 - timedelta(hours=1)


def _metadata(event_type, at, dataset_id):
    return DerivativesEventMetadata(
        source=BINANCE_USDTM_SOURCE, symbol="BTCUSDT",
        market_type=MarketType.PERPETUAL, event_type=event_type,
        event_time=at, received_time=T0, stored_time=T0,
        point_in_time_available_at=at,
        dataset_id=dataset_id,
        dataset_version=DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
    )


def _save_low(store, stream, records, dataset_id, *, start=START, end=T0):
    fingerprint = archive_records_fingerprint(records)
    run = ArchiveRun(
        f"run-{dataset_id}", dataset_id, DERIVATIVES_INTELLIGENCE_DATASET_VERSION,
        BINANCE_USDTM_SOURCE, "BTCUSDT", MarketType.PERPETUAL, stream, "15m",
        start, end, start, end, T0, T0, ArchiveRunStatus.COMPLETE,
        DataQualityStatus.VALID, len(records), fingerprint,
    )
    store.save(ArchiveResult(run, tuple(records)))


def test_open_interest_expected_row_coverage(tmp_path):
    store = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    records = tuple(
        OpenInterestRecord(_metadata("OPEN_INTEREST_HISTORY", START + timedelta(minutes=15*i), "oi"), 100+i, 1000+i, "15m")
        for i in range(4)
    )
    _save_low(store, ArchiveStream.OPEN_INTEREST_HISTORY, records, "oi")
    health = ArchiveHealthService(
        operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"), low_frequency=store,
        clock=lambda: T0,
    ).stream_health("BTCUSDT")[0]
    assert health.expected_rows == 4
    assert health.observed_rows == 4
    assert health.coverage_pct == 100


def test_taker_expected_row_coverage_detects_missing_interval(tmp_path):
    store = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    records = tuple(
        TakerBuySellRecord(_metadata("TAKER_BUY_SELL_VOLUME", START + timedelta(minutes=15*i), "taker"), "15m", 2, 1, 2)
        for i in range(3)
    )
    _save_low(store, ArchiveStream.TAKER_BUY_SELL, records, "taker")
    health = ArchiveHealthService(
        operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"), low_frequency=store,
        clock=lambda: T0,
    ).stream_health("BTCUSDT")[1]
    assert health.expected_rows == 4
    assert health.coverage_pct == 75
    assert health.status.value == "DEGRADED"


def test_health_exposes_global_positioning_and_funding_coverage(tmp_path):
    store = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    at = T0 - timedelta(minutes=15)
    positioning = PositioningRatioRecord(
        _metadata("GLOBAL_LONG_SHORT_ACCOUNT_RATIO", at, "global"),
        PositioningRatioFamily.GLOBAL_ACCOUNTS, "15m", 0.6, 0.4, 1.5,
    )
    _save_low(
        store, ArchiveStream.GLOBAL_ACCOUNT_RATIO, (positioning,), "global",
        start=T0 - timedelta(minutes=15), end=T0,
    )
    funding_metadata = SimpleNamespace(
        dataset_id="funding", dataset_version="v1", symbol="BTCUSDT",
        start_time=T0 - timedelta(hours=8), end_time=T0,
    )
    funding_record = SimpleNamespace(funding_time=T0 - timedelta(hours=8))

    class FundingStore:
        def list_metadata(self, *, kind=None):
            return (funding_metadata,)

        def load_dataset(self, dataset_id, dataset_version):
            return SimpleNamespace(records=(funding_record,))

    row = ArchiveHealthService(
        operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"),
        low_frequency=store, historical_store=FundingStore(), clock=lambda: T0,
    ).symbol_health("BTCUSDT")
    by_name = {value.stream: value for value in row.streams}
    assert row.global_positioning_coverage_pct == 100.0
    assert row.funding_coverage_pct == 100.0
    assert by_name["GLOBAL_ACCOUNT_RATIO"].observed_rows == 1
    assert by_name["FUNDING_RATES"].observed_rows == 1


def test_zero_liquidations_is_not_missing_when_stream_connected(tmp_path):
    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    raw.record_unavailable(
        dataset_id="liq-zero", symbol="BTCUSDT", stream=RawStream.FORCE_ORDER,
        requested_start=START, requested_end=T0,
        reason="NO_LIQUIDATION_OBSERVED_DURING_CONNECTED_WINDOW",
        quality_status=DataQualityStatus.SOURCE_LIMITED,
    )
    ops.record_runtime(StreamRuntimeInterval(
        "connected", "collector", "BINANCE", "BTCUSDT", "FORCE_ORDER",
        RuntimeState.CONNECTED, START, T0, {"events": 0},
    ))
    health = ArchiveHealthService(operations=ops, raw_archive=raw, clock=lambda: T0)
    liquidation = health.stream_health("BTCUSDT")[3]
    assert liquidation.observed_rows == 0
    assert liquidation.coverage_pct == 100
    assert liquidation.status.value == "HEALTHY"


def test_orderbook_valid_runtime_coverage(tmp_path):
    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    for identifier, state, start, end in (
        ("valid", RuntimeState.BOOK_VALID, START, START + timedelta(minutes=45)),
        ("invalid", RuntimeState.BOOK_INVALID, START + timedelta(minutes=45), T0),
    ):
        ops.record_runtime(StreamRuntimeInterval(
            identifier, "collector", "BINANCE", "BTCUSDT", "DEPTH_DIFF",
            state, start, end,
        ))
    health = ArchiveHealthService(operations=ops, clock=lambda: T0)
    book = health.stream_health("BTCUSDT")[-1]
    assert book.coverage_pct == 75


def test_unresolved_gap_degrades_stream_health(tmp_path):
    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    ops.record_runtime(StreamRuntimeInterval(
        "connected", "collector", "BINANCE", "BTCUSDT", "AGGREGATE_TRADE",
        RuntimeState.CONNECTED, START, T0,
    ))
    ops.save_gap(DataGap(
        "gap", "BINANCE", "BTCUSDT", "AGGREGATE_TRADE",
        T0 - timedelta(minutes=2), T0 - timedelta(minutes=1),
        GapReason.NETWORK_OUTAGE, False, created_at=T0,
    ))
    agg = ArchiveHealthService(operations=ops, clock=lambda: T0).stream_health("BTCUSDT")[2]
    assert agg.status.value == "DEGRADED"
    assert agg.unresolved_gap_count == 1


def test_human_health_cli_text_has_symbols_and_gaps(tmp_path):
    rows = ArchiveHealthService(operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"), clock=lambda: T0).all_symbols()
    text = human_health_report(rows)
    assert "BTCUSDT" in text and "Unresolved gaps" in text


def test_daily_summary_scopes_coverage_and_gaps_to_requested_utc_day(tmp_path):
    target_day = date(2026, 9, 21)
    start = datetime(2026, 9, 21, tzinfo=UTC)
    end = start + timedelta(days=1)
    following_start = end
    following_end = following_start + timedelta(days=1)
    low = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    oi_records = (
        OpenInterestRecord(
            _metadata("OPEN_INTEREST_HISTORY", start, "oi-target"),
            100, 1000, "15m",
        ),
    )
    taker_records = tuple(
        TakerBuySellRecord(
            _metadata("TAKER_BUY_SELL_VOLUME", start + timedelta(minutes=15 * index), "taker-target"),
            "15m", 2, 1, 2,
        )
        for index in range(2)
    )
    _save_low(
        low, ArchiveStream.OPEN_INTEREST_HISTORY, oi_records, "oi-target",
        start=start, end=end,
    )
    _save_low(
        low, ArchiveStream.TAKER_BUY_SELL, taker_records, "taker-target",
        start=start, end=end,
    )
    # A complete-looking later day must not improve the requested day's coverage.
    later_oi = tuple(
        OpenInterestRecord(
            _metadata("OPEN_INTEREST_HISTORY", following_start + timedelta(minutes=15 * index), "oi-later"),
            200 + index, 2000 + index, "15m",
        )
        for index in range(96)
    )
    later_taker = tuple(
        TakerBuySellRecord(
            _metadata("TAKER_BUY_SELL_VOLUME", following_start + timedelta(minutes=15 * index), "taker-later"),
            "15m", 2, 1, 2,
        )
        for index in range(96)
    )
    _save_low(
        low, ArchiveStream.OPEN_INTEREST_HISTORY, later_oi, "oi-later",
        start=following_start, end=following_end,
    )
    _save_low(
        low, ArchiveStream.TAKER_BUY_SELL, later_taker, "taker-later",
        start=following_start, end=following_end,
    )

    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    for identifier, stream, state, interval_end in (
        ("agg-target", RawStream.AGGREGATE_TRADE.value, RuntimeState.CONNECTED, start + timedelta(hours=12)),
        ("liq-target", RawStream.FORCE_ORDER.value, RuntimeState.CONNECTED, start + timedelta(hours=6)),
        ("book-target", RawStream.DEPTH_DIFF.value, RuntimeState.BOOK_VALID, start + timedelta(hours=18)),
    ):
        ops.record_runtime(StreamRuntimeInterval(
            identifier, "collector", "BINANCE", "BTCUSDT", stream,
            state, start, interval_end,
        ))
    for identifier, stream, state in (
        ("agg-later", RawStream.AGGREGATE_TRADE.value, RuntimeState.CONNECTED),
        ("liq-later", RawStream.FORCE_ORDER.value, RuntimeState.CONNECTED),
        ("book-later", RawStream.DEPTH_DIFF.value, RuntimeState.BOOK_VALID),
    ):
        ops.record_runtime(StreamRuntimeInterval(
            identifier, "collector", "BINANCE", "BTCUSDT", stream,
            state, following_start, following_end,
        ))
    ops.save_gap(DataGap(
        "spanning-gap", "BINANCE", "BTCUSDT", RawStream.AGGREGATE_TRADE.value,
        end - timedelta(minutes=30), end + timedelta(minutes=30),
        GapReason.NETWORK_OUTAGE, False, created_at=T0,
    ))
    ops.save_gap(DataGap(
        "later-gap", "BINANCE", "BTCUSDT", RawStream.AGGREGATE_TRADE.value,
        following_start + timedelta(hours=1), following_start + timedelta(hours=3),
        GapReason.NETWORK_OUTAGE, False, created_at=T0,
    ))

    summary = ArchiveHealthService(
        operations=ops, low_frequency=low, clock=lambda: T0,
    ).generate_daily_summary("btcusdt", target_day)
    assert summary.oi_coverage_pct == pytest.approx(100 / 96)
    assert summary.taker_coverage_pct == pytest.approx(200 / 96)
    assert summary.agg_trade_connected_pct == 50
    assert summary.liquidation_connected_pct == 25
    assert summary.orderbook_valid_pct == 75
    assert summary.gap_count == 1
    assert summary.largest_gap_seconds == 30 * 60
    # Positioning and funding are now required health inputs; this legacy
    # fixture intentionally omits them and must fail closed as UNAVAILABLE.
    assert summary.status.value == "UNAVAILABLE"
    assert summary.row_counts_by_stream["OPEN_INTEREST_HISTORY"] == 1
    assert summary.row_counts_by_stream["TAKER_BUY_SELL"] == 2
    assert summary.row_counts_by_stream["GLOBAL_ACCOUNT_RATIO"] == 0
    assert summary.row_counts_by_stream["FUNDING_RATES"] == 0
    assert summary.coverage_by_stream["AGGREGATE_TRADE"] == 50
    assert len(summary.dataset_fingerprints) == 2


def test_completed_daily_summary_is_not_marked_stale_by_current_clock(tmp_path):
    target_day = date(2026, 9, 20)
    start = datetime(2026, 9, 20, tzinfo=UTC)
    end = start + timedelta(days=1)
    low = DerivativesArchiveStore(tmp_path / "low.sqlite3")
    oi_records = tuple(
        OpenInterestRecord(
            _metadata("OPEN_INTEREST_HISTORY", start + timedelta(minutes=15 * index), "oi-full"),
            100 + index, 1000 + index, "15m",
        )
        for index in range(96)
    )
    taker_records = tuple(
        TakerBuySellRecord(
            _metadata("TAKER_BUY_SELL_VOLUME", start + timedelta(minutes=15 * index), "taker-full"),
            "15m", 2, 1, 2,
        )
        for index in range(96)
    )
    _save_low(
        low, ArchiveStream.OPEN_INTEREST_HISTORY, oi_records, "oi-full",
        start=start, end=end,
    )
    _save_low(
        low, ArchiveStream.TAKER_BUY_SELL, taker_records, "taker-full",
        start=start, end=end,
    )
    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    for identifier, stream, state in (
        ("agg", RawStream.AGGREGATE_TRADE.value, RuntimeState.CONNECTED),
        ("liq", RawStream.FORCE_ORDER.value, RuntimeState.CONNECTED),
        ("book", RawStream.DEPTH_DIFF.value, RuntimeState.BOOK_VALID),
    ):
        ops.record_runtime(StreamRuntimeInterval(
            identifier, "collector", "BINANCE", "BTCUSDT", stream,
            state, start, end,
        ))
    health = ArchiveHealthService(
        operations=ops, low_frequency=low, clock=lambda: T0,
    )
    # Current all-stream health is intentionally not healthy: the old fixture
    # has no global-positioning/funding archive and its observations are stale.
    assert health.symbol_health("BTCUSDT").status is not FeedHealth.HEALTHY
    summary = health.generate_daily_summary("BTCUSDT", target_day)
    assert summary.status.value == "UNAVAILABLE"
    assert summary.status is not FeedHealth.STALE
    assert summary.oi_coverage_pct == 100
    assert summary.taker_coverage_pct == 100
    assert summary.agg_trade_connected_pct == 100
    assert summary.liquidation_connected_pct == 100
    assert summary.orderbook_valid_pct == 100


def test_daily_summary_excludes_runtime_intervals_touching_only_day_boundary(tmp_path):
    target_day = date(2026, 9, 21)
    start = datetime(2026, 9, 21, tzinfo=UTC)
    end = start + timedelta(days=1)
    ops = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    for identifier, stream, state in (
        ("agg-before", RawStream.AGGREGATE_TRADE.value, RuntimeState.CONNECTED),
        ("liq-before", RawStream.FORCE_ORDER.value, RuntimeState.CONNECTED),
        ("book-before", RawStream.DEPTH_DIFF.value, RuntimeState.BOOK_VALID),
    ):
        ops.record_runtime(StreamRuntimeInterval(
            identifier, "collector", "BINANCE", "BTCUSDT", stream,
            state, start - timedelta(hours=1), start,
        ))
        ops.record_runtime(StreamRuntimeInterval(
            identifier.replace("before", "after"), "collector", "BINANCE",
            "BTCUSDT", stream, state, end, end + timedelta(hours=1),
        ))
    summary = ArchiveHealthService(
        operations=ops, clock=lambda: T0,
    ).generate_daily_summary("BTCUSDT", target_day)
    assert summary.agg_trade_connected_pct is None
    assert summary.liquidation_connected_pct is None
    assert summary.orderbook_valid_pct is None
    assert summary.status.value == "UNAVAILABLE"


def test_current_and_daily_raw_health_count_canonical_events_not_manifest_rows(tmp_path):
    target_day = date(2026, 9, 21)
    start = datetime(2026, 9, 21, tzinfo=UTC)
    end = start + timedelta(days=1)

    def event(sequence: int, seconds: int) -> RawArchiveEvent:
        event_time = start + timedelta(seconds=seconds)
        return RawArchiveEvent(
            BINANCE_USDTM_SOURCE, "BTCUSDT", MarketType.PERPETUAL,
            RawStream.AGGREGATE_TRADE, event_time, event_time, event_time,
            event_time,
            {
                "a": sequence, "p": "64000", "q": "0.1", "f": sequence,
                "l": sequence, "T": int(event_time.timestamp() * 1_000),
                "m": False,
            },
            sequence,
        )

    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: end)
    raw.write(
        dataset_id="health-overlap-a", events=(event(1, 1), event(2, 2)),
        requested_start=start, requested_end=end,
    )
    raw.write(
        dataset_id="health-overlap-b", events=(event(2, 2), event(3, 3)),
        requested_start=start, requested_end=end,
    )
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    operations.record_runtime(StreamRuntimeInterval(
        "health-agg", "collector", "BINANCE", "BTCUSDT",
        RawStream.AGGREGATE_TRADE.value, RuntimeState.CONNECTED, start, end,
    ))
    health = ArchiveHealthService(
        operations=operations, raw_archive=raw, clock=lambda: end,
    )

    agg = next(
        row for row in health.stream_health("BTCUSDT")
        if row.stream == RawStream.AGGREGATE_TRADE.value
    )
    summary = health.generate_daily_summary("BTCUSDT", target_day)

    assert agg.observed_rows == 3
    assert (agg.first_sequence, agg.last_sequence) == (1, 3)
    assert summary.row_counts_by_stream[RawStream.AGGREGATE_TRADE.value] == 3


def _readiness_report(ready=True):
    start = T0 - timedelta(days=91 if ready else 1)
    rows = tuple(
        ComponentArchiveSnapshot(
            symbol, component, start, T0, 10_000, 0.99, 0.0,
            valid_coverage=0.99 if component is ReadinessComponent.ORDERBOOK else None,
        )
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
        for component in ReadinessComponent
    )
    return evaluate_derivatives_data_readiness(rows, observed_regime_count=3, evaluated_at=T0)


def _memory(tmp_path):
    memory = EvolutionMemory(tmp_path / "evolution.sqlite3")
    bootstrap_evolution_foundation(
        memory, phase3_artifact_root=tmp_path / "missing", include_demonstration=False
    )
    experiment = Experiment(
        experiment_id=PHASE4B_EXPERIMENT_ID,
        hypothesis_id=FOUNDATION_HYPOTHESIS_ID, created_at=T0,
        target_component="DERIVATIVES_DATA", baseline_version="technical-v1",
        candidate_version="derivatives-v1", status=ExperimentStatus.PLANNED,
        symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT"), timeframes=("15m",),
        train_period="NOT_DEFINED", calibration_period="NOT_DEFINED",
        validation_period="NOT_DEFINED", untouched_test_period="NOT_OPENED",
        feature_version="derivatives-features-v1", label_version="NOT_DEFINED",
        model_version="NOT_TRAINED",
        configuration={"data_status": "DATA_ACCUMULATING", "training_permitted": False},
        primary_metrics=("data_coverage",), secondary_metrics=(),
        promotion_gate_set_id=PHASE4B_GATE_SET_ID,
        created_by=AuditActor.SYSTEM.value,
        change_level=ChangeLevel.LEVEL_B_SANDBOX_EXPERIMENT,
    )
    ExperimentService(memory).create(experiment)
    gates = PromotionGateSet(
        PHASE4B_GATE_SET_ID, PHASE4B_EXPERIMENT_ID, T0,
        (GateDefinition("g", "coverage", GateType.MINIMUM, "coverage", 0.95, "data gate"),),
    )
    PromotionGateEngine(memory).create(gates)
    return memory


def test_evolution_data_health_observation_is_idempotent(tmp_path):
    memory = _memory(tmp_path)
    report = _readiness_report(False)
    first = register_phase4c_data_health_observation(memory, report)
    second = register_phase4c_data_health_observation(memory, report)
    assert first.created and not second.created
    assert first.observation == second.observation


def test_readiness_observation_does_not_train_or_promote(tmp_path):
    memory = _memory(tmp_path)
    register_phase4c_data_health_observation(memory, _readiness_report(True))
    experiment = memory.get_experiment(PHASE4B_EXPERIMENT_ID)
    assert experiment.status is ExperimentStatus.PLANNED
    assert not memory.list_candidates()
    assert not memory.list_experiment_results()
    assert not memory.list_promotion_decisions()
    assert memory.count("training_jobs") == 0


def test_experiment_cannot_bypass_data_accumulation_boundary(tmp_path):
    memory = _memory(tmp_path)
    with pytest.raises(ValueError, match="training_permitted=False"):
        ExperimentService(memory).transition(
            PHASE4B_EXPERIMENT_ID, ExperimentStatus.READY, reason="bypass"
        )


def test_gate_replacement_cannot_bypass_readiness(tmp_path):
    memory = _memory(tmp_path)
    with pytest.raises(ValueError, match="training_permitted=False"):
        PromotionGateEngine(memory).replace_gates(
            PHASE4B_GATE_SET_ID,
            (GateDefinition("new", "new", GateType.MINIMUM, "coverage", 0.1, "changed"),),
        )


def test_candidate_registration_cannot_bypass_readiness(tmp_path):
    memory = _memory(tmp_path)
    candidate = CandidateArtifact(
        "candidate", CandidateArtifactType.FEATURE_SET, "v1", None,
        PHASE4B_EXPERIMENT_ID, "artifact", {}, T0, CandidateStatus.CANDIDATE,
    )
    with pytest.raises(ValueError, match="training_permitted=False"):
        ComponentRegistry(memory).register(candidate)


@pytest.mark.parametrize(
    "relative,expected",
    (
        ("docs/PHASE_3_RESULTS.md", "b2ad2b7c1fbf7920576b5c2783f96c3169e847a333984088bd436c1322e465f0"),
        ("artifacts/phase4/known-research-2023-12/phase4_results.json", "f00ecaffc2201cc7d14f293e730f45dbacd821020ae6ebf07150f8d6bd392bb9"),
        ("artifacts/phase4b/recent-2026-08-25_2026-09-23/phase4b_results.json", "7546b76c2c3c8ddcc3e8c4e77610c5c3aa91ab9ff08cd2c6302ec2fc4c86bdb0"),
        ("artifacts/phase3/models/entry-xgb-v1-20260921T183604Z/model.joblib", "386ae0198469f2fe6e30fc656caa204a5dbfd6da35acb19f286709578e1f368d"),
        ("artifacts/phase3/models/exit-xgb-v1-20260921T183604Z/model.joblib", "503728d704cec8f5c798d9dea6d575558a98cbfa45c64d845b9e79e15f80d4e2"),
        ("artifacts/phase3/models/phase3-bundle-v1-20260921T183604Z/model.joblib", "7b66e17cfbb82f0b09c119b1932ba5972a372e108d3bf31a374fe7f210dd9ea0"),
    ),
)
def test_frozen_research_artifact_hashes_unchanged(relative, expected):
    assert hashlib.sha256(Path(relative).read_bytes()).hexdigest() == expected
