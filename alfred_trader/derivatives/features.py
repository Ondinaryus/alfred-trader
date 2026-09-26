"""Versioned derivatives-only feature hooks.

This module is deliberately independent from ``alfred_trader.ml.features`` and
the frozen Phase 3 feature signatures.  Adding a derivatives feature therefore
cannot silently alter a historical Phase 3 model input vector.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping

from .basis import basis_as_of, calculate_basis
from .funding import latest_realized_as_of, next_published_estimate_as_of
from .mark_price import mark_price_as_of
from .models import (
    BasisRecord,
    FundingRateRecord,
    MarkPriceRecord,
    PublishedFundingEstimate,
    utc_datetime,
)
from .validation import DerivativesValidationError, normalize_symbol


DERIVATIVES_FEATURE_VERSION = "derivatives-feature-hooks-v1"
DERIVATIVES_FEATURE_SET_VERSION = DERIVATIVES_FEATURE_VERSION
DERIVATIVES_FEATURE_NAMES = (
    "mark_price",
    "index_price",
    "basis",
    "basis_pct",
    "last_realized_funding_rate",
    "published_funding_estimate",
)


@dataclass(frozen=True)
class DerivativesFeatures:
    """Auditable point-in-time derivatives feature vector."""

    symbol: str
    as_of: datetime
    feature_version: str
    mark_price: float | None
    index_price: float | None
    basis: float | None
    basis_pct: float | None
    last_realized_funding_rate: float | None
    published_funding_estimate: float | None
    mark_timestamp: datetime | None = None
    basis_timestamp: datetime | None = None
    last_realized_funding_time: datetime | None = None
    estimate_published_at: datetime | None = None
    estimated_funding_time: datetime | None = None

    def __post_init__(self) -> None:
        if self.feature_version != DERIVATIVES_FEATURE_VERSION:
            raise ValueError(
                "Unsupported derivatives feature version; Phase 3 feature versions "
                "cannot be used for this separate feature set."
            )
        object.__setattr__(self, "symbol", normalize_symbol(self.symbol))
        try:
            normalized_as_of = utc_datetime(self.as_of, "as_of")
        except (AttributeError, TypeError, ValueError) as exc:
            raise DerivativesValidationError(str(exc)) from exc
        object.__setattr__(self, "as_of", normalized_as_of)

        for field_name in (
            "mark_timestamp",
            "basis_timestamp",
            "last_realized_funding_time",
            "estimate_published_at",
            "estimated_funding_time",
        ):
            value = getattr(self, field_name)
            if value is not None:
                try:
                    normalized = utc_datetime(value, field_name)
                except (AttributeError, TypeError, ValueError) as exc:
                    raise DerivativesValidationError(str(exc)) from exc
                object.__setattr__(self, field_name, normalized)

        for field_name in DERIVATIVES_FEATURE_NAMES:
            value = getattr(self, field_name)
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{field_name} must be finite when supplied.")
        if self.mark_price is not None and self.mark_price <= 0:
            raise ValueError("mark_price must be positive when supplied.")
        if self.index_price is not None and self.index_price <= 0:
            raise ValueError("index_price must be positive when supplied.")
        if (self.basis is None) != (self.basis_pct is None):
            raise ValueError("basis and basis_pct must be supplied together.")
        if (self.last_realized_funding_rate is None) != (
            self.last_realized_funding_time is None
        ):
            raise ValueError("Realized funding value and timestamp must be supplied together.")
        estimate_fields = (
            self.published_funding_estimate,
            self.estimate_published_at,
            self.estimated_funding_time,
        )
        if any(item is None for item in estimate_fields) and any(
            item is not None for item in estimate_fields
        ):
            raise ValueError("Published funding estimate value and timestamps must be complete.")
        for field_name in (
            "mark_timestamp",
            "basis_timestamp",
            "last_realized_funding_time",
            "estimate_published_at",
        ):
            value = getattr(self, field_name)
            if value is not None and value > normalized_as_of:
                raise ValueError(f"{field_name} cannot be in the future relative to as_of.")

    @property
    def version(self) -> str:
        return self.feature_version

    @property
    def values(self) -> tuple[float | None, ...]:
        return tuple(getattr(self, name) for name in DERIVATIVES_FEATURE_NAMES)

    def as_mapping(self) -> Mapping[str, float | None]:
        return {name: getattr(self, name) for name in DERIVATIVES_FEATURE_NAMES}


DerivativesFeatureVector = DerivativesFeatures


def _one_input(
    primary: Iterable[object], alias: Iterable[object] | None, primary_name: str
) -> tuple[object, ...]:
    primary_values = tuple(primary)
    if alias is None:
        return primary_values
    alias_values = tuple(alias)
    if primary_values:
        raise ValueError(f"Supply either {primary_name} or its compatibility alias, not both.")
    return alias_values


def build_derivatives_features(
    symbol: str,
    as_of: datetime,
    *,
    mark_price_records: Iterable[MarkPriceRecord] = (),
    basis_records: Iterable[BasisRecord] = (),
    funding_rates: Iterable[FundingRateRecord] = (),
    published_funding_estimates: Iterable[PublishedFundingEstimate] = (),
    feature_version: str = DERIVATIVES_FEATURE_VERSION,
    mark_records: Iterable[MarkPriceRecord] | None = None,
    funding_records: Iterable[FundingRateRecord] | None = None,
    estimates: Iterable[PublishedFundingEstimate] | None = None,
) -> DerivativesFeatures:
    """Build one feature vector using only information available at ``as_of``."""

    normalized_symbol = normalize_symbol(symbol)
    try:
        cutoff = utc_datetime(as_of, "as_of")
    except (AttributeError, TypeError, ValueError) as exc:
        raise DerivativesValidationError(str(exc)) from exc
    if feature_version != DERIVATIVES_FEATURE_VERSION:
        raise ValueError(
            f"Unsupported derivatives feature version {feature_version!r}; "
            f"expected {DERIVATIVES_FEATURE_VERSION!r}."
        )

    marks = _one_input(mark_price_records, mark_records, "mark_price_records")
    funding = _one_input(funding_rates, funding_records, "funding_rates")
    published = _one_input(
        published_funding_estimates, estimates, "published_funding_estimates"
    )
    mark = mark_price_as_of(marks, cutoff)  # type: ignore[arg-type]
    basis = basis_as_of(basis_records, cutoff)
    realized = latest_realized_as_of(
        funding, cutoff, symbol=normalized_symbol  # type: ignore[arg-type]
    )
    estimate = next_published_estimate_as_of(
        published, cutoff, symbol=normalized_symbol  # type: ignore[arg-type]
    )

    if mark is not None and mark.symbol != normalized_symbol:
        raise DerivativesValidationError("Mark-price feature symbol mismatch.")
    if basis is not None and basis.symbol != normalized_symbol:
        raise DerivativesValidationError("Basis feature symbol mismatch.")

    mark_price = None if mark is None else mark.mark_price
    index_price = None if mark is None else mark.index_price
    basis_amount = None if basis is None else basis.basis
    basis_fraction = None if basis is None else basis.basis_pct
    basis_timestamp = None if basis is None else basis.timestamp
    if basis is None and mark is not None and mark.index_price is not None:
        basis_amount, basis_fraction = calculate_basis(mark.mark_price, mark.index_price)
        basis_timestamp = mark.timestamp

    return DerivativesFeatures(
        symbol=normalized_symbol,
        as_of=cutoff,
        feature_version=feature_version,
        mark_price=mark_price,
        index_price=index_price,
        basis=basis_amount,
        basis_pct=basis_fraction,
        last_realized_funding_rate=(
            None if realized is None else realized.funding_rate
        ),
        published_funding_estimate=(
            None if estimate is None else estimate.predicted_funding_rate
        ),
        mark_timestamp=None if mark is None else mark.timestamp,
        basis_timestamp=basis_timestamp,
        last_realized_funding_time=(
            None if realized is None else realized.funding_time
        ),
        estimate_published_at=(
            None if estimate is None else estimate.published_at
        ),
        estimated_funding_time=(
            None if estimate is None else estimate.funding_time
        ),
    )


build_derivatives_feature_vector = build_derivatives_features


__all__ = [
    "DERIVATIVES_FEATURE_NAMES",
    "DERIVATIVES_FEATURE_SET_VERSION",
    "DERIVATIVES_FEATURE_VERSION",
    "DerivativesFeatureVector",
    "DerivativesFeatures",
    "build_derivatives_feature_vector",
    "build_derivatives_features",
]
