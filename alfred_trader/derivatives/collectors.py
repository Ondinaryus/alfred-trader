"""Manual, bounded public-data archiver for Phase 4B.

Run ``python -m alfred_trader.derivatives.collectors --help``.  The command
has no daemon mode and no credentials.  A scheduler can invoke repeated,
bounded runs; each run is immutable and idempotent for the same identity.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AbstractSet, Mapping

from .archive import ArchiveStream, DerivativesArchiveJob, DerivativesArchiveStore
from .events import DataQualityStatus
from .liquidation_flow import parse_binance_force_order
from .models import BINANCE_USDTM_SOURCE, MarketType, utc_datetime
from .orderbook import parse_binance_depth_diff, parse_binance_depth_snapshot
from .raw_archive import (
    RAW_ARCHIVE_DATASET_VERSION,
    ParquetRawArchive,
    RawArchiveEvent,
    RawArchiveManifest,
    RawStream,
)
from .streaming import (
    BoundedPublicStreamCollector,
    PublicStreamKind,
    ReconnectPolicy,
    default_websocket_connection_factory,
)
from .trade_flow import BinanceAggregateTradeClient, parse_binance_aggregate_trade
from .transport import BinancePublicRestTransport
from .validation import from_milliseconds, milliseconds, normalize_symbol


SUPPORTED_ARCHIVE_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


def _now() -> datetime:
    value = datetime.now(timezone.utc)
    return value.replace(microsecond=(value.microsecond // 1_000) * 1_000)


def _dataset_id(symbol: str, stream: str, start: datetime, end: datetime) -> str:
    identity = "|".join(
        (normalize_symbol(symbol), stream, str(milliseconds(start)), str(milliseconds(end)))
    )
    return f"phase4b-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24]}"


def _raw_payload(record) -> dict[str, object]:
    """Return Binance-compatible raw fields from a validated aggregate trade."""

    return {
        "a": record.aggregate_trade_id,
        "p": format(record.price, ".17g"),
        "q": format(record.quantity, ".17g"),
        "f": record.first_trade_id,
        "l": record.last_trade_id,
        "T": milliseconds(record.trade_time),
        "m": record.buyer_is_maker,
    }


def archive_aggregate_trades(
    archive: ParquetRawArchive,
    *,
    symbol: str,
    start: datetime,
    end: datetime,
    client: BinanceAggregateTradeClient | None = None,
    dataset_version: str = RAW_ARCHIVE_DATASET_VERSION,
    excluded_sequences: AbstractSet[int] | None = None,
) -> RawArchiveManifest:
    """Fetch a bounded REST range and append only previously unseen trade IDs.

    Aggregate trades captured by the public WebSocket are intentionally also
    recoverable through REST.  The caller supplies identities already present
    in immutable raw evidence so a recovery/checkpoint retry fills omissions
    without duplicating the same Binance aggregate-trade ID in a new part.
    """

    normalized = normalize_symbol(symbol)
    fetched = (client or BinanceAggregateTradeClient()).fetch(normalized, start, end)
    excluded = frozenset(excluded_sequences or ())
    values = tuple(
        value for value in fetched
        if value.aggregate_trade_id not in excluded
    )
    identity_stream = RawStream.AGGREGATE_TRADE.value
    if excluded:
        exclusion_hash = hashlib.sha256(
            ",".join(str(value) for value in sorted(excluded)).encode("ascii")
        ).hexdigest()[:16]
        identity_stream = f"{identity_stream}:EXCLUDE:{exclusion_hash}"
    dataset_id = _dataset_id(normalized, identity_stream, start, end)
    if not values:
        return archive.record_unavailable(
            dataset_id=dataset_id,
            symbol=normalized,
            stream=RawStream.AGGREGATE_TRADE,
            requested_start=start,
            requested_end=end,
            reason=(
                "PUBLIC_RANGE_ALREADY_PRESENT_IN_RAW_ARCHIVE"
                if fetched and excluded
                else "PUBLIC_SOURCE_RETURNED_NO_AGGREGATE_TRADES"
            ),
            dataset_version=dataset_version,
        )
    events = tuple(
        RawArchiveEvent(
            source=record.metadata.source,
            symbol=record.symbol,
            market_type=MarketType.PERPETUAL,
            stream=RawStream.AGGREGATE_TRADE,
            event_time=record.trade_time,
            received_time=record.metadata.received_time,
            stored_time=record.metadata.stored_time,
            point_in_time_available_at=record.metadata.point_in_time_available_at,
            sequence=record.aggregate_trade_id,
            quality_status=record.metadata.quality_status,
            payload=_raw_payload(record),
        )
        for record in values
    )
    return archive.write(
        dataset_id=dataset_id,
        events=events,
        requested_start=start,
        requested_end=end,
        dataset_version=dataset_version,
        historical_coverage_reason="BINANCE_AGG_TRADES_REST_EXACT_RANGE",
    )


def archive_depth_snapshot(
    archive: ParquetRawArchive,
    *,
    symbol: str,
    transport: BinancePublicRestTransport | None = None,
    clock=_now,
    dataset_version: str = RAW_ARCHIVE_DATASET_VERSION,
) -> RawArchiveManifest:
    """Archive one public depth snapshot used to seed local reconstruction."""

    event = fetch_depth_snapshot_event(
        symbol=symbol,
        transport=transport,
        clock=clock,
    )
    return write_depth_snapshot_event(
        archive,
        event=event,
        dataset_version=dataset_version,
    )


def fetch_depth_snapshot_event(
    *,
    symbol: str,
    transport: BinancePublicRestTransport | None = None,
    clock=_now,
) -> RawArchiveEvent:
    """Fetch and validate one public snapshot without touching local storage."""

    normalized = normalize_symbol(symbol)
    received = utc_datetime(clock(), "clock")
    payload = (transport or BinancePublicRestTransport()).get_json(
        "/fapi/v1/depth", {"symbol": normalized, "limit": 1_000}, weight=20
    )
    if not isinstance(payload, Mapping):
        raise ValueError("Binance returned a malformed depth snapshot.")
    parsed = parse_binance_depth_snapshot(
        payload, symbol=normalized, received_time=received, stored_time=received
    )
    return RawArchiveEvent(
        source=BINANCE_USDTM_SOURCE,
        symbol=normalized,
        market_type=MarketType.PERPETUAL,
        stream=RawStream.DEPTH_SNAPSHOT,
        event_time=parsed.metadata.event_time,
        received_time=received,
        stored_time=received,
        point_in_time_available_at=received,
        sequence=parsed.last_update_id,
        quality_status=parsed.metadata.quality_status,
        payload=dict(payload),
    )


def write_depth_snapshot_event(
    archive: ParquetRawArchive,
    *,
    event: RawArchiveEvent,
    dataset_version: str = RAW_ARCHIVE_DATASET_VERSION,
) -> RawArchiveManifest:
    """Durably archive a previously fetched and validated depth snapshot."""

    if event.stream is not RawStream.DEPTH_SNAPSHOT:
        raise ValueError("Only depth-snapshot events can use this writer.")
    received = event.received_time
    end = received + timedelta(milliseconds=1)
    dataset_id = _dataset_id(
        event.symbol, RawStream.DEPTH_SNAPSHOT.value, received, end
    )
    return archive.write(
        dataset_id=dataset_id,
        events=(event,),
        requested_start=received,
        requested_end=end,
        dataset_version=dataset_version,
        quality_status=parsed.metadata.quality_status,
    )


def _stream_event(
    payload: Mapping[str, object],
    received: datetime,
    symbol: str,
    kind: PublicStreamKind,
) -> RawArchiveEvent:
    normalized = normalize_symbol(symbol)
    row = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    assert isinstance(row, Mapping)
    if kind is PublicStreamKind.AGG_TRADE:
        parsed = parse_binance_aggregate_trade(
            payload, received_time=received, stored_time=received, symbol=normalized
        )
        return RawArchiveEvent(
            BINANCE_USDTM_SOURCE,
            normalized,
            MarketType.PERPETUAL,
            RawStream.AGGREGATE_TRADE,
            parsed.trade_time,
            received,
            received,
            received,
            dict(payload),
            parsed.aggregate_trade_id,
            parsed.metadata.quality_status,
        )
    if kind is PublicStreamKind.FORCE_ORDER:
        parsed = parse_binance_force_order(
            payload, received_time=received, stored_time=received
        )
        if parsed.symbol != normalized:
            raise ValueError("Liquidation stream symbol mismatch.")
        return RawArchiveEvent(
            BINANCE_USDTM_SOURCE,
            normalized,
            MarketType.PERPETUAL,
            RawStream.FORCE_ORDER,
            parsed.trade_time,
            received,
            received,
            received,
            dict(payload),
            None,
            DataQualityStatus.SOURCE_LIMITED,
        )
    parsed = parse_binance_depth_diff(payload, received_time=received, stored_time=received)
    if parsed.metadata.symbol != normalized:
        raise ValueError("Depth stream symbol mismatch.")
    return RawArchiveEvent(
        BINANCE_USDTM_SOURCE,
        normalized,
        MarketType.PERPETUAL,
        RawStream.DEPTH_DIFF,
        parsed.metadata.event_time,
        received,
        received,
        received,
        dict(payload),
        parsed.final_update_id,
        parsed.metadata.quality_status,
    )


def archive_public_stream(
    archive: ParquetRawArchive,
    *,
    symbol: str,
    kind: PublicStreamKind,
    max_runtime_seconds: float,
    max_events: int | None = None,
    connection_factory=default_websocket_connection_factory,
) -> RawArchiveManifest:
    """Collect one bounded WebSocket run with explicit outage metadata."""

    normalized = normalize_symbol(symbol)
    events: list[RawArchiveEvent] = []
    collector = BoundedPublicStreamCollector(
        symbol=normalized,
        stream_kind=kind,
        connection_factory=connection_factory,
        reconnect_policy=ReconnectPolicy(max_reconnects=2),
    )
    result = collector.start(
        lambda payload, received: events.append(
            _stream_event(payload, received, normalized, kind)
        ),
        max_events=max_events,
        max_runtime_seconds=max_runtime_seconds,
    )
    stream = {
        PublicStreamKind.AGG_TRADE: RawStream.AGGREGATE_TRADE,
        PublicStreamKind.FORCE_ORDER: RawStream.FORCE_ORDER,
        PublicStreamKind.DIFF_DEPTH: RawStream.DEPTH_DIFF,
    }[kind]
    dataset_id = _dataset_id(normalized, stream.value, result.started_at, result.ended_at)
    if not events:
        reason = (
            "NO_FORCE_ORDER_OBSERVED_DURING_BOUNDED_SOURCE_LIMITED_WINDOW"
            if kind is PublicStreamKind.FORCE_ORDER
            else "NO_EVENT_OBSERVED_DURING_BOUNDED_STREAM_WINDOW"
        )
        return archive.record_unavailable(
            dataset_id=dataset_id,
            symbol=normalized,
            stream=stream,
            requested_start=result.started_at,
            requested_end=max(result.ended_at, result.started_at + timedelta(milliseconds=1)),
            reason=reason,
            quality_status=(
                DataQualityStatus.SOURCE_LIMITED
                if kind is PublicStreamKind.FORCE_ORDER
                else DataQualityStatus.UNAVAILABLE
            ),
            gap_count=len(result.gaps),
            reconnect_count=result.reconnect_count,
        )
    return archive.write(
        dataset_id=dataset_id,
        events=tuple(events),
        requested_start=result.started_at,
        requested_end=max(result.ended_at, result.started_at + timedelta(milliseconds=1)),
        quality_status=(
            DataQualityStatus.SOURCE_LIMITED
            if kind is PublicStreamKind.FORCE_ORDER
            else DataQualityStatus.VALID
        ),
        historical_coverage_reason=(
            "BINANCE_FORCE_ORDER_LATEST_SNAPSHOT_PER_SYMBOL_PER_1000MS"
            if kind is PublicStreamKind.FORCE_ORDER
            else None
        ),
        gap_count=len(result.gaps),
        reconnect_count=result.reconnect_count,
    )


def _parse_utc(raw: str) -> datetime:
    return utc_datetime(datetime.fromisoformat(raw.replace("Z", "+00:00")), "timestamp")


def _legacy_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one bounded, public-only ALFRED derivatives archive job."
    )
    parser.add_argument("--symbols", nargs="+", choices=SUPPORTED_ARCHIVE_SYMBOLS, default=list(SUPPORTED_ARCHIVE_SYMBOLS))
    parser.add_argument("--period", default="15m")
    parser.add_argument("--start", help="UTC ISO; default 24 hours before end")
    parser.add_argument("--end", help="UTC ISO; default current UTC")
    parser.add_argument(
        "--streams",
        nargs="+",
        default=("oi", "taker", "global", "agg", "depth-snapshot"),
        choices=("oi", "taker", "global", "agg", "depth-snapshot", "agg-live", "liquidation-live", "depth-live"),
    )
    parser.add_argument("--live-seconds", type=float, default=10.0)
    parser.add_argument("--max-events", type=int, default=500)
    parser.add_argument("--database", default=os.environ.get("ALFRED_DERIVATIVES_INTELLIGENCE_DB", "data/alfred_derivatives_intelligence.sqlite3"))
    parser.add_argument("--raw-root", default=os.environ.get("ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"))
    parser.add_argument("--maximum-local-bytes-warning", type=int, default=5_000_000_000)
    args = parser.parse_args(argv)

    end = _parse_utc(args.end) if args.end else _now()
    start = _parse_utc(args.start) if args.start else end - timedelta(hours=24)
    low_store = DerivativesArchiveStore(args.database)
    low_job = DerivativesArchiveJob(low_store)
    raw = ParquetRawArchive(
        args.raw_root, maximum_bytes_warning=args.maximum_local_bytes_warning
    )
    output: list[dict[str, object]] = []
    low_streams = {
        "oi": ArchiveStream.OPEN_INTEREST_HISTORY,
        "taker": ArchiveStream.TAKER_BUY_SELL,
        "global": ArchiveStream.GLOBAL_ACCOUNT_RATIO,
    }
    live_streams = {
        "agg-live": PublicStreamKind.AGG_TRADE,
        "liquidation-live": PublicStreamKind.FORCE_ORDER,
        "depth-live": PublicStreamKind.DIFF_DEPTH,
    }
    for symbol in args.symbols:
        for name in args.streams:
            if name in low_streams:
                result = low_job.run(
                    symbol=symbol,
                    stream=low_streams[name],
                    period=args.period,
                    start=start,
                    end=end,
                )
                output.append({
                    "symbol": symbol,
                    "stream": name,
                    "dataset_id": result.run.dataset_id,
                    "rows": result.run.row_count,
                    "quality": result.run.quality_status.value,
                    "fingerprint": result.run.fingerprint,
                })
            elif name == "agg":
                manifest = archive_aggregate_trades(
                    raw, symbol=symbol, start=start, end=end
                )
                output.append(_manifest_output(manifest, name))
            elif name == "depth-snapshot":
                manifest = archive_depth_snapshot(raw, symbol=symbol)
                output.append(_manifest_output(manifest, name))
            else:
                manifest = archive_public_stream(
                    raw,
                    symbol=symbol,
                    kind=live_streams[name],
                    max_runtime_seconds=args.live_seconds,
                    max_events=args.max_events,
                )
                output.append(_manifest_output(manifest, name))
    health = raw.health()
    print(json.dumps({
        "archive_start": health.archive_start.isoformat() if health.archive_start else None,
        "raw_bytes_retained": health.bytes_retained,
        "size_warning": health.size_warning,
        "runs": output,
    }, indent=2, sort_keys=True))
    return 0


def _manifest_output(manifest: RawArchiveManifest, label: str) -> dict[str, object]:
    return {
        "symbol": manifest.symbol,
        "stream": label,
        "dataset_id": manifest.dataset_id,
        "rows": manifest.row_count,
        "quality": manifest.quality_status.value,
        "fingerprint": manifest.fingerprint,
        "historical_coverage_reason": manifest.historical_coverage_reason,
    }


def _add_service_arguments(parser: argparse.ArgumentParser) -> None:
    # Import lazily because ``service`` reuses the bounded collector helpers in
    # this module.  The service contract is the single source of truth for the
    # default stream set, including Phase 4A mark/index/funding reference data.
    from .service import DEFAULT_STREAMS

    parser.add_argument("--symbols", nargs="+", choices=SUPPORTED_ARCHIVE_SYMBOLS, default=list(SUPPORTED_ARCHIVE_SYMBOLS))
    parser.add_argument("--period", default="15m")
    parser.add_argument("--streams", nargs="+", default=list(DEFAULT_STREAMS))
    parser.add_argument("--live-seconds", type=float, default=60.0)
    parser.add_argument("--max-events", type=int, default=50_000)
    parser.add_argument("--queue-capacity", type=int, default=50_000)
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--database", default=os.environ.get("ALFRED_DERIVATIVES_INTELLIGENCE_DB", "data/alfred_derivatives_intelligence.sqlite3"))
    parser.add_argument("--derivatives-db", default=os.environ.get("ALFRED_DERIVATIVES_DB", "data/alfred_derivatives.sqlite3"))
    parser.add_argument("--raw-root", default=os.environ.get("ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"))
    parser.add_argument("--operations-db", default=os.environ.get("ALFRED_DERIVATIVES_OPERATIONS_DB", "data/derivatives_intelligence/operations.sqlite3"))


def _run_service(args, *, mode, duration):
    from dataclasses import asdict

    from .operations import ArchiveOperationsStore
    from .service import ArchiveServiceConfig, ContinuousDerivativesArchiveService
    from .historical import DerivativesHistoricalDataService

    operations = ArchiveOperationsStore(args.operations_db)
    service = ContinuousDerivativesArchiveService(
        config=ArchiveServiceConfig(
            symbols=tuple(args.symbols), streams=tuple(args.streams), period=args.period,
            mode=mode, duration_seconds=duration, live_chunk_seconds=args.live_seconds,
            max_events_per_chunk=args.max_events, queue_capacity=args.queue_capacity,
            batch_size=args.batch_size,
        ),
        operations=operations,
        low_store=DerivativesArchiveStore(args.database),
        raw_archive=ParquetRawArchive(args.raw_root),
        historical=DerivativesHistoricalDataService(args.derivatives_db),
    )
    result = service.run()
    print(json.dumps(asdict(result), default=lambda value: getattr(value, "value", value.isoformat() if isinstance(value, datetime) else str(value)), indent=2, sort_keys=True))
    return 0


def _service_main(argv: list[str]) -> int:
    from .health import main as health_main
    from .operations import ArchiveOperationsStore, CollectorMode

    parser = argparse.ArgumentParser(description="Operate the public-only ALFRED derivatives archive service.")
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser("once", help="Run one complete bounded collection cycle.")
    _add_service_arguments(once)
    run = commands.add_parser("run", help="Run bounded or continuously in the foreground.")
    _add_service_arguments(run)
    run_mode = run.add_mutually_exclusive_group()
    run_mode.add_argument("--duration", type=float, default=3600.0)
    run_mode.add_argument("--continuous", action="store_true")
    start = commands.add_parser("start", help="Alias for a foreground continuous run; it does not daemonize.")
    _add_service_arguments(start)
    for name in ("status", "stop"):
        child = commands.add_parser(name)
        child.add_argument("--operations-db", default=os.environ.get("ALFRED_DERIVATIVES_OPERATIONS_DB", "data/derivatives_intelligence/operations.sqlite3"))
        child.add_argument("--archive-id", default="alfred-derivatives-public-v1")
    health = commands.add_parser("health")
    health.add_argument("--database", default=os.environ.get("ALFRED_DERIVATIVES_INTELLIGENCE_DB", "data/alfred_derivatives_intelligence.sqlite3"))
    health.add_argument("--derivatives-db", default=os.environ.get("ALFRED_DERIVATIVES_DB", "data/alfred_derivatives.sqlite3"))
    health.add_argument("--raw-root", default=os.environ.get("ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"))
    health.add_argument("--operations-db", default=os.environ.get("ALFRED_DERIVATIVES_OPERATIONS_DB", "data/derivatives_intelligence/operations.sqlite3"))
    health.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "once":
        return _run_service(args, mode=CollectorMode.ONCE, duration=0.0)
    if args.command in {"run", "start"}:
        continuous = args.command == "start" or getattr(args, "continuous", False)
        return _run_service(
            args,
            mode=CollectorMode.CONTINUOUS if continuous else CollectorMode.BOUNDED,
            duration=None if continuous else args.duration,
        )
    if args.command == "health":
        values = [
            "--database", args.database, "--derivatives-db", args.derivatives_db,
            "--raw-root", args.raw_root, "--operations-db", args.operations_db,
        ]
        if args.json:
            values.append("--json")
        return health_main(values)
    operations = ArchiveOperationsStore(args.operations_db)
    if args.command == "stop":
        operations.request_stop(args.archive_id)
        print(f"Graceful stop requested for {args.archive_id}.")
        return 0
    lease = operations.current_lease(args.archive_id)
    checkpoint = operations.load_checkpoint(args.archive_id)
    heartbeat = operations.latest_heartbeat(None if lease is None else lease.owner_id)
    payload = {
        "archive_id": args.archive_id,
        "running": lease is not None and lease.expires_at > _now(),
        "owner": None if lease is None else lease.owner_id,
        "lease_expires": None if lease is None else lease.expires_at.isoformat(),
        "last_heartbeat": None if heartbeat is None else heartbeat.timestamp.isoformat(),
        "status": None if heartbeat is None else heartbeat.status.value,
        "shutdown_reason": None if checkpoint is None else checkpoint.shutdown_reason,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Phase 4C subcommands plus the Phase 4B flag-only compatibility path."""

    values = list(sys.argv[1:] if argv is None else argv)
    if not values or values == ["--help"]:
        return _service_main(["--help"])
    if values and values[0] in {"once", "run", "start", "status", "stop", "health"}:
        return _service_main(values)
    return _legacy_main(values)


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())


__all__ = [
    "SUPPORTED_ARCHIVE_SYMBOLS",
    "archive_aggregate_trades",
    "archive_depth_snapshot",
    "fetch_depth_snapshot_event",
    "write_depth_snapshot_event",
    "archive_public_stream",
    "main",
]
