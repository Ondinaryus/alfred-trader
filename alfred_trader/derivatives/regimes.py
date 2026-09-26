"""Deterministic, point-in-time market-regime evidence catalog.

Regime labels are archive-quality evidence, not trading signals.  The v1 rule
uses non-overlapping completed candle windows and is intentionally simple so
the same source bytes always produce the same immutable catalog entries.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from ..domain import Candle
from .operations import (
    ArchiveOperationsStore,
    MarketRegimeEvidence,
    REGIME_CATALOG_VERSION,
)


@dataclass(frozen=True)
class RegimeCatalogPolicy:
    version: str = REGIME_CATALOG_VERSION
    window_bars: int = 96
    trend_return_threshold: float = 0.02

    def __post_init__(self) -> None:
        if self.version != REGIME_CATALOG_VERSION:
            raise ValueError("Changed regime rules require a new catalog version.")
        if self.window_bars < 2:
            raise ValueError("Regime windows require at least two bars.")
        if (
            not math.isfinite(self.trend_return_threshold)
            or self.trend_return_threshold <= 0
        ):
            raise ValueError("trend_return_threshold must be finite and positive.")


@dataclass(frozen=True)
class RegimeEvidenceSnapshot:
    catalog_version: str
    labels: tuple[str, ...]
    evidence_fingerprints: tuple[str, ...]

    @property
    def diversity(self) -> int:
        return len(set(self.labels))


def classify_regime_windows(
    candles: Sequence[Candle] | Iterable[Candle],
    *,
    source_dataset_fingerprint: str,
    policy: RegimeCatalogPolicy = RegimeCatalogPolicy(),
) -> tuple[MarketRegimeEvidence, ...]:
    """Classify complete windows with no future access or shuffled samples."""

    if len(source_dataset_fingerprint) != 64:
        raise ValueError("Regime catalog source fingerprint must be SHA-256.")
    ordered = tuple(sorted(candles, key=lambda value: value.open_time))
    if not ordered:
        return ()
    symbol = ordered[0].symbol.upper()
    timeframe = ordered[0].timeframe
    if any(
        value.symbol.upper() != symbol or value.timeframe != timeframe
        for value in ordered
    ):
        raise ValueError("A regime catalog batch must use one symbol/timeframe.")
    if any(
        later.open_time <= earlier.open_time
        for earlier, later in zip(ordered, ordered[1:])
    ):
        raise ValueError("Regime catalog candles must have unique timestamps.")

    result: list[MarketRegimeEvidence] = []
    for offset in range(0, len(ordered), policy.window_bars):
        window = ordered[offset:offset + policy.window_bars]
        if len(window) != policy.window_bars:
            break
        start_price = float(window[0].open)
        end_price = float(window[-1].close)
        if start_price <= 0 or end_price <= 0:
            raise ValueError("Regime catalog prices must be positive.")
        total_return = end_price / start_price - 1.0
        if total_return >= policy.trend_return_threshold:
            label = "TREND_UP"
        elif total_return <= -policy.trend_return_threshold:
            label = "TREND_DOWN"
        else:
            label = "RANGE"
        identity_payload = {
            "catalog_version": policy.version,
            "symbol": symbol,
            "timeframe": timeframe,
            "start": window[0].open_time.isoformat(),
            "end": window[-1].close_time.isoformat(),
            "source_fingerprint": source_dataset_fingerprint,
        }
        identity = hashlib.sha256(json.dumps(
            identity_payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        result.append(MarketRegimeEvidence(
            evidence_id=f"regime-{identity[:24]}",
            symbol=symbol,
            regime=label,
            start_time=window[0].open_time,
            end_time=window[-1].close_time,
            available_at=window[-1].close_time,
            source_dataset_fingerprints=(source_dataset_fingerprint,),
            method=(
                f"nonoverlap-close-return;bars={policy.window_bars};"
                f"threshold={policy.trend_return_threshold:g};timeframe={timeframe}"
            ),
            catalog_version=policy.version,
        ))
    return tuple(result)


class PersistedRegimeEvidenceProvider:
    """Read only eligible persisted regime evidence for one proven slice."""

    def __init__(
        self,
        operations: ArchiveOperationsStore,
        *,
        catalog_version: str = REGIME_CATALOG_VERSION,
    ) -> None:
        if catalog_version != REGIME_CATALOG_VERSION:
            raise ValueError("Unsupported regime catalog version.")
        self.operations = operations
        self.catalog_version = catalog_version

    def snapshot(
        self, *, start: datetime, end: datetime, as_of: datetime
    ) -> RegimeEvidenceSnapshot:
        evidence = self.operations.regime_evidence(
            catalog_version=self.catalog_version,
            through=as_of,
            start=start,
            end=end,
        )
        eligible = tuple(
            value for value in evidence
            if value.start_time >= start
            and value.end_time <= end
            and value.available_at <= as_of
        )
        return RegimeEvidenceSnapshot(
            catalog_version=self.catalog_version,
            labels=tuple(value.regime for value in eligible),
            evidence_fingerprints=tuple(
                sorted(value.fingerprint for value in eligible)
            ),
        )


__all__ = [
    "PersistedRegimeEvidenceProvider",
    "RegimeCatalogPolicy",
    "RegimeEvidenceSnapshot",
    "classify_regime_windows",
]
