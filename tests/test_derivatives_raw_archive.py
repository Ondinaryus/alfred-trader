from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.models import MarketType
from alfred_trader.derivatives.raw_archive import (
    RAW_ARCHIVE_SCHEMA_VERSION,
    RAW_EVENT_INDEX_POLICY_KEY,
    RAW_EVENT_INDEX_POLICY_VERSION,
    ParquetRawArchive,
    RawArchiveEvent,
    RawStream,
    raw_events_fingerprint,
)
from alfred_trader.derivatives.validation import DatasetConflictError


UTC = timezone.utc
T0 = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)


def _event(*, sequence: int = 1, seconds: int = 0) -> RawArchiveEvent:
    event_time = T0 + timedelta(seconds=seconds)
    received = event_time + timedelta(milliseconds=20)
    return RawArchiveEvent(
        source="BINANCE_USDTM_PUBLIC",
        symbol="BTCUSDT",
        market_type=MarketType.PERPETUAL,
        stream=RawStream.AGGREGATE_TRADE,
        event_time=event_time,
        received_time=received,
        stored_time=received,
        point_in_time_available_at=received,
        sequence=sequence,
        payload={"a": sequence, "p": "64000", "q": "0.1", "m": False},
    )


def test_raw_archive_parquet_round_trip_and_fingerprint(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    events = (_event(), _event(sequence=2, seconds=1))
    manifest = archive.write(
        dataset_id="raw-btc-1",
        events=events,
        requested_start=T0,
        requested_end=T0 + timedelta(minutes=1),
    )

    assert manifest.schema_version == RAW_ARCHIVE_SCHEMA_VERSION
    assert manifest.fingerprint == raw_events_fingerprint(events)
    assert archive.replay(manifest) == events
    assert (archive.root / manifest.relative_path).is_file()  # type: ignore[arg-type]


def test_raw_archive_write_is_idempotent_but_conflict_is_rejected(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    parameters = dict(
        dataset_id="raw-btc-1",
        requested_start=T0,
        requested_end=T0 + timedelta(minutes=1),
    )
    archive.write(events=(_event(),), **parameters)
    replay = archive.write(events=(_event(),), **parameters)
    assert replay.idempotent_replay
    with pytest.raises(DatasetConflictError):
        archive.write(events=(_event(sequence=2),), **parameters)


def test_raw_archive_rejects_out_of_order_events(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    with pytest.raises(ValueError, match="chronologically"):
        archive.write(
            dataset_id="out-of-order",
            events=(_event(sequence=2, seconds=1), _event(sequence=1)),
            requested_start=T0,
            requested_end=T0 + timedelta(minutes=1),
        )


def test_unavailable_history_is_metadata_not_zero(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.record_unavailable(
        dataset_id="liq-before-archive",
        symbol="ETHUSDT",
        stream=RawStream.FORCE_ORDER,
        requested_start=T0 - timedelta(days=7),
        requested_end=T0 - timedelta(days=6),
        reason="SOURCE_RETENTION_LIMIT",
        quality_status=DataQualityStatus.SOURCE_LIMITED,
    )
    assert manifest.row_count == 0
    assert manifest.relative_path is None
    assert manifest.historical_coverage_reason == "SOURCE_RETENTION_LIMIT"
    assert archive.replay(manifest) == ()


def test_raw_archive_health_tracks_gaps_reconnects_and_size(tmp_path) -> None:
    archive = ParquetRawArchive(
        tmp_path / "raw", maximum_bytes_warning=1, clock=lambda: T0
    )
    archive.write(
        dataset_id="health-1",
        events=(_event(),),
        requested_start=T0,
        requested_end=T0 + timedelta(minutes=1),
        gap_count=2,
        reconnect_count=1,
        resync_count=1,
        late_event_count=3,
    )
    health = archive.health(symbol="BTCUSDT", stream=RawStream.AGGREGATE_TRADE)
    assert health.row_count == 1
    assert health.gap_count == 2
    assert health.reconnect_count == 1
    assert health.resync_count == 1
    assert health.late_event_count == 3
    assert health.bytes_retained > 0
    assert health.size_warning


def test_raw_archive_never_silently_deletes_when_size_warning_fires(tmp_path) -> None:
    archive = ParquetRawArchive(
        tmp_path / "raw", maximum_bytes_warning=1, clock=lambda: T0
    )
    manifest = archive.write(
        dataset_id="keep-me",
        events=(_event(),),
        requested_start=T0,
        requested_end=T0 + timedelta(minutes=1),
    )
    path = archive.root / manifest.relative_path  # type: ignore[arg-type]
    assert archive.health().size_warning
    assert path.exists()


def test_raw_archive_detects_parquet_tampering(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    manifest = archive.write(
        dataset_id="tamper",
        events=(_event(),),
        requested_start=T0,
        requested_end=T0 + timedelta(minutes=1),
    )
    path = archive.root / manifest.relative_path  # type: ignore[arg-type]
    path.write_bytes(b"not parquet")
    with pytest.raises(Exception):
        archive.replay(manifest)


def test_archive_start_is_permanent_across_reopen(tmp_path) -> None:
    root = tmp_path / "raw"
    first = ParquetRawArchive(root, clock=lambda: T0)
    later = ParquetRawArchive(root, clock=lambda: T0 + timedelta(days=1))
    assert later.archive_start == first.archive_start == T0
    with sqlite3.connect(first.manifest_db) as connection:
        value = connection.execute(
            "SELECT value FROM raw_archive_metadata WHERE key = ?",
            ("ALFRED_DERIVATIVES_ARCHIVE_START",),
        ).fetchone()
    assert value is not None


def test_raw_archive_connection_context_closes_handle(tmp_path, monkeypatch) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    connection = sqlite3.connect(archive.manifest_db)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(archive, "_connect", lambda: connection)

    assert archive.manifests() == ()

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def _venue_event(*, sequence: int, seconds: int, price: str = "64000") -> RawArchiveEvent:
    event = _event(sequence=sequence, seconds=seconds)
    return replace(event, payload={
        "a": sequence,
        "p": price,
        "q": "0.1",
        "f": sequence * 10,
        "l": sequence * 10,
        "T": int(event.event_time.timestamp() * 1_000),
        "m": False,
    })


def test_canonical_event_index_deduplicates_overlapping_immutable_parts(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    first_events = (
        _venue_event(sequence=41, seconds=1),
        _venue_event(sequence=42, seconds=2),
    )
    duplicate = replace(
        first_events[1],
        received_time=first_events[1].received_time + timedelta(seconds=5),
        stored_time=first_events[1].stored_time + timedelta(seconds=5),
        point_in_time_available_at=(
            first_events[1].point_in_time_available_at + timedelta(seconds=5)
        ),
        payload={"stream": "btcusdt@aggTrade", "data": {
            "e": "aggTrade", "E": int(T0.timestamp() * 1_000), "s": "BTCUSDT",
            **dict(first_events[1].payload), "p": "64000.0000", "q": "0.1000",
        }},
    )
    first = archive.write(
        dataset_id="overlap-a", events=first_events,
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    second = archive.write(
        dataset_id="overlap-b",
        events=(duplicate, _venue_event(sequence=43, seconds=3)),
        requested_start=T0 + timedelta(seconds=2),
        requested_end=T0 + timedelta(minutes=1),
    )
    before = {
        manifest.dataset_id: (archive.root / manifest.relative_path).read_bytes()
        for manifest in (first, second)
        if manifest.relative_path is not None
    }

    build = archive.ensure_event_index()

    assert build.manifests_scanned == 2
    assert build.events_scanned == 4
    assert build.unique_events == 3
    assert build.duplicate_events == 1
    assert archive.unique_event_count(
        "BTCUSDT", RawStream.AGGREGATE_TRADE
    ) == 3
    assert archive.known_sequences(
        "BTCUSDT", RawStream.AGGREGATE_TRADE, T0, T0 + timedelta(minutes=1)
    ) == frozenset({41, 42, 43})
    assert [event.sequence for event in archive.canonical_events_for_manifest(first)] == [41, 42]
    assert [event.sequence for event in archive.canonical_events_for_manifest(second)] == [43]
    assert archive.health(
        symbol="BTCUSDT", stream=RawStream.AGGREGATE_TRADE
    ).row_count == 3
    stats = archive.event_index_stats("BTCUSDT", RawStream.AGGREGATE_TRADE)
    assert (stats.count, stats.min_sequence, stats.max_sequence) == (3, 41, 43)
    assert stats.min_event_time == T0 + timedelta(seconds=1)
    assert stats.max_event_time == T0 + timedelta(seconds=3)
    assert archive.ensure_event_index().manifests_scanned == 0
    assert archive.ensure_event_index(rebuild=True).unique_events == 3
    assert {
        manifest.dataset_id: (archive.root / manifest.relative_path).read_bytes()
        for manifest in (first, second)
        if manifest.relative_path is not None
    } == before

    reopened = ParquetRawArchive(archive.root, clock=lambda: T0 + timedelta(days=1))
    assert reopened.unique_event_count("BTCUSDT", RawStream.AGGREGATE_TRADE) == 3


def test_canonical_event_index_persists_semantic_identity_conflicts(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    archive.write(
        dataset_id="conflict-a", events=(_venue_event(sequence=99, seconds=1),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    archive.write(
        dataset_id="conflict-b",
        events=(_venue_event(sequence=99, seconds=1, price="64000.00000002"),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )

    with pytest.raises(DatasetConflictError, match="different content"):
        archive.ensure_event_index()

    with sqlite3.connect(archive.manifest_db) as connection:
        conflict = connection.execute(
            "SELECT event_identity, canonical_dataset_id, conflicting_dataset_id "
            "FROM raw_event_index_conflicts"
        ).fetchone()
        indexed = connection.execute(
            "SELECT COUNT(*) FROM raw_event_index_manifests"
        ).fetchone()
    assert conflict == ("sequence:99", "conflict-a", "conflict-b")
    assert indexed == (1,)

    # Rebuild removes obsolete derived conflict rows, then independently
    # rediscovers this genuine current-policy source disagreement.
    with pytest.raises(DatasetConflictError, match="different content"):
        archive.ensure_event_index(rebuild=True)
    with sqlite3.connect(archive.manifest_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM raw_event_index_conflicts"
        ).fetchone() == (1,)


def test_legacy_rest_float_artifact_matches_websocket_decimal(tmp_path) -> None:
    archive = ParquetRawArchive(tmp_path / "raw", clock=lambda: T0)
    rest = _venue_event(
        sequence=777, seconds=1, price="84313.800000000003"
    )
    rest = replace(rest, payload={**dict(rest.payload), "q": "0.10000000000000001"})
    websocket = replace(
        rest,
        received_time=rest.received_time + timedelta(seconds=1),
        stored_time=rest.stored_time + timedelta(seconds=1),
        point_in_time_available_at=rest.point_in_time_available_at + timedelta(seconds=1),
        payload={
            "stream": "btcusdt@aggTrade",
            "data": {**dict(rest.payload), "p": "84313.80", "q": "0.10"},
        },
    )
    archive.write(
        dataset_id="float-rest", events=(rest,),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    archive.write(
        dataset_id="float-websocket", events=(websocket,),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )

    build = archive.ensure_event_index()

    assert build.policy_version == RAW_EVENT_INDEX_POLICY_VERSION
    assert build.unique_events == 1
    assert build.duplicate_events == 1
    assert build.conflicts == 0


def test_event_index_policy_migration_rebuilds_only_derived_state(tmp_path) -> None:
    root = tmp_path / "raw"
    archive = ParquetRawArchive(root, clock=lambda: T0)
    manifest = archive.write(
        dataset_id="policy-source", events=(_venue_event(sequence=8, seconds=1),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    assert archive.ensure_event_index().unique_events == 1
    part = archive.root / str(manifest.relative_path)
    immutable_bytes = part.read_bytes()
    with sqlite3.connect(archive.manifest_db) as connection:
        connection.execute(
            "UPDATE raw_archive_metadata SET value=? WHERE key=?",
            ("raw-event-index-policy-v1-exact-decimal", RAW_EVENT_INDEX_POLICY_KEY),
        )
        connection.execute(
            """
            INSERT INTO raw_event_index_conflicts VALUES (
                'obsolete-conflict', 'BTCUSDT', 'AGGREGATE_TRADE', 'sequence:8',
                'policy-source', 'phase4b-public-raw-v1', 'old-a',
                'overlap', 'phase4b-public-raw-v1', 'old-b', 0
            )
            """
        )

    reopened = ParquetRawArchive(root, clock=lambda: T0 + timedelta(seconds=1))
    with sqlite3.connect(reopened.manifest_db) as connection:
        policy = connection.execute(
            "SELECT value FROM raw_archive_metadata WHERE key=?",
            (RAW_EVENT_INDEX_POLICY_KEY,),
        ).fetchone()
        derived_counts = tuple(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "raw_event_index", "raw_event_index_manifests",
                "raw_event_index_conflicts",
            )
        )
        migration = connection.execute(
            """
            SELECT previous_policy_version, current_policy_version, reason
            FROM raw_event_index_policy_migrations ORDER BY migration_id DESC LIMIT 1
            """
        ).fetchone()
    assert policy == (RAW_EVENT_INDEX_POLICY_VERSION,)
    assert derived_counts == (0, 0, 0)
    assert migration == (
        "raw-event-index-policy-v1-exact-decimal",
        RAW_EVENT_INDEX_POLICY_VERSION,
        "CANONICAL_EVENT_SEMANTICS_CHANGED_REBUILD_REQUIRED",
    )

    rebuilt = reopened.ensure_event_index(rebuild=True)
    assert rebuilt.unique_events == 1
    assert rebuilt.conflicts == 0
    assert part.read_bytes() == immutable_bytes


def test_concurrent_rebuilders_recheck_manifest_ledger_under_write_lock(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path / "raw"
    seed = ParquetRawArchive(root, clock=lambda: T0)
    seed.write(
        dataset_id="concurrent-a", events=(_venue_event(sequence=1, seconds=1),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    seed.write(
        dataset_id="concurrent-b", events=(_venue_event(sequence=2, seconds=2),),
        requested_start=T0, requested_end=T0 + timedelta(minutes=1),
    )
    first = ParquetRawArchive(root, clock=lambda: T0)
    second = ParquetRawArchive(root, clock=lambda: T0)
    barrier = threading.Barrier(2, timeout=5)
    first_replay = first.replay
    second_replay = second.replay

    def synchronized(replay):
        def value(manifest):
            events = replay(manifest)
            barrier.wait()
            return events
        return value

    monkeypatch.setattr(first, "replay", synchronized(first_replay))
    monkeypatch.setattr(second, "replay", synchronized(second_replay))
    # Exercise the per-manifest transaction independently of the outer logical
    # guard so this test deterministically recreates the original stale-ledger
    # race between two processes.
    monkeypatch.setattr(first, "_event_index_build_guard", lambda: nullcontext())
    monkeypatch.setattr(second, "_event_index_build_guard", lambda: nullcontext())

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(
            lambda archive: archive.ensure_event_index(rebuild=True),
            (first, second),
        ))

    assert all(result.unique_events == 2 for result in results)
    with sqlite3.connect(seed.manifest_db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM raw_event_index_manifests"
        ).fetchone() == (2,)
        assert connection.execute(
            "SELECT COUNT(*) FROM raw_event_index"
        ).fetchone() == (2,)
