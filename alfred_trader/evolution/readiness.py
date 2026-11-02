"""Starting research floors, not statistical adequacy or training authorization."""

from __future__ import annotations

from datetime import datetime, timedelta
from dataclasses import dataclass
import math

from alfred_trader.phase10.position_contracts import OutcomeQuality, PositionOutcome
from .outcome_contracts import FrozenResearchCohort, OutcomeEligibilityPolicy, OutcomeReadiness, OutcomeReceipt, digest, utc


@dataclass(frozen=True)
class ForbiddenEvidenceRegister:
    """Human-supplied inventory of frozen/opened evidence; absence is not clearance."""

    version: str
    windows: tuple[tuple[str, datetime, datetime], ...]
    outcome_ids: tuple[str, ...] = ()
    inventory_complete: bool = False

    def __post_init__(self) -> None:
        windows = tuple(sorted((identity, utc(start), utc(end)) for identity, start, end in self.windows))
        if not self.version.strip() or any(not identity.strip() or start > end for identity, start, end in windows):
            raise ValueError("Forbidden register requires a version and valid intervals.")
        object.__setattr__(self, "windows", windows)
        object.__setattr__(self, "outcome_ids", tuple(sorted(set(self.outcome_ids))))

    @property
    def fingerprint(self) -> str:
        return digest([self.version, self.windows, self.outcome_ids, self.inventory_complete])


def cohort_readiness(cohort: FrozenResearchCohort | None, policy: OutcomeEligibilityPolicy | None,
                     receipts: tuple[OutcomeReceipt, ...] | None,
                     outcomes: tuple[PositionOutcome, ...] | None,
                     register: ForbiddenEvidenceRegister | None, *,
                     excluded_ids: tuple[str, ...] | None,
                     bucket: tuple[str, str] | None = None) -> OutcomeReadiness:
    """No subset filtering: every frozen member must satisfy the evidence gates."""
    if any(value is None for value in (cohort, policy, receipts, outcomes, excluded_ids, register)):
        return OutcomeReadiness("NOT_READY", ("UNAVAILABLE_READINESS_EVIDENCE",), None, False)
    if register.inventory_complete is not True:
        return OutcomeReadiness("NOT_READY", ("UNAVAILABLE_FORBIDDEN_EVIDENCE_REGISTER",), None, False)
    reasons: set[str] = set()
    if any(role == "UNTOUCHED_TEST" for _, role in cohort.split_roles):
        reasons.add("FORBIDDEN_EVIDENCE_WINDOW")
    if len({row.source_outcome_id for row in receipts}) != len(receipts) or len({row.position_outcome_id for row in outcomes}) != len(outcomes):
        reasons.add("DUPLICATE_READINESS_EVIDENCE")
    if (cohort.policy_id, cohort.policy_version) != (policy.policy_id, policy.version):
        reasons.add("POLICY_MISMATCH")
    receipt_map = {row.source_outcome_id: row for row in receipts if row.source_id == cohort.source_id}
    outcome_map = {row.position_outcome_id: row for row in outcomes}
    rows = []
    selected_receipts = []
    for identity, fingerprint in cohort.members:
        receipt, row = receipt_map.get(identity), outcome_map.get(identity)
        if receipt is None or row is None:
            reasons.add("UNAVAILABLE_READINESS_EVIDENCE")
            continue
        if receipt.source_fingerprint != fingerprint or row.fingerprint != fingerprint:
            reasons.add("EVIDENCE_FINGERPRINT_CONFLICT")
        if row.quality is not OutcomeQuality.COMPLETE:
            reasons.add("NOT_COMPLETE")
        # Reuse ingestion provenance/canonical integrity rules, without invoking ingestion.
        from .phase10 import CompleteOutcomeAdapter
        try:
            rejection = CompleteOutcomeAdapter._rejection(row)
        except (ValueError, TypeError):
            rejection = "INVALID_OR_UNAVAILABLE_REQUIRED_LABELS"
        if rejection:
            reasons.add(rejection)
        versions = (row.entry_model_version, row.exit_model_version, row.risk_engine_version)
        if row.track.value != cohort.track or receipt.track != cohort.track or versions != cohort.model_versions or receipt.model_versions != cohort.model_versions:
            reasons.add("MIXED_TRACK_MODEL_SCOPE")
        if (receipt.policy_id, receipt.policy_version) != (cohort.policy_id, cohort.policy_version) or not receipt.adapter_version:
            reasons.add("MISSING_PROVENANCE")
        if row.close_time != receipt.close_time or row.symbol != receipt.symbol:
            reasons.add("EVIDENCE_FINGERPRINT_CONFLICT")
        if identity in excluded_ids or row.close_time <= policy.activation_watermark:
            reasons.add("PRE_ACTIVATION_EXCLUDED_EVIDENCE")
        if row.close_time > cohort.cutoff or receipt.first_observed_at > cohort.cutoff:
            reasons.add("POST_CUTOFF_EVIDENCE")
        if any(value is None or not isinstance(value, (float, int)) or isinstance(value, bool) or not math.isfinite(value)
               for value in (row.net_pnl, row.r_multiple, row.dollar_risk)) or (row.dollar_risk is not None and row.dollar_risk <= 0):
            reasons.add("INVALID_OR_UNAVAILABLE_REQUIRED_LABELS")
        if any(value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value))
               for value in (row.gross_pnl, row.total_fees, row.estimated_slippage, row.mfe, row.mae,
                             row.entry_fee, row.exit_fees, row.duration_seconds)):
            reasons.add("INVALID_NONFINITE_METRICS")
        january_start = datetime(2024, 1, 1, tzinfo=cohort.cutoff.tzinfo)
        january_end = datetime(2024, 2, 1, tzinfo=cohort.cutoff.tzinfo)
        if identity in register.outcome_ids or row.decision_time < january_end and row.close_time >= january_start or any(
            row.decision_time <= end and row.close_time >= start for _, start, end in register.windows
        ):
            reasons.add("FORBIDDEN_EVIDENCE_WINDOW")
        rows.append(row)
        selected_receipts.append(receipt)
    base = outcome_readiness(policy, tuple(selected_receipts), cutoff=cohort.cutoff,
                             track=cohort.track, model_versions=cohort.model_versions)
    reasons.update(base.reasons)
    try:
        totals = [math.fsum(getattr(row, field) for row in rows if getattr(row, field) is not None)
                  for field in ("net_pnl", "r_multiple", "gross_pnl", "total_fees", "estimated_slippage",
                                "entry_fee", "exit_fees", "duration_seconds", "mfe", "mae")]
        totals.extend((math.fsum(row.net_pnl for row in rows if row.net_pnl > 0),
                       math.fsum(row.net_pnl for row in rows if row.net_pnl < 0)))
        if any(not math.isfinite(value) for value in totals):
            reasons.add("INVALID_NONFINITE_METRICS")
    except (OverflowError, ValueError, TypeError):
        reasons.add("INVALID_NONFINITE_METRICS")
    bucket_ready = False
    if bucket is not None:
        field, label = bucket
        if field not in {"symbol", "direction", "regime_at_entry"} or not label or label.upper() in {"UNKNOWN", "UNAVAILABLE"}:
            reasons.add("UNAVAILABLE_BUCKET_EVIDENCE")
        else:
            count = sum(getattr(row, field) == label for row in rows)
            bucket_ready = count >= policy.bucket_floor
            if not bucket_ready:
                reasons.add("INSUFFICIENT_BUCKET_COUNT")
    return OutcomeReadiness("NOT_READY" if reasons else "READY", tuple(sorted(reasons)), len(rows), bucket_ready)


def outcome_readiness(policy: OutcomeEligibilityPolicy | None,
                      receipts: tuple[OutcomeReceipt, ...] | None, *, cutoff: datetime,
                      track: str, model_versions: tuple[str, str, str],
                      bucket_count: int | None = None) -> OutcomeReadiness:
    """Evaluate one homogeneous cohort. Missing evidence always fails closed."""
    cutoff = utc(cutoff)
    if policy is None or receipts is None:
        return OutcomeReadiness("NOT_READY", ("MISSING_READINESS_EVIDENCE",), 0, False)
    rows = [row for row in receipts if row.track == track and row.model_versions == model_versions
            and row.policy_id == policy.policy_id and row.policy_version == policy.version
            and policy.activation_watermark < row.close_time <= row.first_observed_at <= cutoff]
    reasons = []
    if len({(row.source_id, row.source_outcome_id) for row in rows}) != len(rows):
        reasons.append("DUPLICATE_READINESS_EVIDENCE")
    if len({row.source_id for row in rows}) > 1:
        reasons.append("MIXED_SOURCE_SCOPE")
    if len(rows) < policy.research_floor:
        reasons.append("INSUFFICIENT_COMPLETE_OUTCOMES")
    span = max(row.close_time for row in rows) - min(row.close_time for row in rows) if rows else timedelta(0)
    if span < timedelta(days=policy.research_days):
        reasons.append("INSUFFICIENT_OBSERVED_DAYS")
    bucket_ready = type(bucket_count) is int and policy.bucket_floor <= bucket_count <= len(rows)
    if bucket_count is not None and not bucket_ready:
        reasons.append("INSUFFICIENT_OR_INVALID_BUCKET_EVIDENCE")
    return OutcomeReadiness("NOT_READY" if reasons else "READY", tuple(reasons), len(rows), bucket_ready)
