"""Frozen operational-reliability gates for the derivatives archive.

Phase 4C data readiness answers whether enough point-in-time market evidence
exists.  This module answers a separate question: was the *collection
process* reliable enough to trust that evidence?  It is deliberately pure and
contains no collector, training, promotion, or trading side effects.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Mapping, Sequence

from .readiness import (
    DERIVATIVES_READINESS_POLICY_VERSION,
    DerivativesDataReadinessReport,
)


COLLECTOR_RELIABILITY_POLICY_VERSION = "collector-reliability-v1"
DECIMAL_GB = 1_000_000_000.0
DEFAULT_ARCHIVE_ID = "alfred-derivatives-public-v1"


def _required(value: str, name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _percentage(value: float, name: str) -> float:
    normalized = float(value)
    if not math.isfinite(normalized) or not 0.0 <= normalized <= 100.0:
        raise ValueError(f"{name} must be finite and within [0, 100].")
    return normalized


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {
            str(key.value if isinstance(key, Enum) else key): _canonical(item)
            for key, item in sorted(
                value.items(),
                key=lambda pair: str(
                    pair[0].value if isinstance(pair[0], Enum) else pair[0]
                ),
            )
        }
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Reliability evidence cannot contain NaN/Infinity.")
        return value
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise TypeError(f"Unsupported reliability evidence: {type(value).__name__}.")


def _fingerprint(value: object) -> str:
    payload = asdict(value) if hasattr(value, "__dataclass_fields__") else value
    encoded = json.dumps(
        _canonical(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _status_text(value: object) -> str:
    raw = getattr(value, "value", value)
    return str(raw).strip().upper()


def _sha256(value: str, name: str) -> str:
    normalized = _required(value, name).lower()
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise ValueError(f"{name} must be a SHA-256 digest.")
    return normalized


class CollectorReliabilityStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


@dataclass(frozen=True)
class ArchiveSizeSample:
    """One persisted archive-size observation used only for capacity planning."""

    timestamp: datetime
    archive_bytes: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _utc(self.timestamp, "timestamp"))
        if self.archive_bytes < 0:
            raise ValueError("archive_bytes cannot be negative.")


@dataclass(frozen=True)
class ArchiveGrowthProjection:
    """Linear storage projection from observed, chronological archive growth.

    Decimal GB is used because disk-capacity alerts and hosting plans normally
    quote 1 GB as 1,000,000,000 bytes.  A projection is unavailable until at
    least two distinct samples span positive elapsed time.
    """

    sample_count: int
    observed_start: datetime | None
    observed_end: datetime | None
    elapsed_days: float
    observed_growth_bytes: int
    bytes_per_day: float | None
    projected_gb_30_days: float | None
    projected_gb_90_days: float | None

    def __post_init__(self) -> None:
        if self.sample_count < 0 or self.elapsed_days < 0 or self.observed_growth_bytes < 0:
            raise ValueError("Archive growth counters cannot be negative.")
        if (self.observed_start is None) != (self.observed_end is None):
            raise ValueError("Archive growth boundaries must both be present or absent.")
        if self.observed_start is not None:
            object.__setattr__(
                self, "observed_start", _utc(self.observed_start, "observed_start")
            )
            object.__setattr__(
                self, "observed_end", _utc(self.observed_end, "observed_end")
            )
            if self.observed_end < self.observed_start:  # type: ignore[operator]
                raise ValueError("Archive growth end cannot precede start.")
        values = (
            self.bytes_per_day,
            self.projected_gb_30_days,
            self.projected_gb_90_days,
        )
        if any(value is not None and (not math.isfinite(value) or value < 0) for value in values):
            raise ValueError("Archive growth projections must be finite and non-negative.")

    @property
    def available(self) -> bool:
        return self.bytes_per_day is not None

    @property
    def gb_30_days(self) -> float | None:
        """Backward-friendly display alias."""

        return self.projected_gb_30_days

    @property
    def gb_90_days(self) -> float | None:
        """Backward-friendly display alias."""

        return self.projected_gb_90_days


def project_archive_growth(
    samples: Sequence[ArchiveSizeSample],
) -> ArchiveGrowthProjection:
    """Return a deterministic linear projection without inventing evidence.

    Duplicate timestamps are accepted only when their byte counts agree.
    Shrinking immutable archive evidence is treated as an integrity condition,
    not silently converted into a convenient zero-growth forecast.
    """

    by_time: dict[datetime, int] = {}
    for sample in samples:
        value = ArchiveSizeSample(sample.timestamp, sample.archive_bytes)
        previous = by_time.get(value.timestamp)
        if previous is not None and previous != value.archive_bytes:
            raise ValueError("Conflicting archive-size samples share a timestamp.")
        by_time[value.timestamp] = value.archive_bytes
    ordered = tuple(sorted(by_time.items()))
    if len(ordered) < 2:
        boundary = None if not ordered else ordered[0][0]
        return ArchiveGrowthProjection(
            sample_count=len(ordered),
            observed_start=boundary,
            observed_end=boundary,
            elapsed_days=0.0,
            observed_growth_bytes=0,
            bytes_per_day=None,
            projected_gb_30_days=None,
            projected_gb_90_days=None,
        )
    start_at, start_bytes = ordered[0]
    end_at, end_bytes = ordered[-1]
    elapsed_days = (end_at - start_at).total_seconds() / 86_400.0
    if elapsed_days <= 0:
        raise ValueError("Archive growth samples must span positive time.")
    growth = end_bytes - start_bytes
    if growth < 0:
        raise ValueError("Archive bytes decreased; investigate before forecasting growth.")
    per_day = growth / elapsed_days
    return ArchiveGrowthProjection(
        sample_count=len(ordered),
        observed_start=start_at,
        observed_end=end_at,
        elapsed_days=elapsed_days,
        observed_growth_bytes=growth,
        bytes_per_day=per_day,
        projected_gb_30_days=per_day * 30.0 / DECIMAL_GB,
        projected_gb_90_days=per_day * 90.0 / DECIMAL_GB,
    )


def project_archive_growth_from_daily_summaries(
    summaries: Sequence[object],
) -> ArchiveGrowthProjection:
    """Build a projection from duck-typed ``DailyOperationsSummary`` rows."""

    samples: list[ArchiveSizeSample] = []
    for summary in summaries:
        day = getattr(summary, "day")
        if isinstance(day, datetime) or not isinstance(day, date):
            raise TypeError("Daily operations summary day must be a date.")
        archive_bytes = int(getattr(summary, "archive_bytes"))
        # A daily summary represents the closed half-open UTC day, so its
        # capacity sample belongs at the next midnight rather than its report
        # creation time.
        timestamp = datetime.combine(
            day + timedelta(days=1), time.min, tzinfo=timezone.utc
        )
        samples.append(ArchiveSizeSample(timestamp, archive_bytes))
    return project_archive_growth(samples)


@dataclass(frozen=True)
class CollectorReliabilityPolicy:
    """Frozen, profitability-independent process-integrity gates."""

    version: str = COLLECTOR_RELIABILITY_POLICY_VERSION
    minimum_service_uptime_pct: float = 99.0
    maximum_critical_unresolved_gaps: int = 0
    maximum_critical_alerts: int = 0
    minimum_healthy_stream_pct: float = 100.0
    require_storage_integrity: bool = True
    require_fingerprint_integrity: bool = True
    acceptable_stream_states: tuple[str, ...] = ("HEALTHY", "SOURCE_LIMITED")

    def __post_init__(self) -> None:
        object.__setattr__(self, "version", _required(self.version, "version"))
        if self.version != COLLECTOR_RELIABILITY_POLICY_VERSION:
            raise ValueError("Changed collector reliability rules require a new policy version.")
        _percentage(self.minimum_service_uptime_pct, "minimum_service_uptime_pct")
        _percentage(self.minimum_healthy_stream_pct, "minimum_healthy_stream_pct")
        if self.maximum_critical_unresolved_gaps < 0 or self.maximum_critical_alerts < 0:
            raise ValueError("Collector reliability limits cannot be negative.")
        acceptable = tuple(sorted({_required(value, "acceptable_stream_state").upper() for value in self.acceptable_stream_states}))
        if not acceptable:
            raise ValueError("At least one acceptable stream state is required.")
        object.__setattr__(self, "acceptable_stream_states", acceptable)

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self)


@dataclass(frozen=True)
class CollectorReliabilitySnapshot:
    archive_id: str
    interval_start: datetime
    interval_end: datetime
    service_uptime_pct: float
    storage_integrity_ok: bool
    fingerprint_integrity_ok: bool
    critical_unresolved_gap_count: int
    critical_alert_count: int
    stream_health: Mapping[str, str]
    expected_stream_count: int
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "archive_id", _required(self.archive_id, "archive_id"))
        object.__setattr__(self, "interval_start", _utc(self.interval_start, "interval_start"))
        object.__setattr__(self, "interval_end", _utc(self.interval_end, "interval_end"))
        if self.interval_end <= self.interval_start:
            raise ValueError("Reliability interval requires start < end.")
        _percentage(self.service_uptime_pct, "service_uptime_pct")
        if self.critical_unresolved_gap_count < 0 or self.critical_alert_count < 0:
            raise ValueError("Reliability event counts cannot be negative.")
        health = {str(key): _status_text(value) for key, value in self.stream_health.items()}
        if self.expected_stream_count < len(health) or self.expected_stream_count < 0:
            raise ValueError("expected_stream_count cannot be below observed stream count.")
        object.__setattr__(self, "stream_health", dict(sorted(health.items())))

    def healthy_stream_pct(self, acceptable: Sequence[str]) -> float:
        if self.expected_stream_count <= 0:
            return 0.0
        allowed = {str(value).upper() for value in acceptable}
        healthy = sum(value in allowed for value in self.stream_health.values())
        return 100.0 * healthy / self.expected_stream_count


@dataclass(frozen=True)
class CollectorReliabilityReport:
    policy_version: str
    policy_fingerprint: str
    evaluated_at: datetime
    archive_id: str
    interval_start: datetime
    interval_end: datetime
    status: CollectorReliabilityStatus
    checks: Mapping[str, bool]
    failed_reasons: tuple[str, ...]
    service_uptime_pct: float
    healthy_stream_pct: float
    critical_unresolved_gap_count: int
    critical_alert_count: int
    stream_health: Mapping[str, str]
    growth_projection: ArchiveGrowthProjection | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "policy_version", _required(self.policy_version, "policy_version"))
        if self.policy_version != COLLECTOR_RELIABILITY_POLICY_VERSION:
            raise ValueError("Reliability report uses an unsupported policy version.")
        object.__setattr__(
            self,
            "policy_fingerprint",
            _sha256(self.policy_fingerprint, "policy_fingerprint"),
        )
        for name in ("evaluated_at", "interval_start", "interval_end"):
            object.__setattr__(self, name, _utc(getattr(self, name), name))
        object.__setattr__(self, "status", CollectorReliabilityStatus(self.status))
        object.__setattr__(self, "archive_id", _required(self.archive_id, "archive_id"))
        if self.interval_end <= self.interval_start:
            raise ValueError("Reliability interval requires start < end.")
        if self.interval_end > self.evaluated_at:
            raise ValueError("Reliability evaluation cannot predate its evidence.")
        _percentage(self.service_uptime_pct, "service_uptime_pct")
        _percentage(self.healthy_stream_pct, "healthy_stream_pct")
        if self.critical_unresolved_gap_count < 0 or self.critical_alert_count < 0:
            raise ValueError("Reliability event counts cannot be negative.")
        object.__setattr__(self, "checks", dict(sorted((str(key), bool(value)) for key, value in self.checks.items())))
        object.__setattr__(self, "stream_health", dict(sorted((str(key), str(value)) for key, value in self.stream_health.items())))
        if (self.status is CollectorReliabilityStatus.PASS) != all(self.checks.values()):
            raise ValueError("Reliability status must agree with every frozen check.")

    @property
    def passed(self) -> bool:
        return self.status is CollectorReliabilityStatus.PASS

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self)

    def canonical_payload(self) -> Mapping[str, object]:
        return _canonical(asdict(self))  # type: ignore[return-value]


def evaluate_collector_reliability(
    snapshot: CollectorReliabilitySnapshot,
    *,
    evaluated_at: datetime,
    policy: CollectorReliabilityPolicy = CollectorReliabilityPolicy(),
    growth_projection: ArchiveGrowthProjection | None = None,
) -> CollectorReliabilityReport:
    """Evaluate the frozen process-integrity gate without profitability data."""

    moment = _utc(evaluated_at, "evaluated_at")
    if snapshot.interval_end > moment:
        raise ValueError("Reliability evaluation cannot predate its evidence.")
    healthy_pct = snapshot.healthy_stream_pct(policy.acceptable_stream_states)
    checks = {
        "minimum_service_uptime": (
            snapshot.service_uptime_pct >= policy.minimum_service_uptime_pct
        ),
        "storage_integrity": (
            snapshot.storage_integrity_ok or not policy.require_storage_integrity
        ),
        "fingerprint_integrity": (
            snapshot.fingerprint_integrity_ok
            or not policy.require_fingerprint_integrity
        ),
        "critical_unresolved_gaps": (
            snapshot.critical_unresolved_gap_count
            <= policy.maximum_critical_unresolved_gaps
        ),
        "critical_alerts": (
            snapshot.critical_alert_count <= policy.maximum_critical_alerts
        ),
        "source_stream_health": (
            snapshot.expected_stream_count > 0
            and healthy_pct >= policy.minimum_healthy_stream_pct
        ),
    }
    explanations = {
        "minimum_service_uptime": (
            f"service uptime {snapshot.service_uptime_pct:.3f}% is below "
            f"{policy.minimum_service_uptime_pct:.3f}%"
        ),
        "storage_integrity": "SQLite/raw-manifest storage integrity did not pass",
        "fingerprint_integrity": "one or more required archive fingerprints lack current PASS evidence",
        "critical_unresolved_gaps": (
            f"critical unresolved gaps {snapshot.critical_unresolved_gap_count} exceed "
            f"{policy.maximum_critical_unresolved_gaps}"
        ),
        "critical_alerts": (
            f"critical alerts {snapshot.critical_alert_count} exceed "
            f"{policy.maximum_critical_alerts}"
        ),
        "source_stream_health": (
            f"healthy source/stream probes {healthy_pct:.3f}% are below "
            f"{policy.minimum_healthy_stream_pct:.3f}%"
        ),
    }
    failed = tuple(explanations[name] for name, passed in checks.items() if not passed)
    return CollectorReliabilityReport(
        policy_version=policy.version,
        policy_fingerprint=policy.fingerprint,
        evaluated_at=moment,
        archive_id=snapshot.archive_id,
        interval_start=snapshot.interval_start,
        interval_end=snapshot.interval_end,
        status=(
            CollectorReliabilityStatus.PASS
            if all(checks.values())
            else CollectorReliabilityStatus.FAIL
        ),
        checks=checks,
        failed_reasons=failed,
        service_uptime_pct=snapshot.service_uptime_pct,
        healthy_stream_pct=healthy_pct,
        critical_unresolved_gap_count=snapshot.critical_unresolved_gap_count,
        critical_alert_count=snapshot.critical_alert_count,
        stream_health=snapshot.stream_health,
        growth_projection=growth_projection,
    )


def reliability_snapshot_from_daily_summary(
    summary: object,
    *,
    storage_integrity_ok: bool,
    fingerprint_integrity_ok: bool,
    stream_health: Mapping[str, object],
    expected_stream_count: int | None = None,
) -> CollectorReliabilitySnapshot:
    """Convert a duck-typed daily operations row into frozen gate evidence.

    The loose contract avoids coupling this pure module to a particular SQLite
    schema migration.  ``DailyOperationsSummary`` or an equivalent test/report
    object may be supplied as long as the named factual fields exist.
    """

    day = getattr(summary, "day")
    if isinstance(day, datetime) or not isinstance(day, date):
        raise TypeError("Daily operations summary day must be a date.")
    start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    return CollectorReliabilitySnapshot(
        archive_id=str(getattr(summary, "archive_id", DEFAULT_ARCHIVE_ID)),
        interval_start=start,
        interval_end=start + timedelta(days=1),
        service_uptime_pct=float(getattr(summary, "service_uptime_pct")),
        storage_integrity_ok=bool(storage_integrity_ok),
        fingerprint_integrity_ok=bool(fingerprint_integrity_ok),
        # A process-reliability gate fails closed on every unresolved gap in
        # the daily operational summary. Source-specific analytics may retain
        # a more granular severity classification in ``details``.
        critical_unresolved_gap_count=int(
            getattr(
                summary,
                "critical_unresolved_gap_count",
                getattr(summary, "unresolved_gap_count", 0),
            )
        ),
        critical_alert_count=int(getattr(summary, "critical_alert_count")),
        stream_health={key: _status_text(value) for key, value in stream_health.items()},
        expected_stream_count=(
            len(stream_health) if expected_stream_count is None else expected_stream_count
        ),
        details={
            "daily_summary_policy_version": getattr(summary, "policy_version", None),
            "daily_summary_fingerprint": getattr(summary, "fingerprint", None),
        },
    )


@dataclass(frozen=True)
class FutureDerivativesMLReadiness:
    """Combined authorization boundary for a future derivatives experiment."""

    evaluated_at: datetime
    data_policy_version: str
    reliability_policy_version: str
    data_report_fingerprint: str
    reliability_report_fingerprint: str
    derivatives_data_ready: bool
    collector_reliability_passed: bool
    ready_for_future_derivatives_ml: bool
    failed_reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "evaluated_at", _utc(self.evaluated_at, "evaluated_at"))
        if self.data_policy_version != DERIVATIVES_READINESS_POLICY_VERSION:
            raise ValueError("Combined readiness requires current derivatives-readiness-v2 evidence.")
        if self.reliability_policy_version != COLLECTOR_RELIABILITY_POLICY_VERSION:
            raise ValueError("Combined readiness requires collector-reliability-v1 evidence.")
        object.__setattr__(
            self,
            "data_report_fingerprint",
            _sha256(self.data_report_fingerprint, "data_report_fingerprint"),
        )
        object.__setattr__(
            self,
            "reliability_report_fingerprint",
            _sha256(
                self.reliability_report_fingerprint,
                "reliability_report_fingerprint",
            ),
        )
        expected = self.derivatives_data_ready and self.collector_reliability_passed
        if self.ready_for_future_derivatives_ml is not expected:
            raise ValueError("Future derivatives ML readiness must require both gates.")

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self)


def evaluate_future_derivatives_ml_readiness(
    data_report: DerivativesDataReadinessReport,
    reliability_report: CollectorReliabilityReport,
    *,
    evaluated_at: datetime | None = None,
) -> FutureDerivativesMLReadiness:
    """Require both independent gates; never train or open an experiment."""

    if data_report.policy_version != DERIVATIVES_READINESS_POLICY_VERSION:
        raise ValueError("Future ML requires the current derivatives readiness policy.")
    if reliability_report.policy_version != COLLECTOR_RELIABILITY_POLICY_VERSION:
        raise ValueError("Future ML requires collector-reliability-v1.")
    moment = _utc(
        evaluated_at or max(data_report.evaluated_at, reliability_report.evaluated_at),
        "evaluated_at",
    )
    if moment < data_report.evaluated_at or moment < reliability_report.evaluated_at:
        raise ValueError("Combined readiness cannot predate either report.")
    reasons: list[str] = []
    if not data_report.full_derivatives_ml_ready:
        reasons.extend(f"data readiness: {value}" for value in data_report.failed_reasons)
    if not reliability_report.passed:
        reasons.extend(
            f"collector reliability: {value}"
            for value in reliability_report.failed_reasons
        )
    ready = data_report.full_derivatives_ml_ready and reliability_report.passed
    return FutureDerivativesMLReadiness(
        evaluated_at=moment,
        data_policy_version=data_report.policy_version,
        reliability_policy_version=reliability_report.policy_version,
        data_report_fingerprint=data_report.fingerprint,
        reliability_report_fingerprint=reliability_report.fingerprint,
        derivatives_data_ready=data_report.full_derivatives_ml_ready,
        collector_reliability_passed=reliability_report.passed,
        ready_for_future_derivatives_ml=ready,
        failed_reasons=tuple(reasons),
    )


__all__ = [
    "COLLECTOR_RELIABILITY_POLICY_VERSION",
    "ArchiveGrowthProjection",
    "ArchiveSizeSample",
    "CollectorReliabilityPolicy",
    "CollectorReliabilityReport",
    "CollectorReliabilitySnapshot",
    "CollectorReliabilityStatus",
    "FutureDerivativesMLReadiness",
    "evaluate_collector_reliability",
    "evaluate_future_derivatives_ml_readiness",
    "project_archive_growth",
    "project_archive_growth_from_daily_summaries",
    "reliability_snapshot_from_daily_summary",
]
