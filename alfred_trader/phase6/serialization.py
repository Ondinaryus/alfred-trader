from __future__ import annotations

from datetime import datetime

from .contracts import NarrativeRecord, OnChainRecord, Phase6Health


def _time(value): return None if value is None else datetime.fromisoformat(value)


def on_chain_from_payload(value):
    value = dict(value); value["observed_at"] = _time(value["observed_at"]); value["received_at"] = _time(value["received_at"]); return OnChainRecord(**value)


def narrative_from_payload(value):
    value = dict(value)
    for key in ("published_at", "observed_at", "received_at"): value[key] = _time(value.get(key))
    value["entities"] = tuple(value.get("entities", ()))
    return NarrativeRecord(**value)


def health_from_payload(value):
    value = dict(value)
    for key in ("checked_at", "coverage_start", "coverage_end"): value[key] = _time(value.get(key))
    return Phase6Health(**value)
