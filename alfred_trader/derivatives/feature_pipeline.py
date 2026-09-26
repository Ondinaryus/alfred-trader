"""Incremental and deterministic Phase 4C derivatives feature generation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable

from .feature_store import (
    DerivativesFeatureRow,
    SQLiteDerivativesFeatureStore,
    feature_dataset_fingerprint,
    replay_feature_rows,
)
from .operations import ArchiveOperationsStore, FeatureProgress, utc_now
from .raw_archive import ParquetRawArchive, RawArchiveEvent, RawArchiveManifest
from .snapshot import DERIVATIVES_FEATURE_VERSION, DerivativesSnapshot


SnapshotBuilder = Callable[
    [RawArchiveManifest, tuple[RawArchiveEvent, ...]], Iterable[DerivativesSnapshot]
]


@dataclass(frozen=True)
class FeatureGenerationResult:
    symbol: str
    feature_version: str
    manifests_processed: int
    rows_considered: int
    rows_inserted: int
    last_raw_input: str | None
    last_derived_timestamp: datetime | None
    dataset_fingerprint: str


class IncrementalDerivativesFeaturePipeline:
    """Resume-safe raw-to-feature orchestration.

    The caller supplies the versioned formula callback.  Progress is committed
    only after all rows derived from a raw manifest are durably stored.  The
    frozen ``derivatives-features-v1`` contract is validated, never modified.
    """

    def __init__(
        self,
        *,
        raw_archive: ParquetRawArchive,
        feature_store: SQLiteDerivativesFeatureStore,
        operations: ArchiveOperationsStore,
        feature_version: str = DERIVATIVES_FEATURE_VERSION,
        clock=utc_now,
    ) -> None:
        if feature_version != DERIVATIVES_FEATURE_VERSION:
            raise ValueError(
                "A formula change requires a new declared feature contract; "
                "derivatives-features-v1 is immutable."
            )
        self.raw_archive = raw_archive
        self.feature_store = feature_store
        self.operations = operations
        self.feature_version = feature_version
        self.clock = clock

    def generate(self, symbol: str, builder: SnapshotBuilder) -> FeatureGenerationResult:
        normalized = symbol.upper()
        self.raw_archive.ensure_event_index()
        all_manifests = tuple(sorted(
            self.raw_archive.manifests(symbol=normalized),
            key=lambda value: (value.requested_start, value.created_at, value.dataset_id),
        ))
        progress = self.operations.feature_progress(normalized, self.feature_version)
        identities = {value.dataset_id: value for value in all_manifests}
        if progress and progress.last_raw_input and progress.last_raw_input not in identities:
            raise ValueError("Feature cursor references a raw manifest that no longer exists.")
        processed_inputs = dict(
            self.operations.processed_feature_inputs(normalized, self.feature_version)
        )
        missing_inputs = sorted(set(processed_inputs).difference(identities))
        if missing_inputs:
            raise ValueError(
                "Feature input ledger references raw manifests that no longer exist: "
                + ", ".join(missing_inputs)
            )
        for dataset_id, fingerprint in processed_inputs.items():
            if identities[dataset_id].fingerprint != fingerprint:
                raise ValueError(
                    "Feature input ledger conflicts with immutable raw evidence."
                )
        # Do not infer processed inputs from the old positional cursor.  On a
        # database created before the input ledger existed, replaying all raw
        # manifests is safe because the feature store is immutable/idempotent;
        # treating every manifest before the cursor as processed would skip a
        # late historical backfill forever.
        manifests = tuple(
            value for value in all_manifests if value.dataset_id not in processed_inputs
        )
        considered = inserted = processed = 0
        last_raw = None if progress is None else progress.last_raw_input
        last_timestamp = None if progress is None else progress.last_derived_timestamp
        for manifest in manifests:
            snapshots = tuple(sorted(
                builder(
                    manifest,
                    self.raw_archive.canonical_events_for_manifest(manifest),
                ),
                key=lambda value: value.timestamp,
            ))
            rows = tuple(DerivativesFeatureRow.from_snapshot(value) for value in snapshots)
            if any(row.symbol != normalized for row in rows):
                raise ValueError("Feature builder returned a different symbol.")
            considered += len(rows)
            for row in rows:
                inserted += int(self.feature_store.save(row))
                last_timestamp = max(last_timestamp or row.timestamp, row.timestamp)
            processed_inputs[manifest.dataset_id] = manifest.fingerprint
            # Preserve a canonical high-water marker for operators even when
            # the newly processed input is a backfill that sorts earlier.
            last_raw = next(
                value.dataset_id
                for value in reversed(all_manifests)
                if value.dataset_id in processed_inputs
            )
            processed += 1
            fingerprint = self.feature_store.fingerprint(
                symbol=normalized, feature_version=self.feature_version
            )
            self.operations.commit_feature_input(
                FeatureProgress(
                    symbol=normalized, feature_version=self.feature_version,
                    last_raw_input=last_raw, last_derived_timestamp=last_timestamp,
                    updated_at=self.clock(), dataset_fingerprint=fingerprint,
                ),
                raw_input=manifest.dataset_id,
                raw_fingerprint=manifest.fingerprint,
            )
        fingerprint = self.feature_store.fingerprint(
            symbol=normalized, feature_version=self.feature_version
        )
        return FeatureGenerationResult(
            normalized, self.feature_version, processed, considered, inserted,
            last_raw, last_timestamp, fingerprint,
        )


def deterministic_feature_rebuild(
    *,
    raw_archive: ParquetRawArchive,
    destination: SQLiteDerivativesFeatureStore,
    symbol: str,
    builder: SnapshotBuilder,
    feature_version: str = DERIVATIVES_FEATURE_VERSION,
) -> FeatureGenerationResult:
    """Rebuild an empty feature store from canonical raw-manifest order."""

    if feature_version != DERIVATIVES_FEATURE_VERSION:
        raise ValueError("The frozen v1 rebuild only accepts derivatives-features-v1.")
    normalized = symbol.upper()
    raw_archive.ensure_event_index()
    if destination.rows(symbol=normalized, feature_version=feature_version):
        raise ValueError("Deterministic rebuild destination must be empty for the symbol.")
    rows: list[DerivativesFeatureRow] = []
    manifests = tuple(sorted(
        raw_archive.manifests(symbol=normalized),
        key=lambda value: (value.requested_start, value.created_at, value.dataset_id),
    ))
    last_raw: str | None = None
    for manifest in manifests:
        events = raw_archive.canonical_events_for_manifest(manifest)
        rows.extend(DerivativesFeatureRow.from_snapshot(value) for value in builder(manifest, events))
        last_raw = manifest.dataset_id
    ordered = replay_feature_rows(rows)
    for row in ordered:
        destination.save(row)
    last_timestamp = max((row.timestamp for row in ordered), default=None)
    return FeatureGenerationResult(
        symbol=normalized, feature_version=feature_version,
        manifests_processed=len(manifests), rows_considered=len(rows),
        rows_inserted=len(ordered), last_raw_input=last_raw,
        last_derived_timestamp=last_timestamp,
        dataset_fingerprint=feature_dataset_fingerprint(ordered),
    )


__all__ = [
    "FeatureGenerationResult", "IncrementalDerivativesFeaturePipeline",
    "SnapshotBuilder", "deterministic_feature_rebuild",
]
