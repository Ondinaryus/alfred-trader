from datetime import datetime, timezone

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.intelligence import (
    CrowdingState,
    DerivativesIntelligence,
    crowding_state,
    price_oi_cvd_state,
)
from alfred_trader.derivatives.snapshot import FeatureObservation, build_derivatives_snapshot


T = datetime(2026, 9, 20, 12, tzinfo=timezone.utc)


def _feature(name: str, value: float) -> FeatureObservation:
    return FeatureObservation(
        name=name,
        value=value,
        event_time=T,
        point_in_time_available_at=T,
        dataset_id=f"data-{name}",
        source="binance-public",
        quality_status=DataQualityStatus.VALID,
    )


def test_price_oi_cvd_matrix_is_descriptive_and_symmetric():
    assert price_oi_cvd_state(0.01, 0.02, -10) == "PRICE_UP_OI_UP_CVD_DOWN"
    assert price_oi_cvd_state(-0.01, -0.02, 10) == "PRICE_DOWN_OI_DOWN_CVD_UP"
    assert price_oi_cvd_state(None, None, None) == (
        "PRICE_UNAVAILABLE_OI_UNAVAILABLE_CVD_UNAVAILABLE"
    )


def test_crowding_thresholds_are_context_not_directional_order():
    assert crowding_state(1.4) is CrowdingState.LONG_CROWDED
    assert crowding_state(0.6) is CrowdingState.SHORT_CROWDED
    assert crowding_state(1.0) is CrowdingState.BALANCED
    assert crowding_state(None) is CrowdingState.UNAVAILABLE


def test_intelligence_is_explainable_research_only_with_explicit_scores():
    snapshot = build_derivatives_snapshot(
        "BTCUSDT",
        T,
        [
            _feature("oi_change", 0.03),
            _feature("taker_ratio", 1.3),
            _feature("taker_delta", 0.25),
            _feature("cvd_change", 0.3),
            _feature("top_position_ls_ratio", 1.4),
            _feature("long_liquidations", 200_000),
            _feature("short_liquidations", 800_000),
            _feature("book_imbalance", 0.4),
        ],
    )
    result = DerivativesIntelligence().evaluate(snapshot, price_change=0.01)

    assert result.research_only
    assert result.crowding_state is CrowdingState.LONG_CROWDED
    assert result.price_oi_cvd_state == "PRICE_UP_OI_UP_CVD_UP"
    assert set(result.component_scores) == {
        "oi_score",
        "flow_score",
        "crowding_score",
        "liquidation_score",
        "book_score",
    }
    assert any("does not automatically imply SHORT" in text for text in result.explanations)
    assert not hasattr(result, "action")


def test_intelligence_reports_unavailable_instead_of_neutral_zero():
    snapshot = build_derivatives_snapshot("BTCUSDT", T, [])
    result = DerivativesIntelligence().evaluate(snapshot)

    assert all(value is None for value in result.component_scores.values())
    assert result.coverage_score == 0
    assert any("unavailable" in value.lower() for value in result.explanations)
