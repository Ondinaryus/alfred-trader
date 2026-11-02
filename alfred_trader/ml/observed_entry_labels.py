"""Pure observed-live label contracts. No collection, features, datasets or fitting."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import math

from alfred_trader.evolution.authorization_contracts import fingerprint, require
from alfred_trader.evolution.outcome_contracts import utc


LABEL_VERSION = "entry-triple-barrier-observed-v2"
V1_TIMING_STATUS = "VALID_ONLY_FOR_NOMINAL_CLOSE_SIMULATION"
TP_FRACTION = Decimal("0.015")
SL_FRACTION = Decimal("0.010")
HORIZON = timedelta(minutes=180)


def _plain(value: object) -> object:
    if isinstance(value, datetime):
        return utc(value).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key:_plain(item) for key,item in value.items()}
    if isinstance(value, (tuple,list)):
        return [_plain(item) for item in value]
    return value


def _digest(value: object) -> str:
    return fingerprint(_plain(asdict(value)))


def _price(value: Decimal) -> Decimal:
    result=Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError("Finite positive price required.")
    return result


class OutcomeReason(str, Enum):
    TP="TP"
    SL="SL"
    TIMEOUT="TIMEOUT"
    UNAVAILABLE="UNAVAILABLE"


class PathKind(str, Enum):
    TRADE="TRADE"
    QUOTE="QUOTE"
    IMMUTABLE_INTERVAL="IMMUTABLE_INTERVAL"
    EXCHANGE_CANDLE="EXCHANGE_CANDLE"


@dataclass(frozen=True)
class DecisionClock:
    health: str
    uncertainty_seconds: float | None
    evidence_fingerprint: str

    def __post_init__(self) -> None:
        require(self.evidence_fingerprint)
        if self.health not in {"HEALTHY","UNKNOWN","UNHEALTHY"}:
            raise ValueError("Explicit clock health required.")
        if self.uncertainty_seconds is not None and (isinstance(self.uncertainty_seconds,bool)
            or not math.isfinite(self.uncertainty_seconds) or self.uncertainty_seconds < 0):
            raise ValueError("Nonnegative finite clock uncertainty required.")


@dataclass(frozen=True)
class ObservedAnchor:
    evidence_id: str
    source: str
    symbol: str
    event_at: datetime
    received_at: datetime
    durable_at: datetime
    available_at: datetime
    anchor_time: datetime
    price: Decimal
    raw_artifact_fingerprint: str
    clock: DecisionClock
    provenance: str = "OBSERVED_LIVE"
    price_semantics: str = "OBSERVED_REFERENCE_NOT_GUARANTEED_FILL"

    def __post_init__(self) -> None:
        require(self.evidence_id,self.source,self.symbol,self.raw_artifact_fingerprint)
        for name in ("event_at","received_at","durable_at","available_at","anchor_time"):
            object.__setattr__(self,name,utc(getattr(self,name)))
        object.__setattr__(self,"price",_price(self.price))

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class ObservedEntryRequest:
    decision_time: datetime
    decision_clock: DecisionClock
    direction: str
    source: str
    symbol: str
    anchor: ObservedAnchor | None
    expected_anchor_fingerprint: str
    split_cutoff: datetime
    version: str = LABEL_VERSION

    def __post_init__(self) -> None:
        for name in ("decision_time","split_cutoff"):
            object.__setattr__(self,name,utc(getattr(self,name)))
        require(self.source,self.symbol,self.expected_anchor_fingerprint)
        if self.direction not in {"LONG","SHORT"} or self.version != LABEL_VERSION:
            raise ValueError("Distinct observed-v2 version and LONG/SHORT required.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class PathEvidence:
    evidence_id: str
    source: str
    symbol: str
    start: datetime
    end: datetime
    low: Decimal
    high: Decimal
    received_at: datetime
    durable_at: datetime
    available_at: datetime
    raw_artifact_fingerprint: str
    kind: PathKind
    clock: DecisionClock
    order_index: int | None = None
    order_proof_fingerprint: str | None = None
    provenance: str = "OBSERVED_LIVE"
    data_use: str = "LABEL_ONLY"

    def __post_init__(self) -> None:
        require(self.evidence_id,self.source,self.symbol,self.raw_artifact_fingerprint)
        for name in ("start","end","received_at","durable_at","available_at"):
            object.__setattr__(self,name,utc(getattr(self,name)))
        for name in ("low","high"):
            object.__setattr__(self,name,_price(getattr(self,name)))
        object.__setattr__(self,"kind",PathKind(self.kind))
        if self.start > self.end or self.low > self.high:
            raise ValueError("Ordered interval and price range required.")
        if self.kind in {PathKind.TRADE,PathKind.QUOTE} and (self.start != self.end or self.low != self.high):
            raise ValueError("Point evidence requires one event time/price.")
        if (self.order_index is None) != (self.order_proof_fingerprint is None):
            raise ValueError("Sequence index must have explicit ordering proof.")
        if self.order_index is not None:
            require(self.order_proof_fingerprint)
            if type(self.order_index) is not int or self.order_index < 0 or self.start != self.end:
                raise ValueError("Ordering indices apply only to point evidence.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class PathCoverage:
    source: str
    symbol: str
    start: datetime
    end: datetime
    evidence_fingerprints: tuple[str, ...]
    available_at: datetime
    immutable_manifest_fingerprint: str
    coverage_rule_version: str
    complete: bool
    gaps: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    provenance: str = "OBSERVED_LIVE"
    data_use: str = "LABEL_ONLY"

    def __post_init__(self) -> None:
        require(self.source,self.symbol,self.immutable_manifest_fingerprint,self.coverage_rule_version)
        for name in ("start","end","available_at"):
            object.__setattr__(self,name,utc(getattr(self,name)))
        for name in ("evidence_fingerprints","gaps","conflicts"):
            object.__setattr__(self,name,tuple(getattr(self,name)))
        if self.start >= self.end or type(self.complete) is not bool:
            raise ValueError("Explicit coverage interval and completeness required.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


@dataclass(frozen=True)
class ObservedEntryLabel:
    request: ObservedEntryRequest
    outcome_reason: OutcomeReason
    binary_target: int | None
    label_end: datetime | None
    label_available_at: datetime | None
    coverage_fingerprint: str | None
    path_fingerprints: tuple[str, ...]
    rejection_reasons: tuple[str, ...]
    tp_fraction: Decimal = TP_FRACTION
    sl_fraction: Decimal = SL_FRACTION
    horizon_minutes: int = 180
    version: str = LABEL_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self,"outcome_reason",OutcomeReason(self.outcome_reason))
        object.__setattr__(self,"path_fingerprints",tuple(self.path_fingerprints))
        object.__setattr__(self,"rejection_reasons",tuple(sorted(set(self.rejection_reasons))))
        if (self.version != LABEL_VERSION or self.tp_fraction != TP_FRACTION or self.sl_fraction != SL_FRACTION
            or self.horizon_minutes != 180):
            raise ValueError("Frozen v2 barrier/horizon semantics required.")
        expected={OutcomeReason.TP:1,OutcomeReason.SL:0,OutcomeReason.TIMEOUT:0,OutcomeReason.UNAVAILABLE:None}
        if self.binary_target != expected[self.outcome_reason]:
            raise ValueError("Reason/target conflict.")
        if self.outcome_reason is not OutcomeReason.UNAVAILABLE and (self.label_end is None or self.label_available_at is None
            or self.rejection_reasons or self.coverage_fingerprint is None):
            raise ValueError("Successful label requires full coverage/availability binding.")

    @property
    def fingerprint(self) -> str:
        return _digest(self)


def evaluate_observed_entry(request: ObservedEntryRequest, path: tuple[PathEvidence, ...],
                            coverage: PathCoverage | None) -> ObservedEntryLabel:
    """Evaluate (A, A+180m]. Coverage/availability is mandatory even after an early hit."""
    path=tuple(path)
    anchor=request.anchor
    end=anchor.anchor_time+HORIZON if anchor is not None else None
    reasons=set()
    if anchor is None:
        reasons.add("ANCHOR_UNAVAILABLE")
    else:
        if (anchor.fingerprint != request.expected_anchor_fingerprint or anchor.source != request.source
            or anchor.symbol != request.symbol or anchor.provenance != "OBSERVED_LIVE"
            or anchor.price_semantics != "OBSERVED_REFERENCE_NOT_GUARANTEED_FILL"):
            reasons.add("ANCHOR_PROVENANCE_MISMATCH")
        if any(clock.health != "HEALTHY" or clock.uncertainty_seconds is None
               for clock in (request.decision_clock,anchor.clock)):
            reasons.add("CLOCK_PROOF_UNAVAILABLE")
        else:
            decision_upper=request.decision_time+timedelta(seconds=request.decision_clock.uncertainty_seconds)
            receipt_upper=anchor.received_at+timedelta(seconds=anchor.clock.uncertainty_seconds)
            if (anchor.anchor_time < decision_upper
                or anchor.event_at-timedelta(seconds=anchor.clock.uncertainty_seconds) < decision_upper
                or anchor.event_at > receipt_upper or anchor.available_at < receipt_upper):
                reasons.add("ANCHOR_TIMING_CONFLICT")
        if (anchor.anchor_time != anchor.available_at or anchor.durable_at < anchor.received_at
            or anchor.available_at < anchor.durable_at):
            reasons.add("ANCHOR_TIMING_CONFLICT")
    if coverage is None:
        reasons.add("PATH_COVERAGE_UNAVAILABLE")
    elif anchor is not None:
        if (coverage.source != request.source or coverage.symbol != request.symbol
            or coverage.start != anchor.anchor_time or coverage.end != end or not coverage.complete
            or coverage.gaps or coverage.conflicts or coverage.available_at < end
            or coverage.provenance != "OBSERVED_LIVE" or coverage.data_use != "LABEL_ONLY"):
            reasons.add("PATH_COVERAGE_GAP_CONFLICT_OR_SCOPE")
    # Pre-A points and post-horizon points cannot affect targets. Intervals crossing
    # either boundary cannot be sliced from extrema, and therefore fail closed.
    selected=[]
    if anchor is not None:
        for item in path:
            if item.end <= anchor.anchor_time or item.start > end:
                continue
            if (item.start < anchor.anchor_time and item.end > anchor.anchor_time
                or item.end > end or item.kind is PathKind.EXCHANGE_CANDLE and item.start <= anchor.anchor_time):
                reasons.add("UNSLICEABLE_BOUNDARY_INTERVAL")
                continue
            if item.start == anchor.anchor_time and item.start != item.end:
                reasons.add("UNSLICEABLE_BOUNDARY_INTERVAL")
                continue
            selected.append(item)
    ordered=tuple(sorted(selected,key=lambda item:(item.start,item.end,item.evidence_id)))
    if len({item.evidence_id for item in path}) != len(path):
        reasons.add("DUPLICATE_PATH_IDENTITY")
    for item in ordered:
        if (item.source != request.source or item.symbol != request.symbol or item.provenance != "OBSERVED_LIVE"
            or item.data_use != "LABEL_ONLY" or item.received_at < item.end or item.durable_at < item.received_at
            or item.available_at < item.durable_at):
            reasons.add("PATH_PROVENANCE_OR_AVAILABILITY_CONFLICT")
        if item.clock.health != "HEALTHY" or item.clock.uncertainty_seconds is None:
            reasons.add("PATH_CLOCK_PROOF_UNAVAILABLE")
        else:
            margin=timedelta(seconds=item.clock.uncertainty_seconds)
            if (item.start-margin <= anchor.anchor_time or item.end+margin > end
                or item.available_at < item.received_at+margin):
                reasons.add("PATH_CLOCK_BOUNDARY_CONFLICT")
    hashes=tuple(item.fingerprint for item in ordered)
    if coverage is not None and coverage.evidence_fingerprints != hashes:
        reasons.add("EXACT_PATH_MEMBERSHIP_CONFLICT")
    if coverage is not None and any(coverage.available_at < item.available_at for item in ordered):
        reasons.add("COVERAGE_AVAILABILITY_CONFLICT")
    if not ordered:
        reasons.add("PATH_UNAVAILABLE")
    available=max((item.available_at for item in ordered),default=None)
    if coverage is not None:
        available=max(available,coverage.available_at) if available is not None else coverage.available_at
    if end is not None and (end > request.split_cutoff or available is not None and available > request.split_cutoff):
        reasons.add("SPLIT_CUTOFF_FAILURE")
    if reasons:
        return ObservedEntryLabel(request,OutcomeReason.UNAVAILABLE,None,end,None,
            coverage.fingerprint if coverage else None,hashes,tuple(reasons))
    # Exact rational arithmetic cannot inherit the caller's Decimal precision.
    target=Fraction(anchor.price)*(1+Fraction(TP_FRACTION) if request.direction == "LONG" else 1-Fraction(TP_FRACTION))
    stop=Fraction(anchor.price)*(1-Fraction(SL_FRACTION) if request.direction == "LONG" else 1+Fraction(SL_FRACTION))
    # Overlapping ranges / equal-time points have no invented order. Connected
    # groups are conservatively evaluated together unless a shared point-order
    # proof establishes the exact sequence for every member.
    groups=[]
    for item in ordered:
        if groups and item.start-timedelta(seconds=item.clock.uncertainty_seconds) <= max(
            value.end+timedelta(seconds=value.clock.uncertainty_seconds) for value in groups[-1]):
            groups[-1].append(item)
        else:
            groups.append([item])
    outcome=OutcomeReason.TIMEOUT
    for group in groups:
        known=(all(item.start == item.end and item.order_index is not None for item in group)
               and len({item.order_proof_fingerprint for item in group}) == 1
               and len({item.order_index for item in group}) == len(group))
        batches=[[item] for item in sorted(group,key=lambda item:item.order_index)] if known else [group]
        for batch in batches:
            low=min(item.low for item in batch);high=max(item.high for item in batch)
            stop_hit=low <= stop if request.direction == "LONG" else high >= stop
            target_hit=high >= target if request.direction == "LONG" else low <= target
            if stop_hit or target_hit:
                outcome=OutcomeReason.SL if stop_hit else OutcomeReason.TP
                break
        if outcome is not OutcomeReason.TIMEOUT:
            break
    return ObservedEntryLabel(request,outcome,1 if outcome is OutcomeReason.TP else 0,end,available,
                              coverage.fingerprint,hashes,())
