from __future__ import annotations

from datetime import datetime

from .contracts import PoolRecord, SourceHealth, TokenCandidate, TokenRiskRecord


def _time(value):
    return None if value is None else datetime.fromisoformat(value)


def candidate_from_payload(value):
    value = dict(value)
    for key in ("discovered_at", "received_at"):
        value[key] = _time(value[key])
    return TokenCandidate(**value)


def pool_from_payload(value):
    value = dict(value)
    for key in ("created_at", "observed_at", "received_at"):
        value[key] = _time(value.get(key))
    return PoolRecord(**value)


def risk_from_payload(value):
    value = dict(value)
    for key in ("observed_at", "received_at"):
        value[key] = _time(value[key])
    value["reasons"] = tuple(value.get("reasons", ()))
    return TokenRiskRecord(**value)


def health_from_payload(value):
    value = dict(value)
    for key in ("checked_at", "coverage_start", "coverage_end"):
        value[key] = _time(value.get(key))
    return SourceHealth(**value)
