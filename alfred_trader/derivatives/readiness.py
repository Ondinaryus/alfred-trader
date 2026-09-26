"""Versioned, profitability-independent derivatives data-readiness policy.

The contracts here answer one narrow question: is the accumulated derivatives
archive trustworthy enough to support a *later* experiment?  They do not train
a model, create a candidate, or make a trading decision.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Mapping, Sequence, TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .health import SymbolArchiveHealth
    from .operations import ArchiveOperationsStore


LEGACY_DERIVATIVES_READINESS_POLICY_VERSION = "derivatives-readiness-v1"
DERIVATIVES_READINESS_POLICY_VERSION = "derivatives-readiness-v2-source-cadence"
DEFAULT_DERIVATIVES_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


def _required(value: str, name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} cannot be empty.")
    return normalized


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _ratio(value: float, name: str) -> float:
    normalized = float(value)
    if not math.isfinite(normalized) or not 0.0 <= normalized <= 1.0:
        raise ValueError(f"{name} must be finite and within [0, 1].")
    return normalized


def _percentage(value: float, name: str) -> float:
    normalized = float(value)
    if not math.isfinite(normalized) or not 0.0 <= normalized <= 100.0:
        raise ValueError(f"{name} must be finite and within [0, 100].")
    return normalized


class ReadinessComponent(str, Enum):
    """Feature groups that can become usable independently."""

    LOW_FREQUENCY = "LOW_FREQUENCY"
    TRADE_FLOW = "TRADE_FLOW"
    ORDERBOOK = "ORDERBOOK"
    LIQUIDATION_STREAM = "LIQUIDATION_STREAM"


class ReadinessStatus(str, Enum):
    READY = "READY"
    NOT_READY = "NOT_READY"
    SOURCE_LIMITED = "SOURCE_LIMITED"


@dataclass(frozen=True)
class DerivativesReadinessPolicy:
    """Frozen engineering gates selected without reference to strategy PnL."""

    version: str = DERIVATIVES_READINESS_POLICY_VERSION
    required_symbols: tuple[str, ...] = DEFAULT_DERIVATIVES_SYMBOLS
    required_components: tuple[ReadinessComponent, ...] = (
        ReadinessComponent.LOW_FREQUENCY,
        ReadinessComponent.TRADE_FLOW,
        ReadinessComponent.ORDERBOOK,
        ReadinessComponent.LIQUIDATION_STREAM,
    )
    minimum_calendar_days: float = 90.0
    # Row floors reflect source cadence over 90 days. Funding normally emits
    # about three events/day, so applying the 5,000 high-frequency floor made
    # the old v1 policy mathematically impossible to pass.
    minimum_rows_where_meaningful: int = 5_000
    minimum_rows_by_source: tuple[tuple[str, int], ...] = (
        ("OPEN_INTEREST_HISTORY", 5_000),
        ("TAKER_BUY_SELL", 5_000),
        ("GLOBAL_ACCOUNT_RATIO", 5_000),
        ("FUNDING_RATES", 250),
        ("AGGREGATE_TRADE", 5_000),
        ("DEPTH_DIFF", 5_000),
        ("FORCE_ORDER", 0),
    )
    minimum_coverage: float = 0.95
    minimum_orderbook_valid_coverage: float = 0.95
    minimum_stream_connected_coverage: float = 0.95
    maximum_gap_pct: float = 1.0
    maximum_unresolved_severe_gaps: int = 0
    minimum_regime_diversity: int = 3

    def __post_init__(self) -> None:
        object.__setattr__(self, "version", _required(self.version, "version"))
        if self.version != DERIVATIVES_READINESS_POLICY_VERSION:
            raise ValueError(
                "Changed readiness rules require a new declared policy version."
            )
        symbols = tuple(
            _required(symbol, "required_symbol").upper()
            for symbol in self.required_symbols
        )
        components = tuple(self.required_components)
        if not symbols or len(set(symbols)) != len(symbols):
            raise ValueError("required_symbols must be non-empty and unique.")
        if not components or len(set(components)) != len(components):
            raise ValueError("required_components must be non-empty and unique.")
        object.__setattr__(self, "required_symbols", symbols)
        object.__setattr__(self, "required_components", components)
        if self.minimum_calendar_days <= 0:
            raise ValueError("minimum_calendar_days must be positive.")
        if self.minimum_rows_where_meaningful <= 0:
            raise ValueError("minimum_rows_where_meaningful must be positive.")
        row_thresholds = tuple(
            (str(source).strip().upper(), int(count))
            for source, count in self.minimum_rows_by_source
        )
        if (
            not row_thresholds
            or len({source for source, _ in row_thresholds}) != len(row_thresholds)
            or any(not source or count < 0 for source, count in row_thresholds)
        ):
            raise ValueError("minimum_rows_by_source must contain unique non-negative thresholds.")
        object.__setattr__(self, "minimum_rows_by_source", row_thresholds)
        _ratio(self.minimum_coverage, "minimum_coverage")
        _ratio(
            self.minimum_orderbook_valid_coverage,
            "minimum_orderbook_valid_coverage",
        )
        _ratio(
            self.minimum_stream_connected_coverage,
            "minimum_stream_connected_coverage",
        )
        _percentage(self.maximum_gap_pct, "maximum_gap_pct")
        if self.maximum_unresolved_severe_gaps < 0:
            raise ValueError("maximum_unresolved_severe_gaps cannot be negative.")
        if self.minimum_regime_diversity <= 0:
            raise ValueError("minimum_regime_diversity must be positive.")

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self)


@dataclass(frozen=True)
class ComponentArchiveSnapshot:
    """Point-in-time quality snapshot for one symbol and feature group.

    ``coverage`` means expected-row coverage for low-frequency data and
    connected-runtime coverage for stream data.  ``valid_coverage`` is
    additionally required for order-book reconstruction.  Liquidation row
    count may legitimately be zero; its readiness is based on listening time.
    """

    symbol: str
    component: ReadinessComponent
    archive_start: datetime
    archive_end: datetime
    row_count: int
    coverage: float
    gap_pct: float
    unresolved_severe_gap_count: int = 0
    valid_coverage: float | None = None
    schema_consistent: bool = True
    fingerprint_integrity: bool = True
    feature_available: bool = True
    point_in_time_integrity: bool = True
    required: bool = True
    source_limited: bool = False
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _required(self.symbol, "symbol").upper())
        object.__setattr__(
            self, "archive_start", _utc(self.archive_start, "archive_start")
        )
        object.__setattr__(self, "archive_end", _utc(self.archive_end, "archive_end"))
        if self.archive_end < self.archive_start:
            raise ValueError("archive_end cannot precede archive_start.")
        if self.row_count < 0:
            raise ValueError("row_count cannot be negative.")
        _ratio(self.coverage, "coverage")
        _percentage(self.gap_pct, "gap_pct")
        if self.valid_coverage is not None:
            _ratio(self.valid_coverage, "valid_coverage")
        if self.unresolved_severe_gap_count < 0:
            raise ValueError("unresolved_severe_gap_count cannot be negative.")
        if self.component is ReadinessComponent.ORDERBOOK and self.valid_coverage is None:
            raise ValueError("Order-book readiness requires valid_coverage.")

    @property
    def calendar_days(self) -> float:
        return (self.archive_end - self.archive_start).total_seconds() / 86_400.0


@dataclass(frozen=True)
class ComponentReadinessResult:
    symbol: str
    component: ReadinessComponent
    status: ReadinessStatus
    checks: Mapping[str, bool]
    reasons: tuple[str, ...]
    calendar_days: float
    row_count: int
    coverage: float
    gap_pct: float
    valid_coverage: float | None
    archive_start: datetime
    archive_end: datetime

    @property
    def ready(self) -> bool:
        return self.status is ReadinessStatus.READY


@dataclass(frozen=True)
class DerivativesDataReadinessReport:
    policy_version: str
    policy_fingerprint: str
    evaluated_at: datetime
    observed_regime_count: int
    component_results: tuple[ComponentReadinessResult, ...]
    component_ready: Mapping[ReadinessComponent, bool]
    full_derivatives_ml_ready: bool
    failed_reasons: tuple[str, ...]
    regime_catalog_version: str | None = None
    regime_evidence_fingerprints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "policy_version", _required(self.policy_version, "policy_version")
        )
        object.__setattr__(self, "evaluated_at", _utc(self.evaluated_at, "evaluated_at"))
        if self.observed_regime_count < 0:
            raise ValueError("observed_regime_count cannot be negative.")
        if len(self.policy_fingerprint) != 64 or any(
            character not in "0123456789abcdef"
            for character in self.policy_fingerprint.lower()
        ):
            raise ValueError("policy_fingerprint must be a SHA-256 digest.")
        evidence = tuple(sorted(set(self.regime_evidence_fingerprints)))
        if any(len(value) != 64 for value in evidence):
            raise ValueError("regime evidence fingerprints must be SHA-256 digests.")
        object.__setattr__(self, "regime_evidence_fingerprints", evidence)

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self)

    def canonical_payload(self) -> Mapping[str, object]:
        """Return a JSON-safe payload suitable for immutable persistence."""

        return _canonical(asdict(self))  # type: ignore[return-value]


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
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
            raise ValueError("Canonical readiness payload cannot contain NaN/Infinity.")
        return value
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise TypeError(f"Unsupported canonical readiness value: {type(value).__name__}.")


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


def _result_for(
    snapshot: ComponentArchiveSnapshot,
    policy: DerivativesReadinessPolicy,
) -> ComponentReadinessResult:
    coverage_floor = (
        policy.minimum_stream_connected_coverage
        if snapshot.component
        in {
            ReadinessComponent.TRADE_FLOW,
            ReadinessComponent.ORDERBOOK,
            ReadinessComponent.LIQUIDATION_STREAM,
        }
        else policy.minimum_coverage
    )
    thresholds = dict(policy.minimum_rows_by_source)
    constituent_rows = snapshot.details.get("constituent_rows", {})
    source_row_checks: dict[str, bool] = {}
    source_row_reasons: dict[str, str] = {}
    if isinstance(constituent_rows, Mapping) and constituent_rows:
        for source, count in sorted(constituent_rows.items()):
            minimum = thresholds.get(str(source).upper())
            if minimum is None:
                continue
            key = f"minimum_rows:{str(source).upper()}"
            source_row_checks[key] = int(count) >= minimum
            source_row_reasons[key] = (
                f"{str(source).upper()} row count {int(count)} is below {minimum}"
            )
        for source in snapshot.details.get("missing_streams", ()):
            minimum = thresholds.get(str(source).upper())
            if minimum is not None:
                key = f"minimum_rows:{str(source).upper()}"
                source_row_checks[key] = False
                source_row_reasons[key] = (
                    f"{str(source).upper()} is missing; requires {minimum} rows"
                )
    else:
        fallback = (
            0
            if snapshot.component is ReadinessComponent.LIQUIDATION_STREAM
            else policy.minimum_rows_where_meaningful
        )
        source_row_checks["minimum_rows:COMPONENT"] = snapshot.row_count >= fallback
        source_row_reasons["minimum_rows:COMPONENT"] = (
            f"row count {snapshot.row_count} is below {fallback}"
        )
    checks = {
        "minimum_calendar_days": snapshot.calendar_days
        >= policy.minimum_calendar_days,
        "minimum_rows": all(source_row_checks.values()),
        "minimum_coverage": snapshot.coverage >= coverage_floor,
        "maximum_gap_pct": snapshot.gap_pct <= policy.maximum_gap_pct,
        "severe_gaps": snapshot.unresolved_severe_gap_count
        <= policy.maximum_unresolved_severe_gaps,
        "schema_consistent": snapshot.schema_consistent is True,
        "fingerprint_integrity": snapshot.fingerprint_integrity is True,
        "feature_available": snapshot.feature_available is True,
        "point_in_time_integrity": snapshot.point_in_time_integrity is True,
        **source_row_checks,
    }
    if snapshot.component is ReadinessComponent.ORDERBOOK:
        checks["orderbook_valid_coverage"] = bool(
            snapshot.valid_coverage is not None
            and snapshot.valid_coverage >= policy.minimum_orderbook_valid_coverage
        )

    explanations = {
        "minimum_calendar_days": (
            f"archive duration {snapshot.calendar_days:.3f}d is below "
            f"{policy.minimum_calendar_days:g}d"
        ),
        "minimum_rows": "one or more source-specific row floors did not pass",
        "minimum_coverage": (
            f"coverage {snapshot.coverage:.2%} is below {coverage_floor:.2%}"
        ),
        "maximum_gap_pct": (
            f"gap rate {snapshot.gap_pct:.3g}% exceeds {policy.maximum_gap_pct:.3g}%"
        ),
        "severe_gaps": (
            f"unresolved severe gaps {snapshot.unresolved_severe_gap_count} exceed "
            f"{policy.maximum_unresolved_severe_gaps}"
        ),
        "schema_consistent": "schema consistency has not passed",
        "fingerprint_integrity": "partition fingerprint integrity has not passed",
        "feature_available": "derived feature group is unavailable",
        "point_in_time_integrity": "point-in-time integrity has not passed",
        "orderbook_valid_coverage": (
            "valid reconstructed-book coverage is below "
            f"{policy.minimum_orderbook_valid_coverage:.2%}"
        ),
        **source_row_reasons,
    }
    reasons = tuple(explanations[name] for name, passed in checks.items() if not passed)
    if snapshot.source_limited and not snapshot.required:
        status = ReadinessStatus.SOURCE_LIMITED
    else:
        status = ReadinessStatus.READY if all(checks.values()) else ReadinessStatus.NOT_READY
    return ComponentReadinessResult(
        symbol=snapshot.symbol,
        component=snapshot.component,
        status=status,
        checks=checks,
        reasons=reasons,
        calendar_days=snapshot.calendar_days,
        row_count=snapshot.row_count,
        coverage=snapshot.coverage,
        gap_pct=snapshot.gap_pct,
        valid_coverage=snapshot.valid_coverage,
        archive_start=snapshot.archive_start,
        archive_end=snapshot.archive_end,
    )


def evaluate_derivatives_data_readiness(
    snapshots: Sequence[ComponentArchiveSnapshot],
    *,
    observed_regime_count: int,
    evaluated_at: datetime,
    policy: DerivativesReadinessPolicy = DerivativesReadinessPolicy(),
    regime_catalog_version: str | None = None,
    regime_evidence_fingerprints: Sequence[str] = (),
) -> DerivativesDataReadinessReport:
    """Evaluate granular readiness without profitability or model inputs."""

    moment = _utc(evaluated_at, "evaluated_at")
    if observed_regime_count < 0:
        raise ValueError("observed_regime_count cannot be negative.")
    by_key: dict[tuple[str, ReadinessComponent], ComponentArchiveSnapshot] = {}
    for snapshot in snapshots:
        key = (snapshot.symbol, snapshot.component)
        if key in by_key:
            raise ValueError(
                f"Duplicate readiness snapshot for {snapshot.symbol}/{snapshot.component.value}."
            )
        if snapshot.archive_end > moment:
            raise ValueError("Readiness evaluation cannot predate archive evidence.")
        by_key[key] = snapshot

    results: list[ComponentReadinessResult] = []
    missing_reasons: list[str] = []
    for symbol in policy.required_symbols:
        for component in policy.required_components:
            snapshot = by_key.get((symbol, component))
            if snapshot is None:
                missing_reasons.append(
                    f"missing required snapshot for {symbol}/{component.value}"
                )
                results.append(
                    ComponentReadinessResult(
                        symbol=symbol,
                        component=component,
                        status=ReadinessStatus.NOT_READY,
                        checks={"required_snapshot_present": False},
                        reasons=(missing_reasons[-1],),
                        calendar_days=0.0,
                        row_count=0,
                        coverage=0.0,
                        gap_pct=100.0,
                        valid_coverage=None,
                        archive_start=moment,
                        archive_end=moment,
                    )
                )
            else:
                results.append(_result_for(snapshot, policy))

    # Optional/source-limited components remain visible but cannot make a
    # required feature group ready or unready.
    required_keys = {
        (symbol, component)
        for symbol in policy.required_symbols
        for component in policy.required_components
    }
    for key in sorted(by_key, key=lambda item: (item[0], item[1].value)):
        if key not in required_keys:
            results.append(_result_for(by_key[key], policy))

    component_ready = {
        component: all(
            result.ready
            for result in results
            if result.component is component
            and result.symbol in policy.required_symbols
        )
        for component in policy.required_components
    }
    regime_ready = observed_regime_count >= policy.minimum_regime_diversity
    failed_reasons = list(missing_reasons)
    failed_reasons.extend(
        f"{result.symbol}/{result.component.value}: {reason}"
        for result in results
        if result.status is ReadinessStatus.NOT_READY
        for reason in result.reasons
        if reason not in missing_reasons
    )
    if not regime_ready:
        failed_reasons.append(
            f"observed regimes {observed_regime_count} are below "
            f"{policy.minimum_regime_diversity}"
        )
    return DerivativesDataReadinessReport(
        policy_version=policy.version,
        policy_fingerprint=policy.fingerprint,
        evaluated_at=moment,
        observed_regime_count=observed_regime_count,
        component_results=tuple(results),
        component_ready=component_ready,
        full_derivatives_ml_ready=all(component_ready.values()) and regime_ready,
        failed_reasons=tuple(failed_reasons),
        regime_catalog_version=regime_catalog_version,
        regime_evidence_fingerprints=tuple(regime_evidence_fingerprints),
    )


def snapshots_from_archive_health(
    rows: Sequence["SymbolArchiveHealth"],
    *,
    evaluated_at: datetime,
    fingerprint_integrity: bool | Mapping[tuple[str, ReadinessComponent], bool] = False,
    schema_consistent: bool = True,
    point_in_time_integrity: bool = True,
    feature_availability: Mapping[tuple[str, ReadinessComponent], bool] | None = None,
) -> tuple[ComponentArchiveSnapshot, ...]:
    """Convert indexed operational health into the frozen readiness contract."""

    moment = _utc(evaluated_at, "evaluated_at")
    available = dict(feature_availability or {})
    fingerprint_by_component = (
        dict(fingerprint_integrity)
        if isinstance(fingerprint_integrity, Mapping)
        else None
    )
    snapshots: list[ComponentArchiveSnapshot] = []
    for row in rows:
        by_name = {value.stream: value for value in row.streams}
        group_names = {
            ReadinessComponent.LOW_FREQUENCY: (
                "OPEN_INTEREST_HISTORY", "TAKER_BUY_SELL",
                "GLOBAL_ACCOUNT_RATIO", "FUNDING_RATES",
            ),
            ReadinessComponent.TRADE_FLOW: ("AGGREGATE_TRADE",),
            ReadinessComponent.ORDERBOOK: ("DEPTH_DIFF",),
            ReadinessComponent.LIQUIDATION_STREAM: ("FORCE_ORDER",),
        }
        for component, required_names in group_names.items():
            streams = tuple(
                by_name[name] for name in required_names if name in by_name
            )
            missing_names = tuple(
                name for name in required_names if name not in by_name
            )
            starts = [value.archive_start for value in streams if value.archive_start is not None]
            ends = [value.archive_end for value in streams if value.archive_end is not None]
            complete_boundaries = (
                not missing_names
                and len(starts) == len(required_names)
                and len(ends) == len(required_names)
            )
            if complete_boundaries:
                # A grouped feature set is only as old as its youngest
                # required constituent and only current through its stalest
                # constituent.  Using the outer union would let 90 days of OI
                # disguise one day of funding history.
                start = max(starts)
                end = min(moment, min(ends))
                if end < start:
                    end = start
            else:
                start = end = moment
            coverage_values = [
                0.0 if value.coverage_pct is None else value.coverage_pct
                for value in streams
            ]
            if missing_names:
                coverage_values.append(0.0)
            coverage = min(coverage_values, default=0.0) / 100.0
            duration = max(0.0, (end - start).total_seconds())
            unresolved_seconds = sum(
                value.total_unresolved_gap_seconds for value in streams
                if value.unresolved_gap_count
            )
            gap_pct = 0.0 if duration <= 0 else min(100.0, 100.0 * unresolved_seconds / duration)
            # For a multi-source component the minimum constituent row count
            # enforces the frozen "every required source" gate.  Summing could
            # allow a dense feed to hide an empty one.
            row_count = (
                0 if missing_names or not streams
                else min(value.observed_rows for value in streams)
            )
            snapshots.append(ComponentArchiveSnapshot(
                symbol=row.symbol, component=component, archive_start=start, archive_end=end,
                row_count=row_count, coverage=coverage,
                gap_pct=gap_pct,
                unresolved_severe_gap_count=sum(value.unresolved_gap_count for value in streams),
                valid_coverage=(coverage if component is ReadinessComponent.ORDERBOOK else None),
                schema_consistent=schema_consistent,
                fingerprint_integrity=(
                    fingerprint_by_component.get((row.symbol, component), False)
                    if fingerprint_by_component is not None
                    else bool(fingerprint_integrity)
                ),
                feature_available=available.get((row.symbol, component), False),
                point_in_time_integrity=point_in_time_integrity,
                source_limited=(component is ReadinessComponent.LIQUIDATION_STREAM),
                details={
                    "stream_statuses": {
                        value.stream: value.status.value for value in streams
                    },
                    "constituent_rows": {
                        value.stream: value.observed_rows for value in streams
                    },
                    "constituent_coverage_pct": {
                        value.stream: value.coverage_pct for value in streams
                    },
                    "missing_streams": missing_names,
                },
            ))
    return tuple(snapshots)


def persist_readiness_report(
    store: "ArchiveOperationsStore",
    report: DerivativesDataReadinessReport,
) -> str:
    """Persist an immutable report; this does not unlock or mutate an experiment."""

    report_id = f"readiness-{report.policy_version}-{report.evaluated_at.date().isoformat()}-{report.fingerprint[:16]}"
    store.save_readiness_report(
        report_id=report_id, policy_version=report.policy_version,
        evaluated_at=report.evaluated_at, fingerprint=report.fingerprint,
        payload=report.canonical_payload(),
    )
    return report_id


def _component_feature_availability(
    snapshots: Sequence[ComponentArchiveSnapshot],
    operations: "ArchiveOperationsStore",
) -> Mapping[tuple[str, ReadinessComponent], bool]:
    """Resolve independently persisted feature-family evidence fail-closed."""

    from .snapshot import DERIVATIVES_FEATURE_VERSION

    result: dict[tuple[str, ReadinessComponent], bool] = {}
    for snapshot in snapshots:
        evidence = operations.feature_component_progress(
            snapshot.symbol, DERIVATIVES_FEATURE_VERSION, snapshot.component.value
        )
        result[(snapshot.symbol, snapshot.component)] = any(
            value.start_time <= snapshot.archive_start
            and value.end_time >= snapshot.archive_end
            and value.row_count > 0
            and value.point_in_time_integrity
            and len(value.dataset_fingerprint) == 64
            and bool(value.source_fingerprints)
            for value in evidence
        )
    return result


def _audited_fingerprint_integrity(
    snapshots: Sequence[ComponentArchiveSnapshot],
    *,
    operations: "ArchiveOperationsStore",
    raw_archive,
    evaluated_at: datetime,
) -> Mapping[tuple[str, ReadinessComponent], bool]:
    """Prove every contributing raw manifest has a current persisted PASS.

    A process-wide success flag is insufficient: a new part can be committed
    after that audit.  Empty archives and manifests without a matching PASS
    are intentionally unready.
    """

    from .operations import FingerprintAuditStatus
    from .raw_archive import RawStream, is_auditable_empty_manifest

    streams_for = {
        ReadinessComponent.TRADE_FLOW: (RawStream.AGGREGATE_TRADE,),
        ReadinessComponent.ORDERBOOK: (
            RawStream.DEPTH_DIFF, RawStream.DEPTH_SNAPSHOT,
        ),
        ReadinessComponent.LIQUIDATION_STREAM: (RawStream.FORCE_ORDER,),
    }
    audits = operations.fingerprint_audits(through=evaluated_at)

    def passed(manifest) -> bool:
        matches = tuple(
            value for value in audits
            if value.dataset_id == manifest.dataset_id
            and value.expected_fingerprint == manifest.fingerprint
            and value.relative_path == manifest.relative_path
            and value.timestamp >= manifest.created_at
        )
        return bool(matches) and matches[-1].status is FingerprintAuditStatus.PASS

    result: dict[tuple[str, ReadinessComponent], bool] = {}
    all_selected = []
    for snapshot in snapshots:
        streams = streams_for.get(snapshot.component)
        if streams is None:
            continue
        manifests = tuple(
            value
            for stream in streams
            for value in raw_archive.manifests(symbol=snapshot.symbol, stream=stream)
            if (
                value.row_count > 0
                or (
                    snapshot.component is ReadinessComponent.LIQUIDATION_STREAM
                    and is_auditable_empty_manifest(value)
                )
            )
            and value.requested_start < snapshot.archive_end
            and value.requested_end > snapshot.archive_start
        )
        all_selected.extend(manifests)
        result[(snapshot.symbol, snapshot.component)] = bool(manifests) and all(
            passed(value) for value in manifests
        )
    overall = bool(all_selected) and all(passed(value) for value in all_selected)
    for snapshot in snapshots:
        if snapshot.component is ReadinessComponent.LOW_FREQUENCY:
            # Low-frequency stores validate their own record fingerprints on
            # load. Requiring the same successful raw-evidence boundary keeps
            # an entirely empty/unaudited archive from reporting full ready.
            result[(snapshot.symbol, snapshot.component)] = overall
    return result


def _persisted_regime_evidence(
    operations: "ArchiveOperationsStore",
    snapshots: Sequence[ComponentArchiveSnapshot],
    *,
    evaluated_at: datetime,
):
    from .operations import REGIME_CATALOG_VERSION
    from .regimes import PersistedRegimeEvidenceProvider

    if not snapshots:
        return 0, REGIME_CATALOG_VERSION, ()
    start = max(value.archive_start for value in snapshots)
    end = min(value.archive_end for value in snapshots)
    if end <= start:
        return 0, REGIME_CATALOG_VERSION, ()
    snapshot = PersistedRegimeEvidenceProvider(
        operations, catalog_version=REGIME_CATALOG_VERSION
    ).snapshot(start=start, end=end, as_of=evaluated_at)
    return (
        snapshot.diversity,
        REGIME_CATALOG_VERSION,
        snapshot.evidence_fingerprints,
    )


def evaluate_archive_readiness(
    rows: Sequence["SymbolArchiveHealth"],
    *,
    evaluated_at: datetime,
    observed_regime_count: int | None = None,
    policy: DerivativesReadinessPolicy = DerivativesReadinessPolicy(),
    operations: "ArchiveOperationsStore | None" = None,
    raw_archive=None,
    fingerprint_integrity: bool = False,
    schema_consistent: bool = True,
    point_in_time_integrity: bool = True,
    feature_availability: Mapping[tuple[str, ReadinessComponent], bool] | None = None,
) -> DerivativesDataReadinessReport:
    provisional = snapshots_from_archive_health(
        rows,
        evaluated_at=evaluated_at,
        fingerprint_integrity=False,
        schema_consistent=schema_consistent,
        point_in_time_integrity=point_in_time_integrity,
        feature_availability={},
    )
    if feature_availability is None and operations is not None:
        feature_availability = _component_feature_availability(
            provisional, operations
        )
    resolved_fingerprint_integrity: (
        bool | Mapping[tuple[str, ReadinessComponent], bool]
    ) = fingerprint_integrity
    if raw_archive is not None and operations is not None:
        resolved_fingerprint_integrity = _audited_fingerprint_integrity(
            provisional,
            operations=operations,
            raw_archive=raw_archive,
            evaluated_at=evaluated_at,
        )
    snapshots = snapshots_from_archive_health(
        rows, evaluated_at=evaluated_at,
        fingerprint_integrity=resolved_fingerprint_integrity,
        schema_consistent=schema_consistent,
        point_in_time_integrity=point_in_time_integrity,
        feature_availability=feature_availability,
    )
    regime_version = None
    regime_fingerprints: tuple[str, ...] = ()
    if observed_regime_count is None:
        if operations is None:
            observed_regime_count = 0
        else:
            (
                observed_regime_count,
                regime_version,
                regime_fingerprints,
            ) = _persisted_regime_evidence(
                operations, snapshots, evaluated_at=evaluated_at
            )
    report = evaluate_derivatives_data_readiness(
        snapshots, observed_regime_count=observed_regime_count,
        evaluated_at=evaluated_at, policy=policy,
        regime_catalog_version=regime_version,
        regime_evidence_fingerprints=regime_fingerprints,
    )
    if operations is not None:
        persist_readiness_report(operations, report)
    return report


def create_research_dataset_seal(
    report: DerivativesDataReadinessReport,
    rows: Sequence["SymbolArchiveHealth"],
    *,
    operations: "ArchiveOperationsStore",
    raw_archive,
    feature_versions: Sequence[str],
):
    """Seal ready evidence without training or opening E-P4B-0001.

    Calling this before every frozen readiness gate passes is an error.  The
    returned manifest is evidence only; it grants no Evolution authority.
    """

    from .operations import DerivativesResearchDatasetSeal

    if not report.full_derivatives_ml_ready:
        raise ValueError("A 90-day research seal requires every frozen readiness gate to pass.")
    if not feature_versions:
        raise ValueError("A research seal requires an explicit feature version.")
    if not report.regime_catalog_version or not report.regime_evidence_fingerprints:
        raise ValueError("A research seal requires persisted versioned regime evidence.")
    # Persisting is idempotent and makes the report itself part of the durable
    # evidence boundary before any seal can reference its fingerprint.
    persist_readiness_report(operations, report)
    required_results = tuple(
        value for value in report.component_results
        if value.symbol in DEFAULT_DERIVATIVES_SYMBOLS
        and value.component in DerivativesReadinessPolicy().required_components
    )
    if not required_results:
        raise ValueError("A research seal requires explicit component boundaries.")
    start = max(value.archive_start for value in required_results)
    end = min(value.archive_end for value in required_results)
    if end <= start:
        raise ValueError("Ready components do not share a common research interval.")

    from .operations import FingerprintAuditStatus
    from .raw_archive import RawStream, is_auditable_empty_manifest

    required_streams = {
        RawStream.AGGREGATE_TRADE,
        RawStream.DEPTH_DIFF,
        RawStream.DEPTH_SNAPSHOT,
        RawStream.FORCE_ORDER,
    }
    manifests = tuple(
        value for value in raw_archive.manifests()
        if value.symbol in DEFAULT_DERIVATIVES_SYMBOLS
        and value.stream in required_streams
        and (
            value.row_count > 0
            or is_auditable_empty_manifest(value)
        )
        and value.requested_start < end
        and value.requested_end > start
    )
    fingerprints = tuple(sorted(value.fingerprint for value in manifests))
    if not fingerprints:
        raise ValueError("A research seal requires immutable raw archive fingerprints.")
    audits = operations.fingerprint_audits(through=report.evaluated_at)
    for manifest in manifests:
        matches = tuple(
            value for value in audits
            if value.dataset_id == manifest.dataset_id
            and value.expected_fingerprint == manifest.fingerprint
            and value.relative_path == manifest.relative_path
            and value.timestamp >= manifest.created_at
        )
        if not matches or matches[-1].status is not FingerprintAuditStatus.PASS:
            raise ValueError("A research seal cannot include unaudited raw evidence.")

    feature_fingerprints: set[str] = set()
    for version in sorted(set(feature_versions)):
        for symbol in DEFAULT_DERIVATIVES_SYMBOLS:
            for component in DerivativesReadinessPolicy().required_components:
                progress = operations.feature_component_progress(
                    symbol, version, component.value
                )
                valid = tuple(
                    value for value in progress
                    if value.start_time <= start
                    and value.end_time >= end
                    and value.row_count > 0
                    and value.point_in_time_integrity
                )
                if not valid:
                    raise ValueError(
                        "A research seal requires validated component-level feature progress."
                    )
                feature_fingerprints.add(valid[-1].dataset_fingerprint)
    coverage = {
        f"{result.symbol}:{result.component.value}": result.coverage
        for result in report.component_results
    }
    unresolved = sum(
        gap.recovery_status.value in {"OPEN", "PARTIALLY_RECOVERED"}
        for gap in operations.gaps(unresolved_only=True)
        if gap.symbol in DEFAULT_DERIVATIVES_SYMBOLS
        and gap.start_time < end
        and gap.end_time > start
    )
    identity = hashlib.sha256(json.dumps(
        {
            "report": report.fingerprint,
            "raw": fingerprints,
            "features": sorted(feature_versions),
            "feature_fingerprints": sorted(feature_fingerprints),
            "regimes": sorted(report.regime_evidence_fingerprints),
            "start": start.isoformat(),
            "end": end.isoformat(),
        }, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    seal = DerivativesResearchDatasetSeal(
        dataset_id=f"derivatives-research-{identity[:20]}",
        dataset_version="derivatives-research-dataset-v2-evidence-slice",
        start_time=start, end_time=end,
        symbols=tuple(sorted(row.symbol for row in rows)),
        raw_archive_fingerprints=fingerprints,
        feature_versions=tuple(sorted(feature_versions)), coverage=coverage,
        unresolved_gap_count=unresolved,
        quality_status="VALIDATED_READY", created_at=report.evaluated_at,
        feature_fingerprints=tuple(sorted(feature_fingerprints)),
        readiness_report_fingerprint=report.fingerprint,
        regime_evidence_fingerprints=report.regime_evidence_fingerprints,
    )
    operations.save_research_dataset_seal(seal)
    return seal


__all__ = [
    "DEFAULT_DERIVATIVES_SYMBOLS",
    "DERIVATIVES_READINESS_POLICY_VERSION",
    "LEGACY_DERIVATIVES_READINESS_POLICY_VERSION",
    "ComponentArchiveSnapshot",
    "ComponentReadinessResult",
    "DerivativesDataReadinessReport",
    "DerivativesReadinessPolicy",
    "ReadinessComponent",
    "ReadinessStatus",
    "evaluate_derivatives_data_readiness",
    "evaluate_archive_readiness",
    "create_research_dataset_seal",
    "persist_readiness_report",
    "snapshots_from_archive_health",
]
