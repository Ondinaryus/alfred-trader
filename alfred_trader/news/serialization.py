"""Strict conversion from persisted JSON to typed Phase 5 contracts."""

from __future__ import annotations

from datetime import datetime

from .contracts import EventRecord, MacroRecord, SourceHealth


def _time(value):
    return None if value is None else datetime.fromisoformat(value)


def event_from_payload(value: dict) -> EventRecord:
    value = dict(value)
    for key in ("published_at", "received_at", "effective_at"):
        value[key] = _time(value.get(key))
    value["entities"] = tuple(value.get("entities", ()))
    value["symbols"] = tuple(value.get("symbols", ()))
    return EventRecord(**value)


def macro_from_payload(value: dict) -> MacroRecord:
    value = dict(value)
    for key in ("scheduled_at", "published_at", "received_at", "effective_at"):
        value[key] = _time(value.get(key))
    return MacroRecord(**value)


def health_from_payload(value: dict) -> SourceHealth:
    value = dict(value)
    for key in ("checked_at", "last_published_at", "coverage_start", "coverage_end"):
        value[key] = _time(value.get(key))
    return SourceHealth(**value)
