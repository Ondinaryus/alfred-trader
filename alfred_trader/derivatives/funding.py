"""Leakage-safe point-in-time helpers for perpetual funding data.

Realized funding and published estimates are intentionally different types and
different information sets.  A realized rate becomes usable for accounting at
``funding_time``; it must never be used as though it had been a prediction.
An estimate is usable only after its own ``published_at`` timestamp.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, Iterable

from .binance import BinancePerpetualHistoricalClient
from .models import (
    BINANCE_USDTM_SOURCE,
    DERIVATIVES_DATASET_VERSION,
    FundingRateRecord,
    PublishedFundingEstimate,
    utc_datetime,
)
from .validation import (
    DerivativesValidationError,
    from_milliseconds,
    normalize_symbol,
    validate_funding_records,
    validate_published_funding_estimates,
)


def _utc_now_milliseconds() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=(now.microsecond // 1_000) * 1_000)


class BinancePublishedFundingEstimateClient:
    """Read the currently published next-funding estimate from Binance.

    Binance does not expose historical publication snapshots through this
    route.  Callers that need replayable estimate features must persist each
    returned :class:`PublishedFundingEstimate` when it is observed.
    """

    def __init__(
        self,
        client: BinancePerpetualHistoricalClient | Any | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now_milliseconds,
    ) -> None:
        self._clock = clock
        self.client = client or BinancePerpetualHistoricalClient(clock=clock)

    def fetch_published_funding_estimate(
        self, symbol: str
    ) -> PublishedFundingEstimate:
        """Map ``/fapi/v1/premiumIndex`` to an explicit published estimate."""

        normalized_symbol = normalize_symbol(symbol)
        payload = self.client._get_json(  # noqa: SLF001 - package adapter reuse
            "/fapi/v1/premiumIndex", {"symbol": normalized_symbol}
        )
        if not isinstance(payload, Mapping):
            raise DerivativesValidationError(
                "Binance returned an invalid published-funding response."
            )
        try:
            published_at = _as_of(self._clock(), "published_at")
            target = from_milliseconds(int(payload["nextFundingTime"]))
            # Binance labels the live field lastFundingRate.  Capturing that
            # field *now* against nextFundingTime is an observable estimate;
            # no row from the historical realized-funding endpoint is used.
            predicted_rate = float(payload["lastFundingRate"])
            source = str(getattr(self.client, "source", BINANCE_USDTM_SOURCE))
            version = str(
                getattr(
                    self.client, "dataset_version", DERIVATIVES_DATASET_VERSION
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise DerivativesValidationError(
                "Binance returned a malformed published-funding estimate."
            ) from exc
        if published_at > target:
            raise DerivativesValidationError(
                "Binance published-funding response targets an already elapsed event."
            )
        record = PublishedFundingEstimate(
            symbol=normalized_symbol,
            published_at=published_at,
            funding_time=target,
            predicted_funding_rate=predicted_rate,
            source=source,
            retrieved_at=published_at,
            dataset_version=version,
        )
        return validate_published_funding_estimates(
            (record,), symbol=normalized_symbol
        )[0]

    fetch_current_estimate = fetch_published_funding_estimate


def fetch_current_published_funding_estimate(
    symbol: str,
    *,
    client: BinancePerpetualHistoricalClient | Any | None = None,
    clock: Callable[[], datetime] = _utc_now_milliseconds,
) -> PublishedFundingEstimate:
    """Convenience wrapper for the public current premium-index snapshot."""

    return BinancePublishedFundingEstimateClient(client, clock=clock).fetch_current_estimate(
        symbol
    )


def _as_of(value: datetime, name: str = "as_of") -> datetime:
    try:
        return utc_datetime(value, name)
    except (AttributeError, TypeError, ValueError) as exc:
        raise DerivativesValidationError(str(exc)) from exc


def _funding_symbol(
    records: tuple[FundingRateRecord, ...], symbol: str | None
) -> str | None:
    if symbol is not None:
        return normalize_symbol(symbol)
    if not records:
        return None
    return normalize_symbol(records[0].symbol)


def _estimate_symbol(
    records: tuple[PublishedFundingEstimate, ...], symbol: str | None
) -> str | None:
    if symbol is not None:
        return normalize_symbol(symbol)
    if not records:
        return None
    return normalize_symbol(records[0].symbol)


def realized_as_of(
    records: Iterable[FundingRateRecord],
    at: datetime,
    *,
    symbol: str | None = None,
) -> tuple[FundingRateRecord, ...]:
    """Return only funding events that had actually settled by ``at``.

    The boundary is inclusive so an existing position may settle funding at
    the event timestamp.  ``retrieved_at`` is ingestion provenance; it is not
    substituted for the exchange event time during a historical replay.
    """

    cutoff = _as_of(at)
    values = tuple(records)
    if any(not isinstance(item, FundingRateRecord) for item in values):
        raise DerivativesValidationError(
            "realized_as_of accepts realized FundingRateRecord values only."
        )
    normalized_symbol = _funding_symbol(values, symbol)
    if normalized_symbol is None:
        return ()
    validated = validate_funding_records(
        values,
        symbol=normalized_symbol,
        expected_interval=None,
        reject_inversions=False,
    )
    return tuple(item for item in validated if item.funding_time <= cutoff)


def latest_realized_as_of(
    records: Iterable[FundingRateRecord],
    at: datetime,
    *,
    symbol: str | None = None,
) -> FundingRateRecord | None:
    """Return the latest settled event known at ``at`` without future leakage."""

    eligible = realized_as_of(records, at, symbol=symbol)
    return eligible[-1] if eligible else None


def realized_funding_for_event_as_of(
    records: Iterable[FundingRateRecord],
    funding_time: datetime,
    at: datetime,
    *,
    symbol: str | None = None,
) -> FundingRateRecord | None:
    """Return one realized event only once the replay has reached that event."""

    target = _as_of(funding_time, "funding_time")
    return next(
        (
            item
            for item in realized_as_of(records, at, symbol=symbol)
            if item.funding_time == target
        ),
        None,
    )


def published_estimates_as_of(
    estimates: Iterable[PublishedFundingEstimate],
    at: datetime,
    *,
    target: datetime | None = None,
    symbol: str | None = None,
) -> tuple[PublishedFundingEstimate, ...]:
    """Return estimates whose publication timestamp is no later than ``at``.

    ``target`` filters the funding event being predicted.  Future targets are
    valid here: the information is the already-published estimate, not the
    future realized rate.
    """

    cutoff = _as_of(at)
    target_time = None if target is None else _as_of(target, "target funding_time")
    values = tuple(estimates)
    if any(not isinstance(item, PublishedFundingEstimate) for item in values):
        raise DerivativesValidationError(
            "Published funding helpers accept PublishedFundingEstimate values only; "
            "a realized rate cannot be relabeled as a prediction."
        )
    normalized_symbol = _estimate_symbol(values, symbol)
    if normalized_symbol is None:
        return ()
    validated = validate_published_funding_estimates(values, symbol=normalized_symbol)
    return tuple(
        item
        for item in validated
        if item.published_at <= cutoff
        and (target_time is None or item.funding_time == target_time)
    )


def published_estimate_as_of(
    estimates: Iterable[PublishedFundingEstimate],
    at: datetime,
    target: datetime | None = None,
    *,
    symbol: str | None = None,
) -> PublishedFundingEstimate | None:
    """Return the latest publication available at ``at``.

    When ``target`` is supplied, only publications predicting that exact event
    compete.  Without a target this returns the most recently published item;
    use :func:`next_published_estimate_as_of` for an upcoming-event feature.
    """

    eligible = published_estimates_as_of(
        estimates, at, target=target, symbol=symbol
    )
    return max(eligible, key=lambda item: (item.published_at, item.funding_time), default=None)


def next_published_estimate_as_of(
    estimates: Iterable[PublishedFundingEstimate],
    at: datetime,
    *,
    symbol: str | None = None,
) -> PublishedFundingEstimate | None:
    """Return the latest available publication for the nearest unelapsed event."""

    cutoff = _as_of(at)
    eligible = tuple(
        item
        for item in published_estimates_as_of(estimates, cutoff, symbol=symbol)
        if item.funding_time >= cutoff
    )
    if not eligible:
        return None
    target = min(item.funding_time for item in eligible)
    return max(
        (item for item in eligible if item.funding_time == target),
        key=lambda item: item.published_at,
    )


known_realized_funding_as_of = realized_as_of
latest_realized_funding_as_of = latest_realized_as_of


__all__ = [
    "BinancePublishedFundingEstimateClient",
    "fetch_current_published_funding_estimate",
    "known_realized_funding_as_of",
    "latest_realized_as_of",
    "latest_realized_funding_as_of",
    "next_published_estimate_as_of",
    "published_estimate_as_of",
    "published_estimates_as_of",
    "realized_as_of",
    "realized_funding_for_event_as_of",
]
