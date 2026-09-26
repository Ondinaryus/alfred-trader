from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from alfred_trader.derivatives.models import MarketType
from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.operations import (
    ArchiveOperationsStore,
    FeatureComponentProgress,
    FingerprintAudit,
    FingerprintAuditStatus,
    MarketRegimeEvidence,
)
from alfred_trader.derivatives.raw_archive import (
    ParquetRawArchive,
    RawArchiveEvent,
    RawStream,
)
from alfred_trader.derivatives.readiness import (
    DERIVATIVES_READINESS_POLICY_VERSION,
    DerivativesReadinessPolicy,
    ReadinessComponent,
    create_research_dataset_seal,
    evaluate_archive_readiness,
)
from alfred_trader.derivatives.snapshot import DERIVATIVES_FEATURE_VERSION
from alfred_trader.derivatives.regimes import (
    PersistedRegimeEvidenceProvider,
    RegimeCatalogPolicy,
    classify_regime_windows,
)
from alfred_trader.domain import Candle

from test_phase4c_readiness_features import START, T0, _symbol_health


UTC = timezone.utc
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
REQUIRED_RAW_STREAMS = (
    RawStream.AGGREGATE_TRADE,
    RawStream.DEPTH_DIFF,
    RawStream.FORCE_ORDER,
)


def _event(symbol: str, stream: RawStream, sequence: int = 1) -> RawArchiveEvent:
    event_time = START + timedelta(hours=1)
    return RawArchiveEvent(
        "BINANCE", symbol, MarketType.PERPETUAL, stream,
        event_time, event_time, event_time, event_time,
        {"source_sequence": sequence, "stream": stream.value}, sequence,
    )


def _write_required_raw(
    raw: ParquetRawArchive, *, empty_liquidations: bool = False
) -> tuple:
    manifests = []
    for symbol in SYMBOLS:
        for stream in REQUIRED_RAW_STREAMS:
            dataset_id = f"{symbol.lower()}-{stream.value.lower()}"
            if stream is RawStream.FORCE_ORDER and empty_liquidations:
                manifests.append(raw.record_unavailable(
                    dataset_id=dataset_id,
                    symbol=symbol,
                    stream=stream,
                    requested_start=START,
                    requested_end=T0,
                    reason="NO_LIQUIDATION_OBSERVED_DURING_CONNECTED_WINDOW",
                    quality_status=DataQualityStatus.SOURCE_LIMITED,
                ))
            else:
                manifests.append(raw.write(
                    dataset_id=dataset_id,
                    events=(_event(symbol, stream),),
                    requested_start=START,
                    requested_end=T0,
                ))
    return tuple(manifests)


def _persist_current_audits(
    raw: ParquetRawArchive, operations: ArchiveOperationsStore
) -> None:
    for index, item in enumerate(raw.audit_partitions(include_valid=True)):
        status = (
            FingerprintAuditStatus.PASS
            if item.issue == "PASS"
            else FingerprintAuditStatus.CORRUPT
        )
        operations.save_fingerprint_audit(FingerprintAudit(
            audit_id=(
                f"audit-{item.dataset_id or 'orphan'}-"
                f"{(item.expected_fingerprint or str(index))[:12]}"
            ),
            timestamp=T0,
            dataset_id=item.dataset_id or "UNREGISTERED",
            expected_fingerprint=item.expected_fingerprint or "UNKNOWN",
            observed_fingerprint=item.observed_fingerprint,
            status=status,
            relative_path=item.relative_path,
            details=item.issue,
        ))


def _persist_component_features(
    operations: ArchiveOperationsStore, source_fingerprint: str
) -> None:
    for symbol in SYMBOLS:
        for component in ReadinessComponent:
            operations.save_feature_component_progress(FeatureComponentProgress(
                symbol=symbol,
                feature_version=DERIVATIVES_FEATURE_VERSION,
                component=component.value,
                start_time=START,
                end_time=T0,
                updated_at=T0,
                row_count=10_000,
                dataset_fingerprint=(symbol + component.value).encode().hex()[:64].ljust(64, "0"),
                source_fingerprints=(source_fingerprint,),
            ))


def _persist_regimes(
    operations: ArchiveOperationsStore, source_fingerprint: str
) -> None:
    intervals = (
        ("TREND_UP", START + timedelta(days=1), START + timedelta(days=20)),
        ("RANGE", START + timedelta(days=30), START + timedelta(days=50)),
        ("TREND_DOWN", START + timedelta(days=60), START + timedelta(days=80)),
    )
    for index, (label, start, end) in enumerate(intervals):
        operations.save_regime_evidence(MarketRegimeEvidence(
            evidence_id=f"regime-{index}",
            symbol="BTCUSDT",
            regime=label,
            start_time=start,
            end_time=end,
            available_at=end,
            source_dataset_fingerprints=(source_fingerprint,),
            method="deterministic-close-trend-v1",
        ))


def _realistic_rows():
    values = []
    for symbol in SYMBOLS:
        row = _symbol_health(symbol)
        streams = tuple(
            replace(value, observed_rows=270)
            if value.stream == "FUNDING_RATES" else value
            for value in row.streams
        )
        values.append(replace(row, streams=streams))
    return tuple(values)


def _ready_fixture(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: T0)
    manifests = _write_required_raw(raw)
    _persist_current_audits(raw, operations)
    _persist_component_features(operations, manifests[0].fingerprint)
    _persist_regimes(operations, manifests[0].fingerprint)
    rows = _realistic_rows()
    report = evaluate_archive_readiness(
        rows,
        evaluated_at=T0,
        operations=operations,
        raw_archive=raw,
    )
    return raw, operations, rows, report, manifests


def test_v2_readiness_is_passable_with_realistic_90d_funding_and_regimes(tmp_path):
    _, _, _, report, _ = _ready_fixture(tmp_path)

    assert report.policy_version == DERIVATIVES_READINESS_POLICY_VERSION
    assert report.full_derivatives_ml_ready
    assert report.observed_regime_count == 3
    assert len(report.regime_evidence_fingerprints) == 3
    funding_checks = [
        result.checks["minimum_rows:FUNDING_RATES"]
        for result in report.component_results
        if result.component is ReadinessComponent.LOW_FREQUENCY
    ]
    assert funding_checks == [True, True, True]


def test_regime_classifier_and_persisted_provider_are_deterministic(tmp_path):
    policy = RegimeCatalogPolicy(window_bars=2, trend_return_threshold=0.02)
    candles = []
    prices = ((100.0, 103.0), (100.0, 100.5), (100.0, 97.0))
    for window_index, (opening, closing) in enumerate(prices):
        for bar in range(2):
            opened = T0 + timedelta(hours=window_index * 2 + bar)
            candles.append(Candle(
                "BTCUSDT", "1h", opened, opened + timedelta(hours=1),
                opening if bar == 0 else closing,
                max(opening, closing), min(opening, closing),
                closing, 1.0,
            ))
    first = classify_regime_windows(
        candles, source_dataset_fingerprint="d" * 64, policy=policy
    )
    second = classify_regime_windows(
        tuple(reversed(candles)),
        source_dataset_fingerprint="d" * 64,
        policy=policy,
    )
    assert first == second
    assert tuple(value.regime for value in first) == (
        "TREND_UP", "RANGE", "TREND_DOWN"
    )
    operations = ArchiveOperationsStore(tmp_path / "regimes.sqlite3")
    for value in first:
        operations.save_regime_evidence(value)
    snapshot = PersistedRegimeEvidenceProvider(operations).snapshot(
        start=first[0].start_time, end=first[-1].end_time,
        as_of=first[-1].available_at,
    )
    assert snapshot.diversity == 3
    assert len(snapshot.evidence_fingerprints) == 3


def test_empty_raw_archive_fails_fingerprint_readiness(tmp_path):
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3")
    report = evaluate_archive_readiness(
        _realistic_rows(),
        evaluated_at=T0,
        observed_regime_count=3,
        operations=operations,
        raw_archive=ParquetRawArchive(tmp_path / "empty", clock=lambda: T0),
        feature_availability={
            (symbol, component): True
            for symbol in SYMBOLS for component in ReadinessComponent
        },
    )

    assert not report.full_derivatives_ml_ready
    assert any(
        not result.checks["fingerprint_integrity"]
        for result in report.component_results
    )


def test_audited_zero_event_liquidation_evidence_passes_fingerprint_gate(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: T0)
    manifests = _write_required_raw(raw, empty_liquidations=True)
    _persist_current_audits(raw, operations)
    _persist_component_features(operations, manifests[0].fingerprint)
    _persist_regimes(operations, manifests[0].fingerprint)

    report = evaluate_archive_readiness(
        _realistic_rows(), evaluated_at=T0,
        operations=operations, raw_archive=raw,
    )

    liquidation_results = tuple(
        value for value in report.component_results
        if value.component is ReadinessComponent.LIQUIDATION_STREAM
    )
    assert report.full_derivatives_ml_ready
    assert len(liquidation_results) == len(SYMBOLS)
    assert all(value.row_count == 0 for value in liquidation_results)
    assert all(value.checks["fingerprint_integrity"] for value in liquidation_results)
    empty_audits = tuple(
        value for value in operations.fingerprint_audits()
        if value.relative_path is None
    )
    assert len(empty_audits) == len(SYMBOLS)
    assert all(value.status is FingerprintAuditStatus.PASS for value in empty_audits)


def test_unaudited_zero_event_liquidation_evidence_fails_closed(tmp_path):
    raw = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    operations = ArchiveOperationsStore(tmp_path / "ops.sqlite3", clock=lambda: T0)
    manifests = _write_required_raw(raw, empty_liquidations=True)
    # Audit every physical part but deliberately omit the explicit empty
    # liquidation-manifest audits.
    for index, item in enumerate(
        value for value in raw.audit_partitions(include_valid=True)
        if value.relative_path is not None
    ):
        operations.save_fingerprint_audit(FingerprintAudit(
            audit_id=f"physical-only-{index}", timestamp=T0,
            dataset_id=item.dataset_id or "UNREGISTERED",
            expected_fingerprint=item.expected_fingerprint or "UNKNOWN",
            observed_fingerprint=item.observed_fingerprint,
            status=FingerprintAuditStatus.PASS,
            relative_path=item.relative_path,
            details=item.issue,
        ))
    _persist_component_features(operations, manifests[0].fingerprint)
    _persist_regimes(operations, manifests[0].fingerprint)

    report = evaluate_archive_readiness(
        _realistic_rows(), evaluated_at=T0,
        operations=operations, raw_archive=raw,
    )

    assert not report.full_derivatives_ml_ready
    assert all(
        not value.checks["fingerprint_integrity"]
        for value in report.component_results
        if value.component is ReadinessComponent.LIQUIDATION_STREAM
    )


def test_new_unaudited_part_invalidates_prior_fingerprint_proof(tmp_path):
    raw, operations, rows, ready, _ = _ready_fixture(tmp_path)
    assert ready.full_derivatives_ml_ready
    raw.write(
        dataset_id="btc-new-after-audit",
        events=(_event("BTCUSDT", RawStream.AGGREGATE_TRADE, 2),),
        requested_start=START + timedelta(days=2),
        requested_end=START + timedelta(days=3),
    )

    report = evaluate_archive_readiness(
        rows, evaluated_at=T0, operations=operations, raw_archive=raw,
    )

    trade = next(
        value for value in report.component_results
        if value.symbol == "BTCUSDT"
        and value.component is ReadinessComponent.TRADE_FLOW
    )
    assert not trade.checks["fingerprint_integrity"]
    assert not report.full_derivatives_ml_ready


def test_research_seal_binds_exact_common_slice_and_validated_evidence(tmp_path):
    raw, operations, rows, report, manifests = _ready_fixture(tmp_path)
    outside_time = START - timedelta(days=2)
    outside = raw.write(
        dataset_id="outside-ready-slice",
        events=(RawArchiveEvent(
            "BINANCE", "BTCUSDT", MarketType.PERPETUAL,
            RawStream.AGGREGATE_TRADE, outside_time, outside_time,
            outside_time, outside_time, {"source_sequence": 999}, 999,
        ),),
        requested_start=outside_time,
        requested_end=START - timedelta(days=1),
    )
    # The out-of-slice part is valid, but deliberately does not belong in the seal.
    _persist_current_audits(raw, operations)

    seal = create_research_dataset_seal(
        report, rows, operations=operations, raw_archive=raw,
        feature_versions=(DERIVATIVES_FEATURE_VERSION,),
    )

    assert (seal.start_time, seal.end_time) == (START, T0)
    assert set(seal.raw_archive_fingerprints) == {
        value.fingerprint for value in manifests
    }
    assert outside.fingerprint not in seal.raw_archive_fingerprints
    assert seal.feature_fingerprints
    assert seal.readiness_report_fingerprint == report.fingerprint
    assert set(seal.regime_evidence_fingerprints) == set(
        report.regime_evidence_fingerprints
    )
    assert seal.dataset_version == "derivatives-research-dataset-v2-evidence-slice"
