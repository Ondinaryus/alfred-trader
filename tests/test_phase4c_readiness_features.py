from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.feature_pipeline import (
    IncrementalDerivativesFeaturePipeline,
    deterministic_feature_rebuild,
)
from alfred_trader.derivatives.feature_store import (
    DerivativesFeatureRow,
    SQLiteDerivativesFeatureStore,
)
from alfred_trader.derivatives.health import ArchiveStreamHealth, SymbolArchiveHealth
from alfred_trader.derivatives.models import MarketType
from alfred_trader.derivatives.operations import (
    ArchiveOperationsStore,
    FeatureComponentProgress,
    FeatureProgress,
    FeedHealth,
)
from alfred_trader.derivatives.raw_archive import ParquetRawArchive, RawArchiveEvent, RawStream
from alfred_trader.derivatives.readiness import (
    ComponentArchiveSnapshot,
    DerivativesReadinessPolicy,
    ReadinessComponent,
    ReadinessStatus,
    evaluate_archive_readiness,
    evaluate_derivatives_data_readiness,
    persist_readiness_report,
)
from alfred_trader.derivatives.snapshot import (
    DERIVATIVES_FEATURE_VERSION,
    build_derivatives_snapshot,
)


UTC = timezone.utc
T0 = datetime(2026, 9, 23, 12, tzinfo=UTC)
START = T0 - timedelta(days=91)


def _component(symbol, component, **changes):
    values = dict(
        symbol=symbol, component=component, archive_start=START, archive_end=T0,
        row_count=10_000, coverage=0.99, gap_pct=0.1,
        valid_coverage=0.99 if component is ReadinessComponent.ORDERBOOK else None,
    )
    values.update(changes)
    return ComponentArchiveSnapshot(**values)


def _full_snapshots(**changes):
    rows = []
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        for component in ReadinessComponent:
            rows.append(_component(symbol, component, **changes))
    return tuple(rows)


def _stream(symbol, name, coverage=99.0, rows=10_000, start=START, status=FeedHealth.HEALTHY):
    return ArchiveStreamHealth(
        symbol, "BINANCE", name, start, T0, (T0-start).total_seconds()/86400,
        T0, None, rows, coverage, 0, 0, 0, 0, 0, 0, status, (),
    )


def _symbol_health(symbol, *, book=99.0):
    streams = (
        _stream(symbol, "OPEN_INTEREST_HISTORY"),
        _stream(symbol, "TAKER_BUY_SELL"),
        _stream(symbol, "GLOBAL_ACCOUNT_RATIO"),
        _stream(symbol, "FUNDING_RATES"),
        _stream(symbol, "AGGREGATE_TRADE"),
        _stream(symbol, "FORCE_ORDER", rows=0),
        _stream(symbol, "DEPTH_DIFF", coverage=book),
    )
    return SymbolArchiveHealth(
        symbol, START, T0, 91, 99, 99, 99, 99, book, 0, T0,
        FeedHealth.HEALTHY, streams,
    )


def test_readiness_duration_gate_fails():
    report = evaluate_derivatives_data_readiness(
        _full_snapshots(archive_start=T0 - timedelta(days=30)),
        observed_regime_count=3, evaluated_at=T0,
    )
    assert not report.full_derivatives_ml_ready
    assert any("duration" in reason for reason in report.failed_reasons)


def test_readiness_coverage_gate_fails():
    report = evaluate_derivatives_data_readiness(
        _full_snapshots(coverage=0.90), observed_regime_count=3, evaluated_at=T0,
    )
    assert not report.full_derivatives_ml_ready
    assert any("coverage" in reason for reason in report.failed_reasons)


def test_readiness_gap_gate_fails():
    report = evaluate_derivatives_data_readiness(
        _full_snapshots(gap_pct=2.0), observed_regime_count=3, evaluated_at=T0,
    )
    assert not report.full_derivatives_ml_ready
    assert any("gap rate" in reason for reason in report.failed_reasons)


def test_granular_orderbook_gate_can_fail_alone():
    snapshots = list(_full_snapshots())
    target = next(i for i, value in enumerate(snapshots) if value.symbol == "BTCUSDT" and value.component is ReadinessComponent.ORDERBOOK)
    snapshots[target] = _component("BTCUSDT", ReadinessComponent.ORDERBOOK, valid_coverage=0.5)
    report = evaluate_derivatives_data_readiness(snapshots, observed_regime_count=3, evaluated_at=T0)
    assert report.component_ready[ReadinessComponent.LOW_FREQUENCY]
    assert not report.component_ready[ReadinessComponent.ORDERBOOK]


def test_low_frequency_readiness_includes_positioning_and_funding():
    row = _symbol_health("BTCUSDT")
    streams = tuple(
        replace(value, coverage_pct=50.0)
        if value.stream == "GLOBAL_ACCOUNT_RATIO" else value
        for value in row.streams
    )
    row = replace(
        row,
        streams=streams,
        global_positioning_coverage_pct=50.0,
        funding_coverage_pct=99.0,
    )
    report = evaluate_archive_readiness(
        (row,), evaluated_at=T0, observed_regime_count=3,
        fingerprint_integrity=True,
        feature_availability={
            ("BTCUSDT", component): True for component in ReadinessComponent
        },
    )
    assert not report.component_ready[ReadinessComponent.LOW_FREQUENCY]
    assert any("coverage 50.00%" in reason for reason in report.failed_reasons)


def test_low_frequency_duration_uses_youngest_required_constituent():
    row = _symbol_health("BTCUSDT")
    streams = tuple(
        replace(
            value,
            archive_start=T0 - timedelta(days=1),
            days_collected=1.0,
        )
        if value.stream == "FUNDING_RATES" else value
        for value in row.streams
    )
    report = evaluate_archive_readiness(
        (replace(row, streams=streams),), evaluated_at=T0,
        observed_regime_count=3, fingerprint_integrity=True,
        feature_availability={
            ("BTCUSDT", component): True for component in ReadinessComponent
        },
    )
    low = next(
        value for value in report.component_results
        if value.component is ReadinessComponent.LOW_FREQUENCY
    )
    assert low.calendar_days == 1.0
    assert not low.checks["minimum_calendar_days"]


def test_low_frequency_row_gate_uses_smallest_required_constituent():
    row = _symbol_health("BTCUSDT")
    streams = tuple(
        replace(value, observed_rows=100)
        if value.stream == "FUNDING_RATES" else value
        for value in row.streams
    )
    report = evaluate_archive_readiness(
        (replace(row, streams=streams),), evaluated_at=T0,
        observed_regime_count=3, fingerprint_integrity=True,
        feature_availability={
            ("BTCUSDT", component): True for component in ReadinessComponent
        },
    )
    low = next(
        value for value in report.component_results
        if value.component is ReadinessComponent.LOW_FREQUENCY
    )
    assert low.row_count == 100
    assert not low.checks["minimum_rows"]


def test_readiness_gap_rate_uses_total_unresolved_duration_not_largest_gap():
    row = _symbol_health("BTCUSDT")
    streams = tuple(
        replace(
            value,
            unresolved_gap_count=2,
            largest_gap_seconds=3600,
            total_unresolved_gap_seconds=2 * 86400,
        )
        if value.stream == "AGGREGATE_TRADE" else value
        for value in row.streams
    )
    report = evaluate_archive_readiness(
        (replace(row, streams=streams),), evaluated_at=T0,
        observed_regime_count=3, fingerprint_integrity=True,
        feature_availability={
            ("BTCUSDT", component): True for component in ReadinessComponent
        },
    )
    trade_flow = next(
        value for value in report.component_results
        if value.component is ReadinessComponent.TRADE_FLOW
    )
    assert trade_flow.gap_pct > 2.0
    assert not trade_flow.checks["maximum_gap_pct"]


def test_zero_liquidation_rows_can_be_ready_when_connected():
    snapshots = list(_full_snapshots())
    snapshots = [
        _component(value.symbol, value.component, row_count=0)
        if value.component is ReadinessComponent.LIQUIDATION_STREAM else value
        for value in snapshots
    ]
    report = evaluate_derivatives_data_readiness(snapshots, observed_regime_count=3, evaluated_at=T0)
    assert report.component_ready[ReadinessComponent.LIQUIDATION_STREAM]


def test_full_readiness_requires_regime_diversity():
    report = evaluate_derivatives_data_readiness(_full_snapshots(), observed_regime_count=2, evaluated_at=T0)
    assert not report.full_derivatives_ml_ready
    assert "observed regimes" in report.failed_reasons[-1]


def test_full_readiness_passes_all_frozen_data_gates():
    report = evaluate_derivatives_data_readiness(_full_snapshots(), observed_regime_count=3, evaluated_at=T0)
    assert report.full_derivatives_ml_ready
    assert not report.failed_reasons


def test_missing_symbol_component_fails_closed():
    report = evaluate_derivatives_data_readiness(_full_snapshots()[:-1], observed_regime_count=3, evaluated_at=T0)
    assert not report.full_derivatives_ml_ready
    assert any("missing required snapshot" in reason for reason in report.failed_reasons)


def test_future_archive_evidence_is_rejected():
    with pytest.raises(ValueError, match="predate"):
        evaluate_derivatives_data_readiness(
            (_component("BTCUSDT", ReadinessComponent.TRADE_FLOW, archive_end=T0 + timedelta(seconds=1)),),
            observed_regime_count=0, evaluated_at=T0,
        )


def test_health_adapter_reports_all_component_groups():
    availability = {
        (symbol, component): True
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
        for component in ReadinessComponent
    }
    report = evaluate_archive_readiness(
        tuple(_symbol_health(symbol) for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")),
        evaluated_at=T0, observed_regime_count=3,
        fingerprint_integrity=True, feature_availability=availability,
    )
    assert len(report.component_results) == 12
    assert report.full_derivatives_ml_ready


def test_health_adapter_preserves_orderbook_valid_coverage():
    rows = [_symbol_health("BTCUSDT", book=10), _symbol_health("ETHUSDT"), _symbol_health("SOLUSDT")]
    availability = {
        (symbol, component): True
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
        for component in ReadinessComponent
    }
    report = evaluate_archive_readiness(
        rows, evaluated_at=T0, observed_regime_count=3,
        fingerprint_integrity=True, feature_availability=availability,
    )
    btc_book = next(value for value in report.component_results if value.symbol == "BTCUSDT" and value.component is ReadinessComponent.ORDERBOOK)
    assert btc_book.status is ReadinessStatus.NOT_READY


def test_legacy_aggregate_feature_progress_cannot_satisfy_component_gates(tmp_path):
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    rows = tuple(
        _symbol_health(symbol) for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    )
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        operations.save_feature_progress(FeatureProgress(
            symbol=symbol,
            feature_version=DERIVATIVES_FEATURE_VERSION,
            last_raw_input=f"raw-{symbol}",
            last_derived_timestamp=T0,
            updated_at=T0,
            dataset_fingerprint="a" * 64,
        ))

    report = evaluate_archive_readiness(
        rows,
        evaluated_at=T0,
        observed_regime_count=3,
        fingerprint_integrity=True,
        operations=operations,
    )

    assert not report.full_derivatives_ml_ready
    assert not any(
        value.checks["feature_available"] for value in report.component_results
    )


def test_component_feature_progress_satisfies_only_its_declared_group(tmp_path):
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    rows = tuple(
        _symbol_health(symbol) for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    )
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        operations.save_feature_component_progress(FeatureComponentProgress(
            symbol=symbol,
            feature_version=DERIVATIVES_FEATURE_VERSION,
            component=ReadinessComponent.TRADE_FLOW.value,
            start_time=START,
            end_time=T0,
            updated_at=T0,
            row_count=10_000,
            dataset_fingerprint="b" * 64,
            source_fingerprints=("c" * 64,),
        ))

    report = evaluate_archive_readiness(
        rows, evaluated_at=T0, observed_regime_count=3,
        fingerprint_integrity=True, operations=operations,
    )

    assert all(
        value.checks["feature_available"]
        for value in report.component_results
        if value.component is ReadinessComponent.TRADE_FLOW
    )
    assert not any(
        value.checks["feature_available"]
        for value in report.component_results
        if value.component is not ReadinessComponent.TRADE_FLOW
    )


def test_readiness_report_persistence_is_idempotent(tmp_path):
    report = evaluate_derivatives_data_readiness(_full_snapshots(), observed_regime_count=3, evaluated_at=T0)
    store = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    first = persist_readiness_report(store, report)
    assert persist_readiness_report(store, report) == first
    assert store.latest_readiness_report()["fingerprint"] == report.fingerprint


def _raw_event():
    return RawArchiveEvent(
        "BINANCE", "BTCUSDT", MarketType.PERPETUAL, RawStream.AGGREGATE_TRADE,
        T0, T0, T0, T0, {"a": 1}, 1,
    )


def _feature_builder(manifest, events):
    return (build_derivatives_snapshot("BTCUSDT", T0, ()),)


def _event_time_feature_builder(manifest, events):
    return tuple(
        build_derivatives_snapshot("BTCUSDT", event.event_time, ())
        for event in events
    )


def test_incremental_feature_generation_resumes_from_cursor(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    raw.write(dataset_id="raw-1", events=(_raw_event(),), requested_start=T0, requested_end=T0 + timedelta(seconds=1))
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    store = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    pipeline = IncrementalDerivativesFeaturePipeline(raw_archive=raw, feature_store=store, operations=operations)
    first = pipeline.generate("BTCUSDT", _feature_builder)
    second = pipeline.generate("BTCUSDT", _feature_builder)
    assert first.rows_inserted == 1
    assert second.manifests_processed == 0


def test_incremental_feature_generation_processes_late_earlier_backfill(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    raw.write(
        dataset_id="raw-newer", events=(_raw_event(),),
        requested_start=T0, requested_end=T0 + timedelta(seconds=1),
    )
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    store = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    pipeline = IncrementalDerivativesFeaturePipeline(
        raw_archive=raw, feature_store=store, operations=operations,
    )
    assert pipeline.generate("BTCUSDT", _event_time_feature_builder).rows_inserted == 1

    backfill_time = T0 - timedelta(hours=1)
    raw.write(
        dataset_id="raw-late-backfill",
        events=(replace(
            _raw_event(), event_time=backfill_time, received_time=backfill_time,
            stored_time=backfill_time, point_in_time_available_at=backfill_time,
        ),),
        requested_start=backfill_time,
        requested_end=backfill_time + timedelta(seconds=1),
    )
    result = pipeline.generate("BTCUSDT", _event_time_feature_builder)

    assert result.manifests_processed == 1
    assert result.rows_inserted == 1
    assert result.last_raw_input == "raw-newer"
    assert set(operations.processed_feature_inputs(
        "BTCUSDT", DERIVATIVES_FEATURE_VERSION
    )) == {"raw-late-backfill", "raw-newer"}
    rebuilt = deterministic_feature_rebuild(
        raw_archive=raw,
        destination=SQLiteDerivativesFeatureStore(tmp_path / "rebuilt.sqlite3"),
        symbol="BTCUSDT",
        builder=_event_time_feature_builder,
    )
    assert rebuilt.dataset_fingerprint == result.dataset_fingerprint
    assert pipeline.generate(
        "BTCUSDT", _event_time_feature_builder
    ).manifests_processed == 0


def test_legacy_positional_cursor_replays_instead_of_skipping_late_backfill(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    newer = raw.write(
        dataset_id="raw-newer", events=(_raw_event(),),
        requested_start=T0, requested_end=T0 + timedelta(seconds=1),
    )
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    store = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    # Simulate a database written by the previous cursor-only implementation.
    store.save(DerivativesFeatureRow.from_snapshot(
        build_derivatives_snapshot("BTCUSDT", T0, ())
    ))
    operations.save_feature_progress(FeatureProgress(
        symbol="BTCUSDT", feature_version=DERIVATIVES_FEATURE_VERSION,
        last_raw_input=newer.dataset_id, last_derived_timestamp=T0,
        updated_at=T0, dataset_fingerprint=store.fingerprint(symbol="BTCUSDT"),
    ))
    backfill_time = T0 - timedelta(hours=1)
    raw.write(
        dataset_id="raw-late-backfill",
        events=(replace(
            _raw_event(), event_time=backfill_time, received_time=backfill_time,
            stored_time=backfill_time, point_in_time_available_at=backfill_time,
        ),),
        requested_start=backfill_time,
        requested_end=backfill_time + timedelta(seconds=1),
    )

    result = IncrementalDerivativesFeaturePipeline(
        raw_archive=raw, feature_store=store, operations=operations,
    ).generate("BTCUSDT", _event_time_feature_builder)

    assert result.manifests_processed == 2
    assert result.rows_inserted == 1
    assert len(store.rows(symbol="BTCUSDT")) == 2


def test_deterministic_feature_rebuild_matches_incremental(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    raw.write(dataset_id="raw-1", events=(_raw_event(),), requested_start=T0, requested_end=T0 + timedelta(seconds=1))
    source = SQLiteDerivativesFeatureStore(tmp_path / "source.sqlite3")
    pipeline = IncrementalDerivativesFeaturePipeline(
        raw_archive=raw, feature_store=source,
        operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"),
    )
    incremental = pipeline.generate("BTCUSDT", _feature_builder)
    rebuilt = deterministic_feature_rebuild(
        raw_archive=raw, destination=SQLiteDerivativesFeatureStore(tmp_path / "rebuilt.sqlite3"),
        symbol="BTCUSDT", builder=_feature_builder,
    )
    assert rebuilt.dataset_fingerprint == incremental.dataset_fingerprint


def test_feature_v1_version_is_preserved(tmp_path):
    with pytest.raises(ValueError, match="immutable"):
        IncrementalDerivativesFeaturePipeline(
            raw_archive=ParquetRawArchive(tmp_path / "raw"),
            feature_store=SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3"),
            operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"),
            feature_version="derivatives-features-v2",
        )
    assert DERIVATIVES_FEATURE_VERSION == "derivatives-features-v1"


def _indexed_venue_event(sequence: int, seconds: int) -> RawArchiveEvent:
    event_time = T0 + timedelta(seconds=seconds)
    return RawArchiveEvent(
        "BINANCE", "BTCUSDT", MarketType.PERPETUAL,
        RawStream.AGGREGATE_TRADE, event_time, event_time, event_time, event_time,
        {
            "a": sequence, "p": "64000", "q": "0.1", "f": sequence,
            "l": sequence, "T": int(event_time.timestamp() * 1_000), "m": False,
        },
        sequence,
    )


def test_incremental_and_rebuild_features_consume_only_canonical_events(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    raw.write(
        dataset_id="canonical-a",
        events=(_indexed_venue_event(1, 0), _indexed_venue_event(2, 1)),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    repeated = replace(
        _indexed_venue_event(2, 1),
        received_time=T0 + timedelta(seconds=10),
        stored_time=T0 + timedelta(seconds=10),
        point_in_time_available_at=T0 + timedelta(seconds=10),
    )
    raw.write(
        dataset_id="canonical-b",
        events=(repeated, _indexed_venue_event(3, 2)),
        requested_start=T0 + timedelta(seconds=1),
        requested_end=T0 + timedelta(minutes=1),
    )
    source = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    pipeline = IncrementalDerivativesFeaturePipeline(
        raw_archive=raw, feature_store=source,
        operations=ArchiveOperationsStore(tmp_path / "ops.sqlite3"),
    )

    incremental = pipeline.generate("BTCUSDT", _event_time_feature_builder)
    rebuilt = deterministic_feature_rebuild(
        raw_archive=raw,
        destination=SQLiteDerivativesFeatureStore(tmp_path / "rebuilt.sqlite3"),
        symbol="BTCUSDT",
        builder=_event_time_feature_builder,
    )

    assert incremental.manifests_processed == 2
    assert incremental.rows_considered == incremental.rows_inserted == 3
    assert rebuilt.rows_considered == rebuilt.rows_inserted == 3
    assert rebuilt.dataset_fingerprint == incremental.dataset_fingerprint
