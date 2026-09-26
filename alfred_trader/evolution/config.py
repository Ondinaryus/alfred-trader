"""Protected Constitution and controlled-autonomy configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from .models import ChangeLevel


@dataclass(frozen=True)
class ProtectedConstitution:
    """Controls the Evolution Engine may reference but can never mutate.

    Values mirror present hard production boundaries where they exist.  Fields
    not yet implemented by the trading runtime are conservative governance
    requirements for future work; their presence does not claim enforcement in
    current paper/backtest code.
    """

    maximum_account_risk_per_trade: float = 0.005
    global_maximum_leverage: int = 10
    daily_loss_limit: float = 0.02
    portfolio_loss_limit: float = 0.02
    drawdown_kill_switch: float = 0.07
    liquidation_safety_required: bool = True
    risk_engine_final_veto: bool = True
    hard_stop_precedence: bool = True
    exchange_security_controls_required: bool = True
    credentials_from_environment_only: bool = True
    withdrawals_permitted: bool = False
    live_trading_enabled: bool = False
    point_in_time_required: bool = True
    validation_before_promotion_required: bool = True
    audit_logging_required: bool = True
    version: str = "protected-constitution-v1"


PROTECTED_CONSTITUTION = ProtectedConstitution()


_PROTECTED_KEY_ALIASES = frozenset(
    {
        "maximum_account_risk_per_trade",
        "max_account_risk_per_trade",
        "account_risk_limit",
        "risk_per_trade",
        "requested_risk_pct",
        "global_maximum_leverage",
        "global_max_leverage",
        "maximum_leverage",
        "max_leverage",
        "hard_max_leverage",
        "daily_loss_limit",
        "portfolio_loss_limit",
        "portfolio_loss_limits",
        "drawdown_kill_switch",
        "drawdown_kill_switches",
        "liquidation_safety_required",
        "liquidation_safety_requirements",
        "risk_engine_final_veto",
        "risk_engine_veto",
        "hard_stop_precedence",
        "exchange_security_controls",
        "exchange_security_controls_required",
        "api_credential_rules",
        "credentials_from_environment_only",
        "withdrawal_permissions",
        "withdrawals_permitted",
        "live_trading_enable_control",
        "live_trading_enabled",
        "point_in_time_required",
        "no_future_leakage",
        "validation_before_promotion_required",
        "audit_logging_required",
    }
)


def protected_override_paths(configuration: Mapping[str, object]) -> tuple[str, ...]:
    """Return any recursively nested attempts to set protected policy fields."""

    found: list[str] = []

    def walk(value: object, path: str) -> None:
        if isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
            return
        if not isinstance(value, Mapping):
            return
        for raw_key, item in value.items():
            key = str(raw_key).strip().lower()
            item_path = f"{path}.{key}" if path else key
            if key in _PROTECTED_KEY_ALIASES:
                found.append(item_path)
            walk(item, item_path)

    walk(configuration, "")
    return tuple(found)


def validate_experiment_configuration(configuration: Mapping[str, object]) -> None:
    """Reject even value-preserving protected overrides.

    Experiments store only a versioned Risk Engine *reference*.  Allowing a
    copied value would create an ambiguous alternate source of truth.
    """

    paths = protected_override_paths(configuration)
    if paths:
        raise ValueError(
            "Experimental configuration cannot override the Protected Constitution: "
            + ", ".join(paths)
        )


def assert_training_permitted(configuration: Mapping[str, object], action: str) -> None:
    """Fail closed for immutable data-accumulation-only experiments.

    A readiness report never flips this flag.  A future explicit research task
    must create a new versioned experiment before manifests, candidates,
    training, evaluation or promotion can begin.
    """

    if configuration.get("training_permitted") is False:
        raise ValueError(
            f"{action} is forbidden while this experiment is DATA_ACCUMULATING "
            "and training_permitted=False; create a new versioned experiment."
        )


@dataclass(frozen=True)
class ExperimentBudget:
    max_experiments_per_cycle: int = 3
    max_concurrent_experiments: int = 1
    max_failed_experiments_per_cycle: int = 2
    max_candidates_per_component: int = 3

    def __post_init__(self) -> None:
        if min(
            self.max_experiments_per_cycle,
            self.max_concurrent_experiments,
            self.max_failed_experiments_per_cycle,
            self.max_candidates_per_component,
        ) < 1:
            raise ValueError("Evolution experiment budgets must be positive.")


@dataclass(frozen=True)
class EvolutionConfig:
    database_path: Path = Path("data/evolution.db")
    budget: ExperimentBudget = field(default_factory=ExperimentBudget)
    automatic_diagnostics: bool = False
    automatic_research: bool = False
    automatic_hypothesis_generation: bool = False
    automatic_candidate_build: bool = False
    automatic_training: bool = False
    automatic_shadow: bool = False
    automatic_promotion: bool = False
    automatic_code_change: bool = False
    automatic_live_trading_change: bool = False

    @property
    def automation_enabled(self) -> bool:
        return any(
            (
                self.automatic_diagnostics,
                self.automatic_research,
                self.automatic_hypothesis_generation,
                self.automatic_candidate_build,
                self.automatic_training,
                self.automatic_shadow,
                self.automatic_promotion,
                self.automatic_code_change,
                self.automatic_live_trading_change,
            )
        )


@dataclass(frozen=True)
class ProtectedChangeRecommendation:
    recommendation_id: str
    created_at: datetime
    proposed_field: str
    proposed_value: object
    evidence: tuple[str, ...]
    reason: str
    change_level: ChangeLevel = ChangeLevel.LEVEL_E_PROTECTED_CHANGE
    applied: bool = False

    def __post_init__(self) -> None:
        if self.change_level is not ChangeLevel.LEVEL_E_PROTECTED_CHANGE:
            raise ValueError("Protected recommendations are always Level E.")
        if self.applied:
            raise ValueError(
                "The Evolution Engine may recommend a protected change but cannot apply it."
            )
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        object.__setattr__(self, "created_at", self.created_at.astimezone(timezone.utc))
        if self.proposed_field not in _PROTECTED_KEY_ALIASES:
            raise ValueError("Recommendation does not identify a protected field.")
        if not self.recommendation_id.strip() or not self.reason.strip() or not self.evidence:
            raise ValueError("Protected change recommendations require ID, evidence, and reason.")
