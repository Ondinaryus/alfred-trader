"""Pure Phase 9 orchestration; model outputs remain unchanged and auditable."""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from alfred_trader.decision import make_trade_idea
from alfred_trader.domain import Action, RiskDecision
from alfred_trader.position import PositionAction, PositionDecision, PositionState
from alfred_trader.risk import assess_position_management, assess_risk

from .contracts import (
    ContextualAction, DecisionContext, EntryOrchestration, ExitOrchestration,
    ShadowTrack,
)


def _contextual_action(context: DecisionContext) -> tuple[ContextualAction, tuple[str, ...]]:
    intelligence = context.intelligence
    reasons: list[str] = []
    regime = intelligence.regime
    if context.stale_or_unknown:
        reasons.append("Intelligence contains UNKNOWN, UNAVAILABLE, or STALE inputs; no directional inference is substituted.")
        return ContextualAction.ABSTAIN, tuple(reasons)
    if regime.volatility.value == "EXTREME" or regime.event_macro_risk.value == "EXTREME":
        reasons.append("Extreme volatility or event risk vetoes contextual entry.")
        return ContextualAction.CONTEXT_VETO, tuple(reasons)
    if regime.liquidity.value in {"THIN", "STRESSED"}:
        reasons.append("Liquidity state requires reduced contextual exposure.")
        return ContextualAction.RISK_REDUCE, tuple(reasons)
    if intelligence.disagreements:
        reasons.extend(intelligence.disagreements)
        return ContextualAction.RISK_REDUCE, tuple(reasons)
    reasons.append("Context is available and does not veto the unchanged model output.")
    return ContextualAction.ALLOW, tuple(reasons)


def orchestrate_entry(
    context: DecisionContext,
    *,
    equity: float,
    current_drawdown: float = 0.0,
    entry_brain: Callable = make_trade_idea,
    track: ShadowTrack = ShadowTrack.CHALLENGER,
) -> EntryOrchestration:
    raw = entry_brain(context.market_snapshot)
    base_risk = assess_risk(
        raw, equity=equity, volatility=context.market_snapshot.volatility,
        current_drawdown=current_drawdown,
    )
    if track is ShadowTrack.BASELINE:
        final = raw.action.value if base_risk.approved else Action.WAIT.value
        return EntryOrchestration(context, track, raw, ContextualAction.ALLOW,
                                  ("Baseline track does not consume Phase 8 contextual filters.",),
                                  base_risk, final, tuple(base_risk.reasons))
    contextual, contextual_reasons = _contextual_action(context)
    risk = base_risk
    if contextual is ContextualAction.RISK_REDUCE and base_risk.approved and raw.action is not Action.WAIT:
        risk = assess_risk(raw, equity=equity, requested_risk_pct=0.0025,
                           volatility=context.market_snapshot.volatility,
                           current_drawdown=current_drawdown)
    allowed = contextual in {ContextualAction.ALLOW, ContextualAction.RISK_REDUCE}
    final = raw.action.value if allowed and risk.approved else Action.WAIT.value
    return EntryOrchestration(context, track, raw, contextual, contextual_reasons,
                              risk, final, tuple((*contextual_reasons, *risk.reasons)))


def orchestrate_exit(
    context: DecisionContext,
    position: PositionState,
    *,
    exit_brain: Callable[[PositionState, object, object], PositionDecision] | None = None,
    data_is_fresh: bool | None = None,
    kill_switch_active: bool = False,
) -> ExitOrchestration:
    point = context.as_of
    hard_stop = (
        position.direction is Action.LONG and position.current_price <= position.current_stop
    ) or (
        position.direction is Action.SHORT and position.current_price >= position.current_stop
    )
    if hard_stop:
        decision = PositionDecision(
            PositionAction.EMERGENCY_EXIT, 1.0, 1.0, None,
            ("HARD_STOP",), ("Hard stop precedence forced emergency exit.",),
            point, "hard-stop-v1",
        )
    elif exit_brain is None:
        decision = PositionDecision(
            PositionAction.HOLD, 0.5, 0.0, None, ("NO_EXIT_BRAIN",),
            ("No Exit Brain was supplied; shadow runner preserves the position.",),
            point, "exit-brain-unavailable-v1",
        )
    else:
        decision = exit_brain(position, context.market_snapshot, context.market_snapshot)
    fresh = context.intelligence.market.availability.value == "AVAILABLE" if data_is_fresh is None else data_is_fresh
    assessment = assess_position_management(
        position, decision, kill_switch_active=kill_switch_active,
        data_is_fresh=fresh,
    )
    if hard_stop:
        final = PositionAction.EMERGENCY_EXIT
    elif not assessment.approved:
        final = PositionAction.HOLD
    else:
        final = decision.action
    return ExitOrchestration(context, position, decision, assessment.approved,
                             assessment.reasons, final,
                             tuple((*decision.human_readable_reasons, *assessment.reasons)))
