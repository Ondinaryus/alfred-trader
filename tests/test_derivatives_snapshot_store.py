from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.feature_store import (
    FEATURE_ROW_SCHEMA_VERSION,
    DerivativesFeatureRow,
    SQLiteDerivativesFeatureStore,
    feature_dataset_fingerprint,
    replay_feature_rows,
)
from alfred_trader.derivatives.snapshot import (
    DERIVATIVES_FEATURE_NAMES,
    DERIVATIVES_FEATURE_VERSION,
    AdaptiveExitDerivativesContext,
    ExecutionLiquidityContext,
    FeatureObservation,
    RiskDerivativesContext,
    build_derivatives_snapshot,
)


UTC = timezone.utc
T = datetime(2026, 9, 20, 12, tzinfo=UTC)


def _observation(
    name: str,
    value: float,
    *,
    event_time: datetime = T,
    available_at: datetime = T,
    dataset_id: str | None = None,
    quality: DataQualityStatus = DataQualityStatus.VALID,
) -> FeatureObservation:
    return FeatureObservation(
        name=name,
        value=value,
        event_time=event_time,
        point_in_time_available_at=available_at,
        dataset_id=dataset_id or f"dataset-{name}",
        quality_status=quality,
        source="binance-public",
    )


def _complete_observations(*, value: float = 1.0) -> list[FeatureObservation]:
    return [_observation(name, value) for name in DERIVATIVES_FEATURE_NAMES]


def test_snapshot_has_explicit_availability_mask_and_full_coverage():
    snapshot = build_derivatives_snapshot("btcusdt", T, _complete_observations())

    assert snapshot.symbol == "BTCUSDT"
    assert snapshot.feature_version == DERIVATIVES_FEATURE_VERSION
    assert snapshot.coverage_score == pytest.approx(100.0)
    assert all(snapshot.availability_mask.values())
    assert snapshot.source_dataset_ids == tuple(
        sorted(f"dataset-{name}" for name in DERIVATIVES_FEATURE_NAMES)
    )


def test_unavailable_is_none_not_numeric_zero_and_lowers_coverage():
    observations = _complete_observations()
    observations = [item for item in observations if item.name != "open_interest"]
    snapshot = build_derivatives_snapshot("BTCUSDT", T, observations)

    assert snapshot.value("open_interest") is None
    assert snapshot.availability_mask["open_interest"] is False
    assert snapshot.availability["open_interest"].quality_status is DataQualityStatus.UNAVAILABLE
    assert snapshot.coverage_score < 100.0


def test_stale_observation_is_visible_but_not_counted_as_usable_coverage():
    old = T - timedelta(minutes=10)
    snapshot = build_derivatives_snapshot(
        "BTCUSDT",
        T,
        [_observation("open_interest", 100.0, event_time=old, available_at=old)],
        freshness_limits={"open_interest": timedelta(minutes=5)},
    )

    assert snapshot.is_available("open_interest")
    assert not snapshot.is_fresh("open_interest")
    assert snapshot.availability["open_interest"].quality_status is DataQualityStatus.LATE
    assert snapshot.coverage_score == 0.0


def test_future_or_late_arriving_event_cannot_change_earlier_snapshot():
    original = [_observation("open_interest", 100.0, event_time=T - timedelta(minutes=5), available_at=T)]
    future_event = _observation(
        "open_interest",
        999.0,
        event_time=T + timedelta(minutes=1),
        available_at=T + timedelta(minutes=2),
        dataset_id="future",
    )
    late_revision = _observation(
        "open_interest",
        777.0,
        event_time=T - timedelta(minutes=10),
        available_at=T + timedelta(seconds=1),
        dataset_id="late",
    )

    before = build_derivatives_snapshot("BTCUSDT", T, original)
    after = build_derivatives_snapshot("BTCUSDT", T, original + [future_event, late_revision])
    assert before.values == after.values
    assert before.source_dataset_ids == after.source_dataset_ids


def test_feature_row_fingerprint_and_replay_are_deterministic():
    snapshot = build_derivatives_snapshot("BTCUSDT", T, _complete_observations())
    first = DerivativesFeatureRow.from_snapshot(snapshot)
    second = DerivativesFeatureRow.from_snapshot(snapshot)

    assert first.fingerprint == second.fingerprint
    assert feature_dataset_fingerprint([first]) == feature_dataset_fingerprint([second])
    assert replay_feature_rows([second, first]) == (first,)


def test_feature_store_is_append_only_and_as_of_is_point_in_time(tmp_path):
    store = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    row = DerivativesFeatureRow.from_snapshot(
        build_derivatives_snapshot("BTCUSDT", T, _complete_observations())
    )

    assert store.save(row)
    assert not store.save(row)
    assert store.as_of("BTCUSDT", T - timedelta(seconds=1)) is None
    assert store.as_of("BTCUSDT", T) == row
    assert store.rows(symbol="BTCUSDT") == (row,)


def test_feature_store_rejects_conflicting_immutable_identity(tmp_path):
    store = SQLiteDerivativesFeatureStore(tmp_path / "features.sqlite3")
    row = DerivativesFeatureRow.from_snapshot(
        build_derivatives_snapshot("BTCUSDT", T, _complete_observations())
    )
    store.save(row)
    changed = DerivativesFeatureRow(
        symbol=row.symbol,
        timestamp=row.timestamp,
        available_at=row.available_at,
        features={**row.features, "funding": 2.0},
        availability_mask=row.availability_mask,
        stale_mask=row.stale_mask,
        source_dataset_ids=row.source_dataset_ids,
        coverage_score=row.coverage_score,
    )
    with pytest.raises(ValueError, match="immutable content"):
        store.save(changed)


def test_schema_and_phase3_safe_future_hooks_are_explicit():
    row = DerivativesFeatureRow.from_snapshot(
        build_derivatives_snapshot("BTCUSDT", T, _complete_observations())
    )
    assert row.schema_version == FEATURE_ROW_SCHEMA_VERSION
    assert AdaptiveExitDerivativesContext(None, None, None, None, None, 0).coverage_score == 0
    assert RiskDerivativesContext(None, True, False, False, 0).liquidity_coverage_lost
    assert ExecutionLiquidityContext(None, None, None, None).expected_slippage_bps is None


def test_feature_row_rejects_unavailable_numeric_value():
    snapshot = build_derivatives_snapshot("BTCUSDT", T, _complete_observations())
    row = DerivativesFeatureRow.from_snapshot(snapshot)
    mask = dict(row.availability_mask)
    mask["funding"] = False
    with pytest.raises(ValueError, match="None"):
        replace(row, availability_mask=mask, fingerprint="")
