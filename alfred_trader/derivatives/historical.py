"""Versioned historical-data service for public perpetual-market research.

The service deliberately caches *complete, exact request ranges* rather than
merging mutable rows into a latest-value table.  That makes every research
input addressable by an immutable metadata record and SHA-256 fingerprint.
Spot candles never enter this service.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol, Sequence, TypeVar, cast

from .binance import BinancePerpetualHistoricalClient
from .models import (
    BINANCE_USDTM_SOURCE,
    DERIVATIVES_DATASET_VERSION,
    DatasetKind,
    DatasetMetadata,
    FundingRateRecord,
    IndexPriceCandle,
    MarkPriceCandle,
    PerpetualCandle,
    VersionedDataset,
    make_dataset_metadata,
    records_fingerprint,
    utc_datetime,
)
from .storage import SQLiteDerivativesStore
from .validation import (
    DerivativesValidationError,
    normalize_range,
    normalize_symbol,
    timeframe_delta,
    validate_funding_records,
    validate_index_price_candles,
    validate_mark_price_candles,
    validate_perpetual_candles,
)


def _utc_now_milliseconds() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=(now.microsecond // 1_000) * 1_000)


class DerivativesHistoricalClient(Protocol):
    """Read-only adapter required by :class:`DerivativesHistoricalDataService`."""

    source: str
    dataset_version: str

    def fetch_perpetual_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[PerpetualCandle, ...]: ...

    def fetch_mark_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[MarkPriceCandle, ...]: ...

    def fetch_index_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[IndexPriceCandle, ...]: ...

    def fetch_funding_rates(
        self, symbol: str, start: datetime, end: datetime
    ) -> tuple[FundingRateRecord, ...]: ...


@dataclass(frozen=True)
class DerivativesHistoricalBundle:
    """One coherent exact-range view of perpetual research data.

    ``datasets`` contains metadata in the same stable order as the data fields:
    perpetual candles, mark-price candles, index-price candles, then funding.
    """

    perpetual_candles: tuple[PerpetualCandle, ...]
    mark_price_candles: tuple[MarkPriceCandle, ...]
    index_price_candles: tuple[IndexPriceCandle, ...]
    funding_rates: tuple[FundingRateRecord, ...]
    datasets: tuple[DatasetMetadata, ...]

    def __post_init__(self) -> None:
        expected = (
            DatasetKind.PERPETUAL_CANDLES,
            DatasetKind.MARK_PRICE_CANDLES,
            DatasetKind.INDEX_PRICE_CANDLES,
            DatasetKind.FUNDING_RATES,
        )
        observed = tuple(item.kind for item in self.datasets)
        if observed != expected:
            raise ValueError("Derivatives bundle metadata is incomplete or out of order.")
        counts = (
            len(self.perpetual_candles),
            len(self.mark_price_candles),
            len(self.index_price_candles),
            len(self.funding_rates),
        )
        if counts != tuple(item.row_count for item in self.datasets):
            raise ValueError("Derivatives bundle metadata row counts do not match its data.")

    @property
    def dataset_metadata(self) -> tuple[DatasetMetadata, ...]:
        """Compatibility spelling for callers that prefer an explicit name."""

        return self.datasets


R = TypeVar("R")


class DerivativesHistoricalDataService:
    """Fetch and persist immutable, exact-range derivatives datasets."""

    def __init__(
        self,
        store: SQLiteDerivativesStore | str | Path,
        client: DerivativesHistoricalClient | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now_milliseconds,
    ) -> None:
        self.store = (
            store if isinstance(store, SQLiteDerivativesStore) else SQLiteDerivativesStore(store)
        )
        self._clock = clock
        # Supplying the millisecond clock also keeps the adapter's retrieved_at
        # values compatible with the package-wide timestamp contract.
        self.client: DerivativesHistoricalClient = client or BinancePerpetualHistoricalClient(
            clock=clock
        )
        source = str(getattr(self.client, "source", "")).strip()
        if not source:
            raise ValueError("A derivatives historical client must declare a source.")
        version = str(
            getattr(self.client, "dataset_version", DERIVATIVES_DATASET_VERSION)
        ).strip()
        if not version:
            raise ValueError("A derivatives historical client must declare a dataset version.")
        self.source = source
        self.dataset_version = version

    def get_bundle(
        self,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> DerivativesHistoricalBundle:
        """Return the four validated datasets needed for perpetual research."""

        normalized_symbol, normalized_start, normalized_end = self._request(
            symbol, timeframe, start, end
        )
        perpetual = self.get_perpetual_candle_dataset(
            normalized_symbol, timeframe, normalized_start, normalized_end
        )
        marks = self.get_mark_price_candle_dataset(
            normalized_symbol, timeframe, normalized_start, normalized_end
        )
        indexes = self.get_index_price_candle_dataset(
            normalized_symbol, timeframe, normalized_start, normalized_end
        )
        funding = self.get_funding_rate_dataset(
            normalized_symbol, normalized_start, normalized_end
        )
        return DerivativesHistoricalBundle(
            perpetual_candles=cast(tuple[PerpetualCandle, ...], perpetual.records),
            mark_price_candles=cast(tuple[MarkPriceCandle, ...], marks.records),
            index_price_candles=cast(tuple[IndexPriceCandle, ...], indexes.records),
            funding_rates=cast(tuple[FundingRateRecord, ...], funding.records),
            datasets=(
                perpetual.metadata,
                marks.metadata,
                indexes.metadata,
                funding.metadata,
            ),
        )

    load = get_bundle

    def get_perpetual_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[PerpetualCandle, ...]:
        return cast(
            tuple[PerpetualCandle, ...],
            self.get_perpetual_candle_dataset(symbol, timeframe, start, end).records,
        )

    get_candles = get_perpetual_candles

    def get_mark_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[MarkPriceCandle, ...]:
        return cast(
            tuple[MarkPriceCandle, ...],
            self.get_mark_price_candle_dataset(symbol, timeframe, start, end).records,
        )

    def get_index_price_candles(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[IndexPriceCandle, ...]:
        return cast(
            tuple[IndexPriceCandle, ...],
            self.get_index_price_candle_dataset(symbol, timeframe, start, end).records,
        )

    def get_funding_rates(
        self, symbol: str, start: datetime, end: datetime
    ) -> tuple[FundingRateRecord, ...]:
        return cast(
            tuple[FundingRateRecord, ...],
            self.get_funding_rate_dataset(symbol, start, end).records,
        )

    def get_perpetual_candle_dataset(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> VersionedDataset[PerpetualCandle]:
        normalized_symbol, normalized_start, normalized_end = self._request(
            symbol, timeframe, start, end
        )

        def fetch() -> tuple[PerpetualCandle, ...]:
            records = self.client.fetch_perpetual_candles(
                normalized_symbol, timeframe, normalized_start, normalized_end
            )
            return validate_perpetual_candles(
                records,
                symbol=normalized_symbol,
                timeframe=timeframe,
                start=normalized_start,
                end=normalized_end,
                reject_inversions=True,
            )

        return cast(
            VersionedDataset[PerpetualCandle],
            self._get_or_fetch(
                DatasetKind.PERPETUAL_CANDLES,
                normalized_symbol,
                timeframe,
                normalized_start,
                normalized_end,
                fetch,
            ),
        )

    def get_mark_price_candle_dataset(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> VersionedDataset[MarkPriceCandle]:
        normalized_symbol, normalized_start, normalized_end = self._request(
            symbol, timeframe, start, end
        )

        def fetch() -> tuple[MarkPriceCandle, ...]:
            records = self.client.fetch_mark_price_candles(
                normalized_symbol, timeframe, normalized_start, normalized_end
            )
            return validate_mark_price_candles(
                records,
                symbol=normalized_symbol,
                timeframe=timeframe,
                start=normalized_start,
                end=normalized_end,
                reject_inversions=True,
            )

        return cast(
            VersionedDataset[MarkPriceCandle],
            self._get_or_fetch(
                DatasetKind.MARK_PRICE_CANDLES,
                normalized_symbol,
                timeframe,
                normalized_start,
                normalized_end,
                fetch,
            ),
        )

    def get_index_price_candle_dataset(
        self, symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> VersionedDataset[IndexPriceCandle]:
        normalized_symbol, normalized_start, normalized_end = self._request(
            symbol, timeframe, start, end
        )

        def fetch() -> tuple[IndexPriceCandle, ...]:
            records = self.client.fetch_index_price_candles(
                normalized_symbol, timeframe, normalized_start, normalized_end
            )
            return validate_index_price_candles(
                records,
                symbol=normalized_symbol,
                timeframe=timeframe,
                start=normalized_start,
                end=normalized_end,
                reject_inversions=True,
            )

        return cast(
            VersionedDataset[IndexPriceCandle],
            self._get_or_fetch(
                DatasetKind.INDEX_PRICE_CANDLES,
                normalized_symbol,
                timeframe,
                normalized_start,
                normalized_end,
                fetch,
            ),
        )

    def get_funding_rate_dataset(
        self, symbol: str, start: datetime, end: datetime
    ) -> VersionedDataset[FundingRateRecord]:
        normalized_symbol = normalize_symbol(symbol)
        normalized_start, normalized_end = normalize_range(start, end)

        def fetch() -> tuple[FundingRateRecord, ...]:
            records = self.client.fetch_funding_rates(
                normalized_symbol, normalized_start, normalized_end
            )
            return validate_funding_records(
                records,
                symbol=normalized_symbol,
                start=normalized_start,
                end=normalized_end,
                expected_interval=None,
                reject_inversions=True,
            )

        return cast(
            VersionedDataset[FundingRateRecord],
            self._get_or_fetch(
                DatasetKind.FUNDING_RATES,
                normalized_symbol,
                None,
                normalized_start,
                normalized_end,
                fetch,
            ),
        )

    # Common singular/plural spellings used by research scripts.
    get_perpetual_dataset = get_perpetual_candle_dataset
    get_mark_price_dataset = get_mark_price_candle_dataset
    get_index_price_dataset = get_index_price_candle_dataset
    get_funding_dataset = get_funding_rate_dataset

    def _get_or_fetch(
        self,
        kind: DatasetKind,
        symbol: str,
        timeframe: str | None,
        start: datetime,
        end: datetime,
        fetch: Callable[[], Sequence[R]],
    ) -> VersionedDataset[R]:
        cached = self.store.find_exact(
            kind=kind,
            source=self.source,
            symbol=symbol,
            timeframe=timeframe,
            start_time=start,
            end_time=end,
            dataset_version=self.dataset_version,
        )
        if cached is not None:
            return cast(VersionedDataset[R], cached)

        records = tuple(fetch())
        retrieved_at = self._retrieved_at()
        fingerprint = records_fingerprint(records)
        dataset_id = self._dataset_id(
            kind=kind,
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
            fingerprint=fingerprint,
        )
        metadata = make_dataset_metadata(
            dataset_id=dataset_id,
            dataset_version=self.dataset_version,
            kind=kind,
            source=self.source,
            symbol=symbol,
            timeframe=timeframe,
            start_time=start,
            end_time=end,
            retrieved_at=retrieved_at,
            records=records,
        )
        dataset = VersionedDataset(metadata=metadata, records=records)
        self.store.save_dataset(dataset)
        return dataset

    def _retrieved_at(self) -> datetime:
        try:
            value = utc_datetime(self._clock(), "retrieved_at")
        except (AttributeError, TypeError, ValueError) as exc:
            raise DerivativesValidationError(
                "The historical-data clock must return a millisecond-precision UTC datetime."
            ) from exc
        return value

    def _dataset_id(
        self,
        *,
        kind: DatasetKind,
        symbol: str,
        timeframe: str | None,
        start: datetime,
        end: datetime,
        fingerprint: str,
    ) -> str:
        identity = {
            "kind": kind.value,
            "source": self.source,
            "symbol": symbol,
            "timeframe": timeframe,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "dataset_version": self.dataset_version,
            "fingerprint": fingerprint,
        }
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return f"derivatives-{kind.value.lower()}-{digest[:32]}"

    @staticmethod
    def _request(
        symbol: str, timeframe: str, start: datetime, end: datetime
    ) -> tuple[str, datetime, datetime]:
        normalized_symbol = normalize_symbol(symbol)
        timeframe_delta(timeframe)
        normalized_start, normalized_end = normalize_range(start, end)
        return normalized_symbol, normalized_start, normalized_end


HistoricalDerivativesDataService = DerivativesHistoricalDataService
DerivativesDataService = DerivativesHistoricalDataService


__all__ = [
    "DerivativesDataService",
    "DerivativesHistoricalBundle",
    "DerivativesHistoricalClient",
    "DerivativesHistoricalDataService",
    "HistoricalDerivativesDataService",
]
