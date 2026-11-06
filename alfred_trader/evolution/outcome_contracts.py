"""Versioned, immutable COMPLETE-evidence contracts (not training permission)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json


ADAPTER_VERSION = "phase10-complete-adapter-v1"


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Evidence timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


@dataclass(frozen=True)
class OutcomeEligibilityPolicy:
    policy_id: str
    version: str
    activation_watermark: datetime
    research_floor: int = 100
    research_days: int = 30
    bucket_floor: int = 30

    def __post_init__(self) -> None:
        if not self.policy_id.strip() or not self.version.strip():
            raise ValueError("Policy identity/version are required.")
        if any(type(value) is not int or value < 1 for value in
               (self.research_floor, self.research_days, self.bucket_floor)):
            raise ValueError("Policy floors must be positive integers.")
        object.__setattr__(self, "activation_watermark", utc(self.activation_watermark))


@dataclass(frozen=True)
class OutcomeReceipt:
    source_id: str
    source_outcome_id: str
    source_fingerprint: str
    track: str
    symbol: str
    model_versions: tuple[str, str, str]  # Entry, Exit, Risk; exact persisted versions.
    close_time: datetime
    first_observed_at: datetime
    adapter_version: str
    policy_id: str
    policy_version: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.source_id, self.source_outcome_id, self.source_fingerprint, self.symbol,
            self.adapter_version, self.policy_id, self.policy_version, *self.model_versions
        )) or len(self.model_versions) != 3:
            raise ValueError("Receipt provenance is required.")
        if self.track not in {"BASELINE", "CHALLENGER"}:
            raise ValueError("Unknown receipt track.")
        object.__setattr__(self, "model_versions", tuple(self.model_versions))
        for name in ("close_time", "first_observed_at"):
            object.__setattr__(self, name, utc(getattr(self, name)))
        if self.close_time > self.first_observed_at:
            raise ValueError("Outcome cannot be observed before closure.")


@dataclass(frozen=True)
class FrozenResearchCohort:
    cohort_id: str
    source_id: str
    policy_id: str
    policy_version: str
    cutoff: datetime
    track: str
    model_versions: tuple[str, str, str]
    members: tuple[tuple[str, str], ...]  # Outcome identity and fingerprint.
    split_roles: tuple[tuple[str, str], ...]
    fingerprint: str = ""

    def __post_init__(self) -> None:
        if not self.cohort_id.strip() or self.track not in {"BASELINE", "CHALLENGER"}:
            raise ValueError("Cohort identity and track are required.")
        object.__setattr__(self, "cutoff", utc(self.cutoff))
        object.__setattr__(self, "model_versions", tuple(self.model_versions))
        members = tuple(sorted(tuple(pair) for pair in self.members))
        roles = tuple(sorted(tuple(pair) for pair in self.split_roles))
        if not members or len({key for key, _ in members}) != len(members):
            raise ValueError("Cohort requires unique nonempty membership.")
        if len(roles) != len(members) or {key for key, _ in roles} != {key for key, _ in members}:
            raise ValueError("Every member requires exactly one split role.")
        if any(role not in {"RESEARCH", "TRAIN", "CALIBRATION", "VALIDATION", "UNTOUCHED_TEST"}
               for _, role in roles):
            raise ValueError("Unknown split role (metadata only, not execution permission).")
        object.__setattr__(self, "members", members)
        object.__setattr__(self, "split_roles", roles)
        expected = digest([self.cohort_id, self.source_id, self.policy_id, self.policy_version,
                           self.cutoff.isoformat(), self.track, self.model_versions, members, roles])
        if self.fingerprint and self.fingerprint != expected:
            raise ValueError("Cohort fingerprint conflict.")
        object.__setattr__(self, "fingerprint", expected)


@dataclass(frozen=True)
class OutcomeReadiness:
    status: str
    reasons: tuple[str, ...]
    eligible_count: int | None
    bucket_ready: bool
