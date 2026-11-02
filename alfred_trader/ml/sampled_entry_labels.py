"""Frozen v3 local-observation target. Pure supplied-proof evaluation, no I/O."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any

from alfred_trader.evolution.authorization_contracts import fingerprint
from alfred_trader.evolution.outcome_contracts import utc
from .observed_entry_labels import OutcomeReason


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return utc(value).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    return value


def _digest(value: Any) -> str:
    return fingerprint(_plain(asdict(value)))


@dataclass(frozen=True)
class SampledEntryPolicy:
    label_version: str = "entry-triple-barrier-locally-sampled-v3"
    policy_id: str = "entry-v3-pilot-policy-v1"
    provider_semantics: str = "binance-spot-bookticker-local-observation-semantics-v1"
    documentation_commit: str = "263ac1aa96556af0b4da824c82a1d8cd9a0edda9"
    provider: str = "BINANCE"
    market_type: str = "SPOT"
    symbol: str = "BTCUSDT"
    stream: str = "btcusdt@bookTicker"
    price_basis: str = "OBSERVED_MIDPOINT_NOT_FILL"
    cadence_seconds: int = 30
    tolerance_seconds: int = 5
    anchor_wait_seconds: int = 30
    maximum_receipt_age_seconds: int = 1
    maximum_uncertainty_microseconds: int = 50_000
    source_age_policy: str = "NOT_MEASURABLE_NOT_ASSERTED"
    horizon_minutes: int = 180
    slots: int = 360
    tp_fraction: Decimal = Decimal("0.015")
    sl_fraction: Decimal = Decimal("0.010")
    selection_rule: str = "FIRST_NEW_ELIGIBLE_SERIALIZED_OBSERVATION"
    window_rule: str = "FULL_RECEIPT_AND_AVAILABILITY_BOUNDS_IN_OPEN_CLOSED_WINDOW"
    clock_policy: str = "HEALTHY_BOUNDED_MONOTONIC_UTC"
    failure_policy: str = "NO_MISSES_NO_CARRY_FORWARD_FAIL_CLOSED"
    data_use: str = "LABEL_ONLY"

    @property
    def fingerprint(self) -> str:
        return _digest(self)


PILOT_POLICY = SampledEntryPolicy()


@dataclass(frozen=True)
class SampledQuoteObservation:
    observation_id: str
    local_sequence: int
    session_id: str
    update_id: int
    bid: Decimal
    ask: Decimal
    bid_quantity: Decimal
    ask_quantity: Decimal
    received_at: datetime
    raw_durable_at: datetime
    parsed_at: datetime
    durable_at: datetime
    available_at: datetime
    clock_health: str
    uncertainty_microseconds: int | None
    raw_payload_fingerprint: str
    raw_capture_proof: str
    durability_proof: str
    clock_proof: str
    provider: str = "BINANCE"
    market_type: str = "SPOT"
    symbol: str = "BTCUSDT"
    stream: str = "btcusdt@bookTicker"
    provider_semantics: str = PILOT_POLICY.provider_semantics
    documentation_commit: str = PILOT_POLICY.documentation_commit
    provenance: str = "OBSERVED_LIVE"
    data_use: str = "LABEL_ONLY"
    version: str = "entry-v3-quote-observation-v1"

    def __post_init__(self) -> None:
        for name in ("received_at", "raw_durable_at", "parsed_at", "durable_at", "available_at"):
            object.__setattr__(self, name, utc(getattr(self, name)))
        for name in ("bid", "ask", "bid_quantity", "ask_quantity"):
            object.__setattr__(self, name, Decimal(str(getattr(self, name))))
        if type(self.local_sequence) is not int or self.local_sequence < 0:
            raise ValueError("Explicit serialized local sequence required.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)

    @property
    def identity(self) -> tuple[str, str, str, int]:
        return self.provider, self.market_type, self.symbol, self.update_id

    @property
    def content_fingerprint(self) -> str:
        # Delivery clocks/envelope bytes are not the provider quote content.
        return fingerprint(_plain([self.identity, self.bid, self.ask, self.bid_quantity, self.ask_quantity]))

    @property
    def midpoint(self) -> Decimal:
        # Enough precision for exact finite-decimal addition and division by two.
        values = (self.bid, self.ask)
        precision = max(v.adjusted() for v in values) - min(v.as_tuple().exponent for v in values) + 4
        with localcontext() as context:
            context.prec = max(28, precision)
            return (self.bid + self.ask) / Decimal(2)


@dataclass(frozen=True)
class SampledLifecycleIssue:
    start: datetime
    end: datetime
    reason: str
    evidence_fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", utc(self.start))
        object.__setattr__(self, "end", utc(self.end))
        if self.start > self.end or not self.reason or not self.evidence_fingerprint:
            raise ValueError("Bounded explicit lifecycle issue required.")


@dataclass(frozen=True)
class SampledLifecycleProof:
    start: datetime
    end: datetime
    available_at: datetime
    observation_fingerprints: tuple[str, ...]
    ordering_proof: str
    schedule_proof: str
    durability_proof: str
    clock_proof: str
    exposure_proof: str
    complete: bool
    exposure_cleared: bool
    clock_health: str
    uncertainty_microseconds: int | None
    issues: tuple[SampledLifecycleIssue, ...] = ()
    forbidden_intervals: tuple[SampledLifecycleIssue, ...] = ()
    provider_semantics: str = PILOT_POLICY.provider_semantics
    documentation_commit: str = PILOT_POLICY.documentation_commit
    data_use: str = "LABEL_ONLY"
    version: str = "entry-v3-lifecycle-proof-v1"

    def __post_init__(self) -> None:
        for name in ("start", "end", "available_at"):
            object.__setattr__(self, name, utc(getattr(self, name)))
        for name in ("observation_fingerprints", "issues", "forbidden_intervals"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if self.start > self.end or type(self.complete) is not bool or type(self.exposure_cleared) is not bool:
            raise ValueError("Explicit bounded lifecycle proof required.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class SampledEntryRequest:
    decision_id: str
    decision_upper_bound: datetime
    direction: str
    feature_manifest_fingerprint: str
    split_cutoff: datetime
    policy: SampledEntryPolicy = PILOT_POLICY

    def __post_init__(self) -> None:
        object.__setattr__(self, "decision_upper_bound", utc(self.decision_upper_bound))
        object.__setattr__(self, "split_cutoff", utc(self.split_cutoff))
        if not self.decision_id or not self.feature_manifest_fingerprint or self.direction not in {"LONG", "SHORT"}:
            raise ValueError("Decision/feature lineage and LONG/SHORT required.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class SampledEntryLabel:
    request: SampledEntryRequest
    outcome_reason: OutcomeReason
    binary_target: int | None
    anchor: SampledQuoteObservation | None
    anchor_time: datetime | None
    anchor_price: Decimal | None
    selected_observations: tuple[SampledQuoteObservation, ...]
    label_end: datetime | None
    label_available_at: datetime | None
    lifecycle_fingerprint: str | None
    rejection_reasons: tuple[str, ...]
    version: str = PILOT_POLICY.label_version

    def __post_init__(self) -> None:
        object.__setattr__(self, "selected_observations", tuple(self.selected_observations))
        object.__setattr__(self, "rejection_reasons", tuple(self.rejection_reasons))
        expected = {OutcomeReason.TP: 1, OutcomeReason.SL: 0, OutcomeReason.TIMEOUT: 0, OutcomeReason.UNAVAILABLE: None}
        if self.version != PILOT_POLICY.label_version or self.binary_target != expected[self.outcome_reason]:
            raise ValueError("V3 reason/target/version mismatch.")
        if self.outcome_reason is not OutcomeReason.UNAVAILABLE and (len(self.selected_observations) != 360
            or self.anchor is None or self.label_available_at is None or self.rejection_reasons):
            raise ValueError("Usable v3 labels require the complete schedule.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


def _clock_ok(health: str, uncertainty: int | None) -> bool:
    return health == "HEALTHY" and type(uncertainty) is int and 0 <= uncertainty <= 50_000


def _quote_reasons(q: SampledQuoteObservation) -> set[str]:
    reasons = set()
    if (q.provider, q.market_type, q.symbol, q.stream) != ("BINANCE", "SPOT", "BTCUSDT", "btcusdt@bookTicker"):
        reasons.add("UNSUPPORTED_SOURCE_SYMBOL")
    if (q.provider_semantics != PILOT_POLICY.provider_semantics or q.documentation_commit != PILOT_POLICY.documentation_commit
        or q.version != "entry-v3-quote-observation-v1"):
        reasons.add("PROVIDER_SEMANTICS_MISMATCH")
    if not all((q.observation_id, q.session_id, q.raw_payload_fingerprint, q.raw_capture_proof, q.durability_proof, q.clock_proof)):
        reasons.add("OBSERVATION_PROOF_MISSING")
    if q.provenance != "OBSERVED_LIVE" or q.data_use != "LABEL_ONLY":
        reasons.add("OBSERVATION_PROVENANCE_MISMATCH")
    values = (q.bid, q.ask, q.bid_quantity, q.ask_quantity)
    if any(not v.is_finite() or v <= 0 for v in values) or q.bid > q.ask:
        reasons.add("INVALID_CROSSED_QUOTE")
    if type(q.update_id) is not int or q.update_id < 0:
        reasons.add("INVALID_PROVIDER_IDENTITY")
    if not _clock_ok(q.clock_health, q.uncertainty_microseconds):
        reasons.add("CLOCK_UNHEALTHY_OR_UNBOUNDED")
    else:
        margin = timedelta(microseconds=q.uncertainty_microseconds)
        if q.available_at + margin - (q.received_at - margin) > timedelta(seconds=1):
            reasons.add("STALE_LOCAL_OBSERVATION")
    if not (q.received_at <= q.raw_durable_at <= q.parsed_at <= q.durable_at <= q.available_at):
        reasons.add("RAW_PARSE_DURABILITY_ORDER_FAILURE")
    return reasons


def evaluate_sampled_entry(request: SampledEntryRequest, observations: tuple[SampledQuoteObservation, ...],
                           lifecycle: SampledLifecycleProof | None) -> SampledEntryLabel:
    """Only selected local midpoint samples affect the target; every slot is required."""
    ordered = tuple(sorted(observations, key=lambda q: q.local_sequence))
    reasons: set[str] = set()
    anchor = None
    selected: list[SampledQuoteObservation] = []
    end = None
    available = None
    d = request.decision_upper_bound
    if request.policy.fingerprint != PILOT_POLICY.fingerprint:
        reasons.add("FROZEN_POLICY_MISMATCH")
    if len({q.local_sequence for q in ordered}) != len(ordered) or len({q.observation_id for q in ordered}) != len(ordered):
        reasons.add("UNRESOLVED_OBSERVATION_ORDER")
    if any(b.received_at < a.received_at or b.available_at < a.available_at for a, b in zip(ordered, ordered[1:])):
        reasons.add("UNRESOLVED_OBSERVATION_ORDER")
    new = []
    seen = {}
    conflicts = []
    for q in ordered:
        previous = seen.get(q.identity)
        if previous is not None:
            if previous.content_fingerprint != q.content_fingerprint:
                conflicts.append(q)
            continue  # Never refresh the first receipt, even if it was ineligible.
        seen[q.identity] = q
        new.append(q)
    for q in new:
        if not _clock_ok(q.clock_health, q.uncertainty_microseconds):
            continue
        margin = timedelta(microseconds=q.uncertainty_microseconds)
        upper = q.available_at + margin
        if q.received_at - margin > d and upper <= d + timedelta(seconds=30) and not _quote_reasons(q):
            anchor = q
            a = upper
            end = a + timedelta(minutes=180)
            break
    if anchor is None:
        reasons.add("ANCHOR_TIMEOUT_OR_UNAVAILABLE")
    else:
        for j in range(1, 361):
            slot = a + timedelta(seconds=j * 30)
            left = slot - timedelta(seconds=5)
            chosen = None
            for q in new:
                if q.local_sequence <= anchor.local_sequence or not _clock_ok(q.clock_health, q.uncertainty_microseconds):
                    continue
                margin = timedelta(microseconds=q.uncertainty_microseconds)
                if (q.received_at - margin > left and q.received_at + margin <= slot
                    and q.available_at - margin > left and q.available_at + margin <= slot and not _quote_reasons(q)):
                    chosen = q
                    break
            if chosen is None:
                reasons.add("MISSING_OR_INELIGIBLE_SLOT")
            else:
                selected.append(chosen)
    # Lifecycle failures cannot be hidden by selecting a later healthy quote.
    lifecycle_end = end if end is not None else d + timedelta(seconds=30)
    for q in ordered:
        if d <= q.received_at <= lifecycle_end:
            reasons.update(_quote_reasons(q))
    if any(d <= q.received_at <= lifecycle_end for q in conflicts):
        reasons.add("CONFLICTING_PROVIDER_IDENTITY")
    if lifecycle is None:
        reasons.add("LIFECYCLE_PROOF_MISSING")
    else:
        if (not lifecycle.complete or not all((lifecycle.ordering_proof, lifecycle.schedule_proof,
            lifecycle.durability_proof, lifecycle.clock_proof, lifecycle.exposure_proof))
            or lifecycle.observation_fingerprints != tuple(q.fingerprint for q in ordered)
            or lifecycle.start > d or lifecycle.end < lifecycle_end or lifecycle.available_at < lifecycle.end
            or any(lifecycle.available_at < q.available_at + timedelta(microseconds=q.uncertainty_microseconds)
                   for q in ordered if _clock_ok(q.clock_health, q.uncertainty_microseconds))
            or lifecycle.version != "entry-v3-lifecycle-proof-v1" or lifecycle.data_use != "LABEL_ONLY"):
            reasons.add("LIFECYCLE_SCHEDULE_DURABILITY_PROOF_FAILURE")
        if not _clock_ok(lifecycle.clock_health, lifecycle.uncertainty_microseconds):
            reasons.add("CLOCK_UNHEALTHY_OR_UNBOUNDED")
        if (lifecycle.provider_semantics != PILOT_POLICY.provider_semantics
            or lifecycle.documentation_commit != PILOT_POLICY.documentation_commit):
            reasons.add("PROVIDER_SEMANTICS_MISMATCH")
        if any(issue.start <= lifecycle_end and issue.end >= d for issue in lifecycle.issues):
            reasons.add("LIFECYCLE_OUTAGE_GAP_OR_FAILURE")
        if not lifecycle.exposure_cleared or lifecycle.forbidden_intervals:
            # Clearance covers all feature dependencies too, not just D..H.
            reasons.add("FORBIDDEN_OR_UNCLEARED_EXPOSURE")
        available = lifecycle.available_at
    if end is not None and (end > request.split_cutoff or available is not None and available > request.split_cutoff):
        reasons.add("SPLIT_CUTOFF_FAILURE")
    if reasons:
        return SampledEntryLabel(request, OutcomeReason.UNAVAILABLE, None, anchor,
            a if anchor else None, anchor.midpoint if anchor else None, tuple(selected), end, None,
            lifecycle.fingerprint if lifecycle else None, tuple(sorted(reasons)))
    price = Fraction(anchor.midpoint)
    target = price * (Fraction(1015, 1000) if request.direction == "LONG" else Fraction(985, 1000))
    stop = price * (Fraction(99, 100) if request.direction == "LONG" else Fraction(101, 100))
    outcome = OutcomeReason.TIMEOUT
    for q in selected:
        value = Fraction(q.midpoint)
        stop_hit = value <= stop if request.direction == "LONG" else value >= stop
        tp_hit = value >= target if request.direction == "LONG" else value <= target
        if stop_hit or tp_hit:
            outcome = OutcomeReason.SL if stop_hit else OutcomeReason.TP
            break
    return SampledEntryLabel(request, outcome, int(outcome is OutcomeReason.TP), anchor, a,
                            anchor.midpoint, tuple(selected), end, available, lifecycle.fingerprint, ())
