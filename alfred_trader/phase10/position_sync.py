"""Phase 9 → Phase 10 V2 PositionOutcome lifecycle synchronizer.

Reads fully closed Phase 9 positions and creates immutable V2 PositionOutcome
records. Does not modify Phase 9 or V1 data.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping

from alfred_trader.phase9 import ShadowStore, ShadowTrack
from alfred_trader.phase9.contracts import ShadowPosition, EVIDENCE_FORMAT_VERSION
from alfred_trader.phase10.position_contracts import OutcomeQuality, PositionOutcome, _utc
from alfred_trader.phase10.position_store import PositionOutcomeStore


UTC = timezone.utc


@dataclass(frozen=True)
class SyncResult:
    """Result of synchronizing closed positions."""
    scanned_closed: int
    created: int
    already_present: int
    partial: int
    invalid: int
    skipped_open: int
    errors: tuple[str, ...]


class PositionOutcomeSynchronizer:
    """Standalone synchronizer for Phase 9 → Phase 10 V2 lifecycle.

    Reads Phase 9 closed positions and creates PositionOutcome records.
    All Phase 9 access is read-only.
    """

    def __init__(
        self,
        phase9_store: ShadowStore,
        outcome_store: PositionOutcomeStore,
    ) -> None:
        self.phase9 = phase9_store
        self.outcomes = outcome_store

    def sync_closed_positions(self, *, as_of: datetime | None = None) -> SyncResult:
        """Synchronize all fully closed positions up to as_of (or all if None).

        Returns a structured result with counts.
        """
        errors: list[str] = []
        scanned_closed = 0
        created = 0
        already_present = 0
        partial = 0
        invalid = 0
        skipped_open = 0

        for track in (ShadowTrack.BASELINE, ShadowTrack.CHALLENGER):
            positions = self.phase9.positions(track=track)
            for pos in positions:
                # Skip open positions
                if pos.state.is_open or pos.close_time is None:
                    skipped_open += 1
                    continue

                # as_of filter
                if as_of is not None and pos.close_time > as_of:
                    skipped_open += 1
                    continue

                scanned_closed += 1
                result = self._sync_single_position(pos)

                if result == "created":
                    created += 1
                elif result == "already_present":
                    already_present += 1
                elif result == "partial":
                    partial += 1
                elif result == "invalid":
                    invalid += 1
                elif isinstance(result, str) and result.startswith("error:"):
                    errors.append(result[6:])
                    invalid += 1

        return SyncResult(
            scanned_closed=scanned_closed,
            created=created,
            already_present=already_present,
            partial=partial,
            invalid=invalid,
            skipped_open=skipped_open,
            errors=tuple(errors),
        )

    def _sync_single_position(self, pos: ShadowPosition) -> str:
        """Sync one closed position. Returns result category."""
        # Eligibility checks
        eligibility = self._check_eligibility(pos)
        if eligibility is not True:
            return f"error:{eligibility}"

        # Build PositionOutcome
        outcome = self._build_outcome(pos)
        if outcome is None:
            return "error:build_failed"

        # Classify quality
        quality, notes = self._classify_quality(pos, outcome)
        if quality == OutcomeQuality.INVALID:
            return f"error:{','.join(notes)}"
        outcome = replace(outcome, quality=quality, quality_notes=notes, fingerprint="")

        # Save immutably
        try:
            inserted = self.outcomes.save_position_outcome(outcome)
        except ValueError as exc:
            return f"error:conflict:{exc}"

        if inserted:
            return "created"
        else:
            return "already_present"

    def _check_eligibility(self, pos: ShadowPosition) -> str | bool:
        """Return True if eligible, or error reason string if not."""
        if pos.state.is_open:
            return "position_not_closed"
        if pos.close_time is None:
            return "missing_close_time"
        if pos.state.entry_time is None:
            return "missing_entry_time"
        if pos.close_time < pos.state.entry_time:
            return "close_before_entry"
        if pos.state.entry_price <= 0:
            return "invalid_entry_price"
        if pos.state.position_size <= 0:
            return "invalid_initial_quantity"
        if pos.state.remaining_position_size > 1e-12:
            return "position_not_fully_closed"
        if not pos.track:
            return "missing_track"
        if not pos.state.symbol:
            return "missing_symbol"
        if pos.state.direction.value not in ("LONG", "SHORT"):
            return "invalid_direction"
        if not pos.opening_trace_id:
            return "missing_opening_trace"
        # Verify opening trace exists and matches
        trace = self.phase9.get_trace(pos.opening_trace_id)
        if trace is None:
            return "opening_trace_not_found"
        if trace.get("symbol") != pos.state.symbol:
            return "opening_trace_symbol_mismatch"
        if trace.get("track") != pos.track.value:
            return "opening_trace_track_mismatch"
        return True

    def _build_outcome(self, pos: ShadowPosition) -> PositionOutcome | None:
        """Construct PositionOutcome from Phase 9 position."""
        trace = self.phase9.get_trace(pos.opening_trace_id)
        if trace is None:
            return None

        # Phase 9 persists ISO timestamps with an explicit UTC offset.
        # Reject missing, malformed, or naive evidence rather than inventing time.
        try:
            decision_time = _utc(datetime.fromisoformat(trace.get("timestamp")), "decision_time")
        except (TypeError, ValueError, OverflowError):
            return None  # _sync_single_position reports an invalid build.

        evaluations = self.phase9.evaluations_for_position(pos.position_id)
        evaluations = tuple(sorted(evaluations, key=lambda row: (
            _utc(datetime.fromisoformat(row["evaluated_at"]), "evaluated_at"),
            row["evaluation_id"],
        )))

        # Point-in-time validation
        for eval_data in evaluations:
            if (eval_data.get("track") != pos.track.value
                    or eval_data.get("position_id") != pos.position_id):
                return None  # Cross-track evidence is INVALID, never enrichment.
            eval_time = datetime.fromisoformat(eval_data["evaluated_at"])
            if eval_time < pos.state.entry_time or eval_time > pos.close_time:
                return None  # Will be marked INVALID by quality engine

        # Determine final exit price from explicit fills
        final_exit_price, exit_vwap = self._reconcile_exit_fills(evaluations, pos)
        proven_vwap, proven_quantity, evidence_notes, evidence_invalid = self._reconcile_lifecycle(evaluations, pos)
        if final_exit_price is not None:
            exit_vwap = proven_vwap

        # Determine model versions
        entry_model_version = trace.get("model_versions", {}).get("entry")
        exit_model_version = self._determine_exit_model_version(evaluations, pos)

        # Determine risk engine version
        risk_engine_version = self._determine_risk_engine_version(trace, pos)

        # Reconcile PnL
        net_pnl = pos.state.realized_pnl

        # Fees
        entry_fee = pos.entry_fee
        exit_fees = pos.exit_fees
        total_fees = (entry_fee + exit_fees) if (entry_fee is not None and exit_fees is not None) else None

        # Slippage
        estimated_slippage = pos.estimated_slippage

        # Gross PnL
        gross_pnl = None
        if total_fees is not None:
            gross_pnl = net_pnl + total_fees

        # R multiple
        dollar_risk = pos.dollar_risk if pos.dollar_risk is not None else pos.state.initial_dollar_risk
        if dollar_risk is not None and (not math.isfinite(dollar_risk) or dollar_risk <= 0):
            return None  # Reject invalid persisted risk before contract construction.
        r_multiple = None
        if dollar_risk is not None and dollar_risk > 0:
            r_multiple = net_pnl / dollar_risk

        # MFE/MAE
        mfe = pos.state.mfe
        mae = pos.state.mae
        max_favorable_r = mfe / dollar_risk if (mfe is not None and dollar_risk and dollar_risk > 0) else None
        max_adverse_r = mae / dollar_risk if (mae is not None and dollar_risk and dollar_risk > 0) else None

        # Duration
        bars_held = pos.state.bars_in_trade
        duration_seconds = int((pos.close_time - pos.state.entry_time).total_seconds())

        # Regime at exit
        regime_at_exit = self._determine_regime_at_exit(pos, evaluations)

        # Fingerprints
        source_fingerprint = pos.entry_context_fingerprint
        data_fingerprints = dict(trace.get("data_fingerprints", {}))
        evaluation_ids = tuple(e["evaluation_id"] for e in evaluations)

        outcome = PositionOutcome(
            position_outcome_id=f"pos-outcome-{pos.position_id}",
            position_id=pos.position_id,
            opening_trace_id=pos.opening_trace_id,
            track=pos.track,
            symbol=pos.state.symbol,
            direction=pos.state.direction.value,
            decision_time=decision_time,
            entry_time=pos.state.entry_time,
            close_time=pos.close_time,
            entry_price=pos.state.entry_price,
            final_exit_price=final_exit_price,
            exit_vwap=exit_vwap,
            initial_quantity=pos.state.position_size,
            closed_quantity=(proven_quantity if proven_quantity is not None
                             else pos.state.position_size - pos.state.remaining_position_size),
            gross_pnl=gross_pnl,
            entry_fee=entry_fee,
            exit_fees=exit_fees,
            total_fees=total_fees,
            estimated_slippage=estimated_slippage,
            net_pnl=net_pnl,
            dollar_risk=dollar_risk,
            r_multiple=r_multiple,
            mfe=mfe,
            mae=mae,
            max_favorable_r=max_favorable_r,
            max_adverse_r=max_adverse_r,
            bars_held=bars_held,
            duration_seconds=duration_seconds,
            regime_at_entry=pos.regime_at_entry,
            regime_at_exit=regime_at_exit,
            regime_transitions=pos.regime_transitions,
            entry_model_version=entry_model_version,
            exit_model_version=exit_model_version,
            risk_engine_version=risk_engine_version,
            source_fingerprint=source_fingerprint,
            data_fingerprints=data_fingerprints,
            evaluation_ids=evaluation_ids,
            quality=OutcomeQuality.INVALID if evidence_invalid else OutcomeQuality.PARTIAL,
            quality_notes=tuple(sorted(evidence_invalid or evidence_notes)),
            exit_reason=pos.close_reason,
        )
        return outcome

    def _classify_quality(
        self, pos: ShadowPosition, outcome: PositionOutcome
    ) -> tuple[OutcomeQuality, tuple[str, ...]]:
        """Classify built evidence after eligibility, linkage, and PIT checks.

        Lifecycle reconciliation supplies explicit proof or deterministic notes;
        populated derived values alone never constitute independent proof.
        """
        invalid: set[str] = set(outcome.quality_notes) if outcome.quality is OutcomeQuality.INVALID else set()
        if pos.state.is_open or pos.close_time is None:
            invalid.add("position_not_closed")
        if (outcome.entry_time != pos.state.entry_time
                or outcome.close_time != pos.close_time
                or outcome.decision_time > outcome.entry_time):
            invalid.add("INVALID_TIMESTAMPS")
        if (outcome.position_id != pos.position_id
                or outcome.opening_trace_id != pos.opening_trace_id
                or outcome.track != pos.track
                or outcome.symbol != pos.state.symbol):
            invalid.add("OPENING_TRACE_MISMATCH")
        if (abs(pos.state.remaining_position_size) > 1e-12
                or abs(outcome.initial_quantity - pos.state.position_size) > 1e-12
                or abs(outcome.closed_quantity - pos.state.position_size) > 1e-12):
            invalid.add("QUANTITY_RECONCILIATION_FAILED")
        if (not math.isfinite(outcome.net_pnl)
                or outcome.net_pnl != pos.state.realized_pnl):
            invalid.add("PNL_RECONCILIATION_FAILED")
        if invalid:
            return OutcomeQuality.INVALID, tuple(sorted(invalid))

        missing = set(outcome.quality_notes)
        for field, reason in (
            ("final_exit_price", "MISSING_FINAL_EXIT_PRICE"),
            ("exit_vwap", "MISSING_EXIT_VWAP"),
            ("entry_fee", "MISSING_ENTRY_FEE"),
            ("exit_fees", "MISSING_EXIT_FEES"),
            ("total_fees", "MISSING_TOTAL_FEES"),
            ("estimated_slippage", "MISSING_SLIPPAGE"),
            ("dollar_risk", "MISSING_DOLLAR_RISK"),
            ("r_multiple", "MISSING_R_MULTIPLE"),
            ("mfe", "MISSING_MFE"),
            ("mae", "MISSING_MAE"),
            ("regime_at_entry", "MISSING_ENTRY_REGIME"),
            ("regime_at_exit", "MISSING_EXIT_REGIME"),
            ("source_fingerprint", "MISSING_SOURCE_FINGERPRINT"),
        ):
            value = getattr(outcome, field)
            if value is None or (isinstance(value, str) and not value.strip()):
                missing.add(reason)
        # PositionOutcome already validates positive risk when supplied.
        return (OutcomeQuality.PARTIAL if missing else OutcomeQuality.COMPLETE), tuple(sorted(missing))

    def _reconcile_lifecycle(
        self, evaluations: tuple[dict, ...], pos: ShadowPosition
    ) -> tuple[float | None, float | None, set[str], set[str]]:
        """Prove coverage from versioned applications, never infer missing fills."""
        notes: set[str] = set()
        invalid: set[str] = set()
        versioned = bool(evaluations) and all(
            row.get("evidence_format_version") == EVIDENCE_FORMAT_VERSION for row in evaluations
        )
        if not versioned:
            notes.add("MISSING_VERSIONED_LIFECYCLE_COVERAGE")
        closing_actions = {"EXIT_FULL", "EMERGENCY_EXIT", "TAKE_PARTIAL_PROFIT", "REDUCE_POSITION"}
        fills = [row for row in evaluations if row.get("applied_action") in closing_actions]
        quantities: list[float] = []
        deltas: list[float] = []
        prices: list[float] = []
        quantity_complete = pnl_complete = price_complete = versioned and bool(fills)
        def finite(value: object) -> bool:
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

        for row in evaluations:
            if row.get("evidence_format_version") != EVIDENCE_FORMAT_VERSION:
                continue
            quantity, delta = row.get("closed_quantity"), row.get("realized_pnl_delta")
            if row.get("applied_action") not in closing_actions:
                if quantity is None or delta is None:
                    quantity_complete = pnl_complete = False
                elif not finite(quantity) or not finite(delta) or quantity != 0 or delta != 0:
                    invalid.add("NONFILL_EVIDENCE_CONTRADICTION")
                if row.get("fill_price") is not None:
                    invalid.add("NONFILL_EVIDENCE_CONTRADICTION")
                continue
            if quantity is None:
                quantity_complete = False
            elif not finite(quantity) or quantity <= 0:
                invalid.add("QUANTITY_RECONCILIATION_FAILED")
            else:
                quantities.append(quantity)
            if delta is None:
                pnl_complete = False
            elif not finite(delta):
                invalid.add("PNL_RECONCILIATION_FAILED")
            else:
                deltas.append(delta)
            price = row.get("fill_price")
            if price is None:
                price_complete = False
            elif not finite(price) or price <= 0:
                invalid.add("INVALID_FILL_PRICE")
            else:
                prices.append(price)
            if row.get("observation_at"):
                if _utc(datetime.fromisoformat(row["observation_at"]), "observation_at") < _utc(
                    datetime.fromisoformat(row["evaluated_at"]), "evaluated_at"
                ) and row.get("applied_action") == "EMERGENCY_EXIT":
                    notes.add("STALE_FILL_EVIDENCE")

        total = sum(quantities)
        # Match the position contract's existing absolute quantity tolerance.
        if quantity_complete and abs(total - pos.state.position_size) > 1e-12:
            invalid.add("QUANTITY_RECONCILIATION_FAILED")
        quantity_proven = quantity_complete and "QUANTITY_RECONCILIATION_FAILED" not in invalid
        if not quantity_proven:
            notes.add("MISSING_QUANTITY_RECONCILIATION")
        if pnl_complete and pos.entry_fee is not None:
            if abs(sum(deltas) - pos.entry_fee - pos.state.realized_pnl) > 1e-9:
                invalid.add("PNL_RECONCILIATION_FAILED")
        else:
            notes.add("MISSING_PNL_RECONCILIATION")
        # Do not infer snapshot linkage from timestamp coincidence alone.
        final = pos.last_exit_evaluation or {}
        final_rows = [row for row in fills if row.get("evaluation_id") == final.get("evaluation_id")]
        if versioned and len(final_rows) == 1:
            for key in ("evidence_format_version", "closed_quantity", "realized_pnl_delta"):
                if final.get(key) != final_rows[0].get(key):
                    invalid.add("FINAL_EVALUATION_MISMATCH")
        elif versioned:
            notes.add("MISSING_FINAL_EVALUATION_LINK")
        if not any(self._valid_exit_regime(row, pos) for row in evaluations):
            notes.add("MISSING_EXIT_REGIME_PROOF")
        vwap = None
        if quantity_proven and price_complete and not invalid and total > 0:
            vwap = sum(price * quantity for price, quantity in zip(prices, quantities)) / total
        return vwap, total if quantity_proven and not invalid else None, notes, invalid

    def _reconcile_exit_fills(
        self, evaluations: tuple[dict, ...], pos: ShadowPosition
    ) -> tuple[float | None, float | None]:
        """Identify the persisted final fill independently of quantity evidence."""
        if pos.state.is_open or pos.close_time is None or not pos.last_exit_evaluation:
            return None, None
        final_id = pos.last_exit_evaluation.get("evaluation_id")
        if not final_id:
            return None, None

        ordered = sorted(evaluations, key=lambda row: (
            _utc(datetime.fromisoformat(row["evaluated_at"]), "evaluated_at"),
            row["evaluation_id"],
        ))
        for evaluation in ordered:
            evaluated_at = _utc(datetime.fromisoformat(evaluation["evaluated_at"]), "evaluated_at")
            if not pos.state.entry_time <= evaluated_at <= pos.close_time:
                continue
            if evaluation["evaluation_id"] != final_id or evaluated_at != pos.close_time:
                continue
            applied = evaluation.get("applied_action")
            if (evaluation.get("position_id") != pos.position_id
                    or evaluation.get("track") != pos.track.value
                    or applied not in ("EXIT_FULL", "EMERGENCY_EXIT", "TAKE_PARTIAL_PROFIT", "REDUCE_POSITION")
                    or applied != pos.state.last_position_action.value):
                return None, None
            # The position's final-evaluation snapshot must agree with its row.
            if any(evaluation.get(key) != pos.last_exit_evaluation.get(key)
                   for key in ("evaluated_at", "applied_action", "fill_price")):
                return None, None
            price = evaluation.get("fill_price")
            if isinstance(price, bool) or not isinstance(price, (int, float)):
                return None, None
            if not math.isfinite(price) or price <= 0:
                return None, None
            # Phase 9 persists no fill quantities. Neither final state nor fees
            # prove per-fill quantities, so a quantity-weighted VWAP is unknown.
            return price, None
        return None, None

    def _determine_exit_model_version(
        self, evaluations: tuple[dict, ...], pos: ShadowPosition
    ) -> str | None:
        """Use only the exact final closing fill's persisted model version."""
        # Reuse final-fill identity and lifecycle validation; no HOLD fallback.
        final_price, _ = self._reconcile_exit_fills(evaluations, pos)
        if final_price is None:
            return None
        final = pos.last_exit_evaluation
        for eval_data in evaluations:
            if eval_data.get("evaluation_id") == final.get("evaluation_id"):
                version = eval_data.get("model_version")
                if version != final.get("model_version"):
                    return None
                return version if isinstance(version, str) and version.strip() else None
        return None

    def _determine_risk_engine_version(
        self, trace: dict, pos: ShadowPosition
    ) -> str | None:
        """Extract risk engine version from opening trace."""
        risk_decision = trace.get("risk_decision", {})
        version = trace.get("risk_engine_version")
        if version is None and isinstance(risk_decision, dict):
            version = risk_decision.get("risk_engine_version")
        return version if isinstance(version, str) and version.strip() else None

    def _valid_exit_regime(self, row: dict, pos: ShadowPosition) -> bool:
        if row.get("evidence_format_version") != EVIDENCE_FORMAT_VERSION:
            return False
        if not isinstance(row.get("regime"), str) or not row["regime"].strip():
            return False
        try:
            observed = _utc(datetime.fromisoformat(row.get("regime_as_of")), "regime_as_of")
        except (TypeError, ValueError, OverflowError):
            return False
        return pos.state.entry_time <= observed <= pos.close_time

    def _determine_regime_at_exit(self, pos: ShadowPosition, evaluations: tuple[dict, ...] = ()) -> str | None:
        """Determine regime at exit from lifecycle evidence."""
        valid = [row for row in evaluations if self._valid_exit_regime(row, pos)]
        if valid:
            latest = max(valid, key=lambda row: (
                _utc(datetime.fromisoformat(row["regime_as_of"]), "regime_as_of"), row["evaluation_id"]
            ))
            return latest["regime"]
        if any(row.get("evidence_format_version") == EVIDENCE_FORMAT_VERSION for row in evaluations):
            return None
        # Legacy display fallback is not PIT proof and always remains PARTIAL.
        if pos.regime_transitions:
            return pos.regime_transitions[-1]
        return pos.regime_at_entry


def replace(obj, **changes):
    """Helper to create a new frozen dataclass instance with changes."""
    from dataclasses import replace as dc_replace
    return dc_replace(obj, **changes)
