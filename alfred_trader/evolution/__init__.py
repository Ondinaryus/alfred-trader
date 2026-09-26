"""Controlled self-improvement foundations for ALFRED Trader.

This package manages research evidence and candidate governance.  It is not an
entry/exit model and has no real-money execution authority.
"""

from .bootstrap import (
    DEMO_CANDIDATE_ID,
    DEMO_EXPERIMENT_ID,
    FOUNDATION_EXPERIMENT_ID,
    bootstrap_evolution_foundation,
    register_phase3_research_baselines,
    run_demonstration_only_flow,
)
from .config import (
    PROTECTED_CONSTITUTION,
    EvolutionConfig,
    ExperimentBudget,
    ProtectedChangeRecommendation,
    ProtectedConstitution,
    protected_override_paths,
    validate_experiment_configuration,
)
from .counterfactual import (
    CounterfactualResult,
    CounterfactualStatus,
    DataUse,
    DecisionTimeFeatureSet,
    TimedDatum,
)
from .cycles import EvolutionCycleService, ExperimentBudgetExceeded
from .diagnostics import DiagnosticCategory, DiagnosticReport, analyze_trades
from .drift import DriftMonitor, compare_metric
from .experiments import ExperimentService
from .gates import PromotionGateEngine, evaluate_gate
from .hypotheses import (
    HypothesisService,
    find_rejected_candidates,
    find_related_experiments,
    find_similar_hypotheses,
)
from .memory import EvolutionMemory, EvolutionStorageError
from .models import *  # re-export stable typed research contracts
from .observations import PHASE3_OBSERVATIONS, seed_phase3_observations
from .planner import (
    DeterministicExperimentPlanner,
    ExperimentPlan,
    PriorityFactors,
    PriorityWeights,
    rank_current_priorities,
    score_research_priority,
)
from .phase4 import (
    PHASE4A_BASELINE_VERSION,
    PHASE4A_CANDIDATE_ID,
    PHASE4A_CANDIDATE_VERSION,
    PHASE4A_EXPERIMENT_ID,
    PHASE4A_FEATURE_VERSION,
    PHASE4A_GATE_SET_ID,
    PHASE4A_LABEL_VERSION,
    PHASE4A_RESULT_ID,
    PHASE4A_RESULT_STATUS,
    Phase4EvolutionRegistration,
    Phase4KnownResearchEvidence,
    Phase4ObservationFact,
    register_phase4_known_research,
)
from .phase4b import (
    PHASE4B_DATA_STATUS,
    PHASE4B_EXPERIMENT_ID,
    PHASE4B_FEATURE_VERSION,
    ArchiveDatasetFact,
    DataAccumulationGateStatus,
    DataAccumulationRequirements,
    DataAccumulationSnapshot,
    Phase4BDataAccumulationEvidence,
    Phase4BPlanRegistration,
    SourceRetentionFact,
    evaluate_data_accumulation,
    register_phase4b_data_accumulation,
    require_data_ready_for_training,
)
from .phase4c import (
    Phase4CObservationRegistration,
    register_phase4c_data_health_observation,
)
from .registry import ComponentRegistry, aggregate_experiment_categories
from .research import (
    RESEARCH_PROVIDER_NOT_CONFIGURED,
    CodingAgent,
    CodingTask,
    ResearchAgent,
    ResearchIngestionService,
    ResearchProvider,
    UnconfiguredResearchProvider,
)
