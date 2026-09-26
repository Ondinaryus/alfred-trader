"""Factual observation services and permanent Phase 3 research memory.

The seed records below reproduce documented evidence.  Their wording is
intentionally descriptive: none turns an association into a causal claim and
none asserts that a proposed remedy will improve trading performance.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .audit import persist_observation, persist_research_item
from .memory import EvolutionMemory
from .models import (
    AuditActor,
    Observation,
    ResearchItem,
    Severity,
)


PHASE3_RESULTS_SOURCE = "docs/PHASE_3_RESULTS.md"
PHASE3_OBSERVATION_TIMESTAMP = datetime(2026, 9, 21, tzinfo=timezone.utc)

PHASE3_ALL_RUNS_LOST_ID = "P3-O-0001"
PHASE3_LOW_ENTRY_RECALL_ID = "P3-O-0002"
PHASE3_UNSTABLE_SELECTIVITY_ID = "P3-O-0003"
PHASE3_ADAPTIVE_RELATIVE_RESULTS_ID = "P3-O-0004"
PHASE3_SOL_EXIT_ACTIVITY_ID = "P3-O-0005"
PHASE3_NO_EXIT_FULL_ID = "P3-O-0006"
PHASE3_TECHNICAL_FEATURE_SCOPE_ID = "P3-O-0007"
PHASE3_NON_CROSS_FITTED_EXIT_INPUT_ID = "P3-O-0008"
PHASE3_PERPETUAL_MECHANICS_MISSING_ID = "P3-O-0009"
PHASE3_NARROW_HOLDOUT_ID = "P3-O-0010"


def _phase3_observations() -> tuple[Observation, ...]:
    source = PHASE3_RESULTS_SOURCE
    created_at = PHASE3_OBSERVATION_TIMESTAMP
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    return (
        Observation(
            observation_id=PHASE3_ALL_RUNS_LOST_ID,
            created_at=created_at,
            source=source,
            component="PHASE_3_EVALUATION",
            category="UNTOUCHED_PERFORMANCE",
            severity=Severity.HIGH,
            summary=(
                "All nine untouched Baseline A, Challenger B, and Challenger C "
                "strategy runs recorded negative net returns; no challenger earned promotion."
            ),
            metrics={
                "strategy_runs": 9,
                "profitable_runs": 0,
                "promoted_challengers": 0,
            },
            affected_symbols=symbols,
            affected_regimes=("strongly_rising_holdout",),
            evidence=(
                "Untouched returns ranged from -0.3867% to -7.1130% across the nine comparisons.",
                "The documented conclusion is that no Challenger B or C earned promotion.",
            ),
        ),
        Observation(
            observation_id=PHASE3_LOW_ENTRY_RECALL_ID,
            created_at=created_at,
            source=source,
            component="ENTRY_MODEL",
            category="PREDICTIVE_RECALL",
            severity=Severity.HIGH,
            summary="The frozen Entry Brain recorded very low LONG and SHORT recall.",
            metrics={
                "validation_long_recall": 0.0065,
                "validation_short_recall": 0.0061,
                "untouched_long_recall": 0.0206,
                "untouched_short_recall": 0.0140,
            },
            affected_symbols=symbols,
            evidence=(
                "High accuracy was documented as largely reflecting imbalanced labels, not useful recall.",
            ),
        ),
        Observation(
            observation_id=PHASE3_UNSTABLE_SELECTIVITY_ID,
            created_at=created_at,
            source=source,
            component="ENTRY_POLICY",
            category="SELECTIVITY",
            severity=Severity.HIGH,
            summary=(
                "Challenger C completed only 3 BTC and 5 ETH trades but completed "
                "150 SOL trades in the same untouched interval."
            ),
            metrics={
                "BTCUSDT_challenger_c_trades": 3,
                "ETHUSDT_challenger_c_trades": 5,
                "SOLUSDT_challenger_c_trades": 150,
            },
            affected_symbols=symbols,
            evidence=(
                "The Phase 3 report labels this unstable selectivity a failure rather than robust abstention.",
            ),
        ),
        Observation(
            observation_id=PHASE3_ADAPTIVE_RELATIVE_RESULTS_ID,
            created_at=created_at,
            source=source,
            component="EXIT_MODEL",
            category="RELATIVE_PERFORMANCE",
            severity=Severity.HIGH,
            summary=(
                "Challenger B improved ETH net return relative to Baseline A but "
                "degraded BTC and SOL net return in the untouched comparison."
            ),
            metrics={
                "BTCUSDT_baseline_a_return": -0.068358,
                "BTCUSDT_challenger_b_return": -0.070854,
                "ETHUSDT_baseline_a_return": -0.071130,
                "ETHUSDT_challenger_b_return": -0.060565,
                "SOLUSDT_baseline_a_return": -0.053893,
                "SOLUSDT_challenger_b_return": -0.061641,
            },
            affected_symbols=symbols,
            affected_regimes=("strongly_rising_holdout",),
            evidence=(
                "This is a relative comparison on one holdout and does not establish why outcomes differed.",
            ),
        ),
        Observation(
            observation_id=PHASE3_SOL_EXIT_ACTIVITY_ID,
            created_at=created_at,
            source=source,
            component="EXIT_POLICY",
            category="PARTIAL_REDUCE_ACTIVITY",
            severity=Severity.HIGH,
            summary=(
                "SOL adaptive variants recorded substantial partial-profit and "
                "position-reduction activity without improved net returns."
            ),
            metrics={
                "SOLUSDT_challenger_b_partial_reduce_fills": 103,
                "SOLUSDT_challenger_c_partial_reduce_fills": 169,
                "SOLUSDT_challenger_b_return": -0.061641,
                "SOLUSDT_challenger_c_return": -0.067481,
            },
            affected_symbols=("SOLUSDT",),
            evidence=(
                "The report describes frequent SOL partial exits and higher turnover as an investigation lead.",
            ),
        ),
        Observation(
            observation_id=PHASE3_NO_EXIT_FULL_ID,
            created_at=created_at,
            source=source,
            component="EXIT_MODEL",
            category="ACTION_COVERAGE",
            severity=Severity.MEDIUM,
            summary="The fitted Exit Brain emitted no EXIT_FULL action in the untouched run.",
            metrics={"untouched_exit_full_actions": 0},
            affected_symbols=symbols,
            evidence=(
                "A separate deterministic integration test demonstrated the action capability; the fitted model did not use it here.",
            ),
        ),
        Observation(
            observation_id=PHASE3_TECHNICAL_FEATURE_SCOPE_ID,
            created_at=created_at,
            source=source,
            component="FEATURE_SET",
            category="FEATURE_SCOPE",
            severity=Severity.MEDIUM,
            summary="The current Entry and Exit models use technical OHLCV features only.",
            metrics={"technical_ohlcv_only": True, "asset_count": 3},
            affected_symbols=symbols,
            evidence=(
                "No derivatives, order-book, news, social, on-chain, or cross-asset regime feature was used.",
            ),
        ),
        Observation(
            observation_id=PHASE3_NON_CROSS_FITTED_EXIT_INPUT_ID,
            created_at=created_at,
            source=source,
            component="EXIT_DATASET",
            category="STACKED_FEATURE_PROVENANCE",
            severity=Severity.HIGH,
            summary="Exit training does not yet use cross-fitted Entry probabilities.",
            metrics={"entry_probabilities_cross_fitted": False},
            affected_symbols=symbols,
            evidence=(
                "The report notes that the current stacked feature can be more optimistic than a fully out-of-fold design.",
            ),
        ),
        Observation(
            observation_id=PHASE3_PERPETUAL_MECHANICS_MISSING_ID,
            created_at=created_at,
            source=source,
            component="BACKTEST_ACCOUNTING",
            category="PERPETUAL_SIMULATION_SCOPE",
            severity=Severity.HIGH,
            summary=(
                "Historical funding, mark price, borrow availability, liquidation, "
                "and perpetual-contract mechanics are not modeled."
            ),
            metrics={
                "funding_modeled": False,
                "mark_price_modeled": False,
                "perpetual_contract_mechanics_modeled": False,
            },
            affected_symbols=symbols,
            evidence=(
                "SHORT results are synthetic spot-price simulations and funding is reported as unmodeled, not zero.",
            ),
        ),
        Observation(
            observation_id=PHASE3_NARROW_HOLDOUT_ID,
            created_at=created_at,
            source=source,
            component="EVALUATION",
            category="HOLDOUT_COVERAGE",
            severity=Severity.HIGH,
            summary="The first Phase 3 untouched holdout covers only two bullish months.",
            metrics={
                "holdout_months": 2,
                "holdout_start": "2023-11-01T00:00:00+00:00",
                "holdout_end_exclusive": "2024-01-01T00:00:00+00:00",
            },
            affected_symbols=symbols,
            affected_regimes=("strongly_rising_holdout",),
            evidence=(
                "One interval cannot establish generalization and must not be reused for tuning.",
            ),
        ),
    )


PHASE3_OBSERVATIONS = _phase3_observations()
PERMANENT_PHASE3_OBSERVATIONS = PHASE3_OBSERVATIONS


class ObservationService:
    """Create factual observations and seed stable historical evidence."""

    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def create(
        self,
        observation: Observation,
        *,
        actor: AuditActor | str = AuditActor.HUMAN,
        reason: str = "Factual observation added to Evolution research memory.",
    ) -> Observation:
        persist_observation(
            self.memory,
            observation,
            actor=actor,
            reason=reason,
        )
        return observation

    def seed_phase3(
        self,
        *,
        actor: AuditActor | str = AuditActor.SYSTEM,
    ) -> tuple[Observation, ...]:
        """Ensure all canonical Phase 3 facts exist, without duplicate audits."""

        stored: list[Observation] = []
        for observation in PHASE3_OBSERVATIONS:
            try:
                existing = self.memory.get_observation(observation.observation_id)
            except KeyError:
                persist_observation(
                    self.memory,
                    observation,
                    actor=actor,
                    reason=(
                        "Permanent documented Phase 3 evidence seeded into "
                        "Evolution research memory."
                    ),
                    if_absent=True,
                )
                existing = self.memory.get_observation(observation.observation_id)
            if existing != observation:
                raise ValueError(
                    "Canonical Phase 3 observation ID collision: "
                    f"{observation.observation_id}."
                )
            stored.append(existing)
        return tuple(stored)


class ResearchItemService:
    """Persist external/internal research as evidence data, with an audit."""

    def __init__(self, memory: EvolutionMemory) -> None:
        self.memory = memory

    def create(
        self,
        research_item: ResearchItem,
        *,
        actor: AuditActor | str = AuditActor.HUMAN,
        reason: str = "Research evidence added to Evolution memory as data.",
    ) -> ResearchItem:
        persist_research_item(
            self.memory,
            research_item,
            actor=actor,
            reason=reason,
        )
        return research_item


def create_observation(
    memory: EvolutionMemory,
    observation: Observation,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Factual observation added to Evolution research memory.",
) -> Observation:
    return ObservationService(memory).create(
        observation, actor=actor, reason=reason
    )


def create_research_item(
    memory: EvolutionMemory,
    research_item: ResearchItem,
    *,
    actor: AuditActor | str = AuditActor.HUMAN,
    reason: str = "Research evidence added to Evolution memory as data.",
) -> ResearchItem:
    return ResearchItemService(memory).create(
        research_item, actor=actor, reason=reason
    )


def seed_phase3_observations(
    memory: EvolutionMemory,
    *,
    actor: AuditActor | str = AuditActor.SYSTEM,
) -> tuple[Observation, ...]:
    return ObservationService(memory).seed_phase3(actor=actor)


seed_permanent_phase3_observations = seed_phase3_observations
add_observation = create_observation
add_research_item = create_research_item


__all__ = [
    "ObservationService",
    "PERMANENT_PHASE3_OBSERVATIONS",
    "PHASE3_ADAPTIVE_RELATIVE_RESULTS_ID",
    "PHASE3_ALL_RUNS_LOST_ID",
    "PHASE3_LOW_ENTRY_RECALL_ID",
    "PHASE3_NARROW_HOLDOUT_ID",
    "PHASE3_NON_CROSS_FITTED_EXIT_INPUT_ID",
    "PHASE3_NO_EXIT_FULL_ID",
    "PHASE3_OBSERVATIONS",
    "PHASE3_OBSERVATION_TIMESTAMP",
    "PHASE3_PERPETUAL_MECHANICS_MISSING_ID",
    "PHASE3_RESULTS_SOURCE",
    "PHASE3_SOL_EXIT_ACTIVITY_ID",
    "PHASE3_TECHNICAL_FEATURE_SCOPE_ID",
    "PHASE3_UNSTABLE_SELECTIVITY_ID",
    "ResearchItemService",
    "add_observation",
    "add_research_item",
    "create_observation",
    "create_research_item",
    "seed_permanent_phase3_observations",
    "seed_phase3_observations",
]
