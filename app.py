from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from alfred_trader.backtest import (
    BacktestConfig,
    BacktestDataError,
    BacktestEngine,
    ChallengerBEngine,
    ChallengerCEngine,
    CostAssumptions,
    integrity_to_text,
    trades_to_csv,
)
from alfred_trader.backtest.perpetual import PerpetualBacktestEngine
from alfred_trader.decision import make_trade_idea
from alfred_trader.demo import DEMO_SYMBOLS, DEMO_TIMEFRAMES, get_demo_market_data
from alfred_trader.derivatives.historical import DerivativesHistoricalDataService
from alfred_trader.derivatives.archive import (
    ArchiveResult,
    ArchiveStream,
    DerivativesArchiveStore,
)
from alfred_trader.derivatives.positioning import (
    OpenInterestRecord,
    PositioningRatioFamily,
    PositioningRatioRecord,
    TakerBuySellRecord,
    build_open_interest_features,
    build_positioning_features,
    build_taker_flow_features,
)
from alfred_trader.derivatives.liquidation_flow import parse_binance_force_order
from alfred_trader.derivatives.orderbook import (
    LocalOrderBook,
    calculate_order_book_features,
    parse_binance_depth_snapshot,
)
from alfred_trader.derivatives.raw_archive import ParquetRawArchive, RawStream
from alfred_trader.derivatives.health import ArchiveHealthService
from alfred_trader.derivatives.operations import ArchiveOperationsStore
from alfred_trader.derivatives.service_runner import (
    ServiceRunnerConfig,
    current_reliability_report,
    status_snapshot,
)
from alfred_trader.derivatives.storage import SQLiteDerivativesStore
from alfred_trader.derivatives.readiness import (
    DERIVATIVES_READINESS_POLICY_VERSION,
    DerivativesReadinessPolicy,
    evaluate_archive_readiness,
)
from alfred_trader.derivatives.trade_flow import (
    aggregate_trade_flow,
    parse_binance_aggregate_trade,
)
from alfred_trader.domain import Action, MarketData, PaperTrade
from alfred_trader.evolution.bootstrap import bootstrap_evolution_foundation
from alfred_trader.evolution.cycles import EvolutionCycleService
from alfred_trader.evolution.memory import EvolutionMemory, EvolutionStorageError
from alfred_trader.evolution.models import CandidateStatus, ExperimentStatus
from alfred_trader.evolution.planner import rank_current_priorities
from alfred_trader.features import build_market_snapshot
from alfred_trader.historical import HistoricalDataError, HistoricalDataService
from alfred_trader.market import BinancePublicMarketData, MarketDataError
from alfred_trader.news import NewsMacroStore, build_snapshot
from alfred_trader.phase6 import Phase6Store, build_narrative_features
from alfred_trader.phase6.snapshots import build_snapshot as build_phase6_snapshot
from alfred_trader.phase7 import Phase7Store
from alfred_trader.phase7.snapshots import (
    build_discovery_snapshot,
    build_scam_risk_snapshot,
)
from alfred_trader.phase8 import (
    Phase8Store,
    build_unified_snapshot,
    refresh_current_inputs,
)
from alfred_trader.phase9 import ShadowStore, ShadowTrack, ShadowTradingRunner
from alfred_trader.phase9.research import compare_traces
from alfred_trader.phase10 import EvidenceStore, ShadowEvidenceRunner
from alfred_trader.phase10.research import summarize_outcomes
from alfred_trader.ml.artifacts import (
    ArtifactStore,
    InferenceAuditLog,
    Phase3ModelBundle,
)
from alfred_trader.ml.entry_model import EntryPolicy, MLEntryDecisionMaker
from alfred_trader.ml.exit_model import AdaptiveExitBrain
from alfred_trader.ml.registry import ModelRegistry
from alfred_trader.paper import PaperJournal
from alfred_trader.risk import assess_position_management, assess_risk


@st.cache_resource(show_spinner=False)
def _load_phase3_bundle() -> Phase3ModelBundle:
    root = Path(os.environ.get("ALFRED_PHASE3_ARTIFACTS", "artifacts/phase3"))
    bundle_id = os.environ.get("ALFRED_PHASE3_BUNDLE")
    if not bundle_id:
        bundle_id = ModelRegistry(root / "registry.json").latest(
            "phase3_entry_exit_bundle"
        ).model_id
    return ArtifactStore(root / "models").load_bundle(bundle_id)


@st.cache_resource(show_spinner=False)
def _paper_inference_audit() -> InferenceAuditLog:
    path = Path(
        os.environ.get(
            "ALFRED_INFERENCE_AUDIT", "data/alfred_inference_audit.jsonl"
        )
    )
    return InferenceAuditLog(path)


def _closed_market_data(data: MarketData) -> MarketData | None:
    """Return only candles fully knowable at fetch time for Position Brain use."""

    closed = tuple(candle for candle in data.candles if candle.close_time <= data.fetched_at)
    if len(closed) < 31:
        return None
    latest = closed[-1]
    return MarketData(
        symbol=data.symbol,
        timeframe=data.timeframe,
        candles=closed,
        latest_price=latest.close,
        volume_24h=data.volume_24h,
        source=data.source,
        fetched_at=latest.close_time,
    )


def _price(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value) >= 1:
        return f"{value:,.2f}"
    return f"{value:,.6f}"


def _trade_rows(trades: list[PaperTrade]) -> list[dict[str, object]]:
    return [
        {
            "ID": trade.id,
            "Symbol": trade.symbol,
            "Side": trade.action.value,
            "Status": trade.status.value,
            "Entry": round(trade.entry_price, 6),
            "Exit": round(trade.exit_price, 6) if trade.exit_price is not None else None,
            "Leverage": f"{trade.leverage}x",
            "Fees": round(trade.fees, 2),
            "Realized PnL": (
                round(trade.realized_pnl, 2) if trade.realized_pnl is not None else None
            ),
            "MFE": round(trade.mfe, 2),
            "MAE": round(trade.mae, 2),
            "Exit reason": trade.exit_reason,
            "Opened (UTC)": trade.entry_timestamp.strftime("%Y-%m-%d %H:%M"),
        }
        for trade in trades
    ]


def _backtest_trade_rows(trades) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for trade in trades:
        row: dict[str, object] = {
            "ID": trade.id,
            "Market": trade.market_type,
            "Side": trade.direction.value,
            "Signal (UTC)": trade.signal_timestamp.strftime("%Y-%m-%d %H:%M"),
            "Entry (UTC)": trade.entry_timestamp.strftime("%Y-%m-%d %H:%M"),
            "Signal price": round(trade.entry_price, 6),
            "Next-open price": round(trade.theoretical_entry_price, 6),
            "Execution price": round(trade.execution_price, 6),
            "Exit price": round(trade.exit_price, 6) if trade.exit_price else None,
            "Exit reason": trade.exit_reason,
            "Leverage": f"{trade.approved_leverage}x",
            "Risk": f"{trade.account_risk_pct:.2%}",
            "Net PnL": round(trade.net_pnl, 2),
            "Fees": round(trade.fees, 2),
            "Slippage": round(trade.slippage_cost, 2),
            "MFE": round(trade.mfe, 2),
            "MAE": round(trade.mae, 2),
            "AI actions": ", ".join(trade.position_actions[-3:]),
        }
        if trade.market_type == "PERPETUAL":
            row.update(
                {
                    "Quantity": (
                        round(trade.quantity, 10)
                        if trade.quantity is not None
                        else None
                    ),
                    "Entry mark": (
                        round(trade.entry_mark_price, 6)
                        if trade.entry_mark_price is not None
                        else None
                    ),
                    "Exit mark": (
                        round(trade.exit_mark_price, 6)
                        if trade.exit_mark_price is not None
                        else None
                    ),
                    "Initial margin": (
                        round(trade.initial_margin, 2)
                        if trade.initial_margin is not None
                        else None
                    ),
                    "Estimated liquidation": (
                        round(trade.estimated_liquidation_price, 6)
                        if trade.estimated_liquidation_price is not None
                        else None
                    ),
                    "Funding paid": round(trade.funding_paid, 2),
                    "Funding received": round(trade.funding_received, 2),
                    "Net funding": round(trade.net_funding, 2),
                    "Liquidation fee": round(trade.liquidation_fee, 2),
                }
            )
        rows.append(row)
    return rows


def _derivatives_dataset_rows(datasets) -> list[dict[str, object]]:
    """Make immutable derivatives dataset identities readable in Streamlit."""

    values = datasets.values() if hasattr(datasets, "values") else datasets
    rows: list[dict[str, object]] = []
    for item in values:
        metadata = getattr(item, "metadata", item)
        kind = getattr(metadata, "kind", None)
        rows.append(
            {
                "Kind": getattr(kind, "value", kind),
                "Dataset ID": getattr(metadata, "dataset_id", None),
                "Version": getattr(metadata, "dataset_version", None),
                "Rows": getattr(metadata, "row_count", None),
                "Fingerprint": getattr(metadata, "fingerprint", None),
            }
        )
    return rows


def _latest_archive_result(
    store: DerivativesArchiveStore,
    *,
    symbol: str,
    stream: ArchiveStream,
    period: str | None = None,
) -> ArchiveResult | None:
    """Load the newest immutable archive run matching the UI selection.

    The tiny SQL query discovers a run identity only; payload validation and
    typed decoding remain the responsibility of ``DerivativesArchiveStore``.
    """

    clauses = ["symbol = ?", "stream = ?"]
    parameters: list[object] = [symbol.strip().upper(), stream.value]
    if period is not None:
        clauses.append("period = ?")
        parameters.append(period)
    query = (
        "SELECT run_id FROM derivatives_archive_runs WHERE "
        + " AND ".join(clauses)
        + " ORDER BY completed_at_ms DESC LIMIT 1"
    )
    with sqlite3.connect(store.db_path) as connection:
        row = connection.execute(query, parameters).fetchone()
    return None if row is None else store.load(str(row[0]))


def _archive_source_badge(result: ArchiveResult | None) -> str:
    if result is None:
        return "SOURCE · UNAVAILABLE"
    return (
        f"SOURCE · {result.run.source} · {result.run.status.value} · "
        f"{result.run.quality_status.value}"
    )


def _utc_text(value: datetime | None) -> str:
    return "UNAVAILABLE" if value is None else value.strftime("%Y-%m-%d %H:%M UTC")


def _latest_raw_manifest(archive: ParquetRawArchive, symbol: str, stream: RawStream):
    manifests = archive.manifests(symbol=symbol, stream=stream)
    populated = tuple(item for item in manifests if item.row_count > 0)
    return populated[-1] if populated else (manifests[-1] if manifests else None)


def _render_derivatives_page() -> None:
    """Render archived Phase 4B evidence without fetching or trading."""

    st.title("ALFRED Trader — Derivatives Intelligence")
    st.warning("RESEARCH ONLY — this workspace cannot place or authorize trades.")
    st.caption(
        "Read-only view of locally archived Binance USD-M perpetual public data. "
        "Missing feeds remain explicitly UNAVAILABLE; no value is inferred as zero."
    )

    symbol = st.selectbox(
        "Perpetual symbol", ("BTCUSDT", "ETHUSDT", "SOLUSDT"), key="derivatives-symbol"
    )
    database_path = Path(
        os.environ.get(
            "ALFRED_DERIVATIVES_INTELLIGENCE_DB",
            "data/alfred_derivatives_intelligence.sqlite3",
        )
    )
    raw_root = Path(
        os.environ.get(
            "ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence"
        )
    )
    operations_path = Path(
        os.environ.get(
            "ALFRED_DERIVATIVES_OPERATIONS_DB",
            str(raw_root / "operations.sqlite3"),
        )
    )
    historical_derivatives_path = Path(
        os.environ.get(
            "ALFRED_DERIVATIVES_DB", "data/alfred_derivatives.sqlite3"
        )
    )

    try:
        store = DerivativesArchiveStore(database_path)
        oi_result = _latest_archive_result(
            store,
            symbol=symbol,
            stream=ArchiveStream.OPEN_INTEREST_HISTORY,
            period="15m",
        )
        if oi_result is None:
            oi_result = _latest_archive_result(
                store, symbol=symbol, stream=ArchiveStream.OPEN_INTEREST_CURRENT
            )
        taker_result = _latest_archive_result(
            store,
            symbol=symbol,
            stream=ArchiveStream.TAKER_BUY_SELL,
            period="15m",
        )
        global_result = _latest_archive_result(
            store,
            symbol=symbol,
            stream=ArchiveStream.GLOBAL_ACCOUNT_RATIO,
            period="15m",
        )
        # Merely opening Streamlit must not establish a raw archive start or
        # launch collection.  Construct the archive only when a manifest
        # already exists.
        raw_archive = (
            ParquetRawArchive(raw_root)
            if (raw_root / "manifest.sqlite3").exists()
            else None
        )
        operations = ArchiveOperationsStore(operations_path)
        historical_store = (
            SQLiteDerivativesStore(historical_derivatives_path)
            if historical_derivatives_path.exists() else None
        )
    except (OSError, sqlite3.Error, KeyError, ValueError) as exc:
        st.error(f"Derivatives archive is unavailable: {exc}")
        st.info("Fail-safe state: every derivatives research input is UNAVAILABLE.")
        return

    as_of = datetime.now(timezone.utc)
    as_of = as_of.replace(microsecond=(as_of.microsecond // 1_000) * 1_000)
    oi_records = tuple(
        item
        for item in (() if oi_result is None else oi_result.records)
        if isinstance(item, OpenInterestRecord)
    )
    taker_records = tuple(
        item
        for item in (() if taker_result is None else taker_result.records)
        if isinstance(item, TakerBuySellRecord)
    )
    global_records = tuple(
        item
        for item in (() if global_result is None else global_result.records)
        if isinstance(item, PositioningRatioRecord)
        and item.family is PositioningRatioFamily.GLOBAL_ACCOUNTS
    )
    oi = build_open_interest_features(oi_records, symbol=symbol, as_of=as_of)
    taker = build_taker_flow_features(taker_records, symbol=symbol, as_of=as_of)
    positioning = build_positioning_features(
        global_records,
        symbol=symbol,
        family=PositioningRatioFamily.GLOBAL_ACCOUNTS,
        as_of=as_of,
    )

    st.subheader(f"{symbol} PERPETUAL · latest archived observations")
    metrics = st.columns(3)
    metrics[0].metric(
        "Open interest",
        "UNAVAILABLE" if oi.current is None else f"{oi.current:,.4f}",
        None if oi.change_pct is None else f"{oi.change_pct:+.2%}",
    )
    metrics[1].metric(
        "Taker buy/sell ratio",
        "UNAVAILABLE" if taker.buy_sell_ratio is None else f"{taker.buy_sell_ratio:.4f}",
        None if taker.imbalance is None else f"imbalance {taker.imbalance:+.2%}",
    )
    metrics[2].metric(
        "Global long/short ratio",
        (
            "UNAVAILABLE"
            if positioning.long_short_ratio is None
            else f"{positioning.long_short_ratio:.4f}"
        ),
        positioning.crowding_state.value,
    )
    st.caption(_archive_source_badge(oi_result))
    st.caption(_archive_source_badge(taker_result))
    st.caption(_archive_source_badge(global_result))

    latest_agg = None if raw_archive is None else _latest_raw_manifest(raw_archive, symbol, RawStream.AGGREGATE_TRADE)
    latest_force = None if raw_archive is None else _latest_raw_manifest(raw_archive, symbol, RawStream.FORCE_ORDER)
    latest_depth = None if raw_archive is None else _latest_raw_manifest(raw_archive, symbol, RawStream.DEPTH_SNAPSHOT)
    cvd_value: float | None = None
    liquidation_count: int | None = None
    spread_bps: float | None = None
    book_imbalance: float | None = None
    try:
        if raw_archive is not None and latest_agg is not None and latest_agg.row_count:
            aggregate_records = tuple(
                parse_binance_aggregate_trade(
                    event.payload,
                    received_time=event.received_time,
                    stored_time=event.stored_time,
                    symbol=symbol,
                    point_in_time_available_at=event.point_in_time_available_at,
                )
                for event in raw_archive.replay(latest_agg)
            )
            flow_bars = aggregate_trade_flow(aggregate_records, "1m")
            if flow_bars:
                cvd_value = flow_bars[-1].continuous_cvd_notional
        if raw_archive is not None and latest_force is not None and latest_force.row_count:
            liquidation_count = len(
                tuple(
                    parse_binance_force_order(
                        event.payload,
                        received_time=event.received_time,
                        stored_time=event.stored_time,
                    )
                    for event in raw_archive.replay(latest_force)
                )
            )
        if raw_archive is not None and latest_depth is not None and latest_depth.row_count:
            event = raw_archive.replay(latest_depth)[-1]
            parsed = parse_binance_depth_snapshot(
                event.payload,
                symbol=symbol,
                received_time=event.received_time,
                stored_time=event.stored_time,
            )
            local_book = LocalOrderBook(symbol)
            local_book.apply_snapshot(parsed)
            book = calculate_order_book_features(
                local_book.current_book(),
                as_of=event.received_time,
                stale_after_seconds=2.0,
            )
            spread_bps = book.spread_bps
            book_imbalance = book.obi_20
    except (OSError, ValueError, KeyError, TypeError):
        # A corrupt raw part must fail closed in the UI rather than fabricate a
        # metric. The archive-health rows below still expose the problem.
        cvd_value = liquidation_count = spread_bps = book_imbalance = None

    st.subheader("High-frequency feeds")
    high_frequency = st.columns(4)
    high_frequency[0].metric(
        "CVD (quote notional)",
        "UNAVAILABLE" if cvd_value is None else f"{cvd_value:+,.0f}",
    )
    high_frequency[1].metric(
        "Observed liquidations",
        "UNAVAILABLE" if liquidation_count is None else liquidation_count,
    )
    high_frequency[2].metric(
        "Spread",
        "UNAVAILABLE" if spread_bps is None else f"{spread_bps:.3f} bps",
    )
    high_frequency[3].metric(
        "Book imbalance (20)",
        "UNAVAILABLE" if book_imbalance is None else f"{book_imbalance:+.2%}",
    )
    st.caption(
        "ARCHIVED BY ALFRED · aggregate trades/order-book snapshot · "
        + (
            "liquidation source UNAVAILABLE in the bounded observation window"
            if liquidation_count is None
            else "observed forceOrder snapshots only"
        )
    )
    st.caption(
        "These values require a bounded local high-frequency archive. Binance does "
        "not provide a complete historical liquidation tape or reconstructed order book "
        "through this low-frequency archive, so absence is not reported as zero."
    )

    health_service = ArchiveHealthService(
        operations=operations, low_frequency=store, raw_archive=raw_archive,
        historical_store=historical_store,
    )
    symbol_health_rows = health_service.all_symbols(period="15m")
    st.subheader("ARCHIVE HEALTH")
    lease = operations.current_lease("alfred-derivatives-public-v1")
    heartbeat = operations.latest_heartbeat(None if lease is None else lease.owner_id)
    if lease is None or lease.expires_at <= as_of:
        st.warning("Collector is not currently holding an active lease.")
    else:
        st.success(
            f"Collector RUNNING · owner {lease.owner_id} · lease until {_utc_text(lease.expires_at)}"
        )
    if heartbeat is not None:
        st.caption(
            f"Last heartbeat: {_utc_text(heartbeat.timestamp)} · "
            f"REST {heartbeat.rest_health.value} · WS {heartbeat.websocket_health.value} · "
            f"storage {heartbeat.storage_health.value}"
        )
    st.dataframe(
        [
            {
                "Symbol": item.symbol,
                "Archive duration": f"{item.days_collected:.2f} d",
                "OI coverage": "N/A" if item.oi_coverage_pct is None else f"{item.oi_coverage_pct:.2f}%",
                "Taker coverage": "N/A" if item.taker_coverage_pct is None else f"{item.taker_coverage_pct:.2f}%",
                "Positioning coverage": "N/A" if item.global_positioning_coverage_pct is None else f"{item.global_positioning_coverage_pct:.2f}%",
                "Funding coverage": "N/A" if item.funding_coverage_pct is None else f"{item.funding_coverage_pct:.2f}%",
                "AggTrade connected": "N/A" if item.agg_trade_connected_pct is None else f"{item.agg_trade_connected_pct:.2f}%",
                "Liquidation connected": "N/A" if item.liquidation_connected_pct is None else f"{item.liquidation_connected_pct:.2f}%",
                "Orderbook valid": "N/A" if item.orderbook_valid_pct is None else f"{item.orderbook_valid_pct:.2f}%",
                "Unresolved gaps": item.unresolved_gaps,
                "Last update": _utc_text(item.last_update),
                "Status": item.status.value,
            }
            for item in symbol_health_rows
        ],
        width="stretch",
        hide_index=True,
    )
    st.subheader("ALWAYS-ON SERVICE HEALTH")
    try:
        runner_config = ServiceRunnerConfig.from_environment()
        service_payload = status_snapshot(runner_config, operations, now=as_of)
        service_columns = st.columns(5)
        service_columns[0].metric("Service", str(service_payload["service_state"]))
        service_columns[1].metric("Restarts", int(service_payload["restart_count"]))
        service_columns[2].metric("Open gaps", int(service_payload["unresolved_gap_count"]))
        service_columns[3].metric("Disk", str(service_payload["disk_level"] or "UNKNOWN"))
        service_columns[4].metric(
            "Archive",
            (
                "UNAVAILABLE"
                if service_payload["archive_bytes"] is None
                else f"{int(service_payload['archive_bytes']) / 1_000_000_000:.2f} GB"
            ),
        )
        st.caption(
            f"Last heartbeat: {service_payload['last_heartbeat'] or 'UNAVAILABLE'} · "
            f"collector: {service_payload['collector_instance_id'] or 'STOPPED'}"
        )
        reliability = current_reliability_report(
            runner_config, operations, now=as_of
        )
        if reliability.passed:
            st.success("collector-reliability-v1: PASS")
        else:
            st.warning(
                "collector-reliability-v1: FAIL · "
                + "; ".join(reliability.failed_reasons[:4])
            )
        st.dataframe(
            [
                {"Check": name, "Status": "PASS" if passed else "FAIL"}
                for name, passed in reliability.checks.items()
            ],
            width="stretch",
            hide_index=True,
        )
        if reliability.growth_projection is not None and reliability.growth_projection.available:
            projection = reliability.growth_projection
            st.caption(
                "Archive growth: "
                f"{projection.bytes_per_day:,.0f} bytes/day · "
                f"{projection.projected_gb_30_days:.3f} GB/30d · "
                f"{projection.projected_gb_90_days:.3f} GB/90d"
            )
    except (OSError, sqlite3.Error, KeyError, ValueError) as exc:
        st.info(f"Always-on service health is unavailable: {exc}")
    readiness_policy = DerivativesReadinessPolicy()
    readiness = evaluate_archive_readiness(
        symbol_health_rows, evaluated_at=as_of,
        policy=readiness_policy, operations=operations, raw_archive=raw_archive,
    )
    # Calendar progress is constrained by the youngest required component.
    # Using the symbol-wide start would let older low-frequency history mask a
    # newly started order-book or liquidation archive.
    collected_days = min(
        (item.calendar_days for item in readiness.component_results),
        default=0.0,
    )
    st.subheader("DERIVATIVES DATA READINESS")
    st.metric(
        "Calendar progress",
        f"Day {min(readiness_policy.minimum_calendar_days, collected_days):.2f} / {readiness_policy.minimum_calendar_days:.0f}",
    )
    st.info("Technical + Derivatives Challenger — DATA ACCUMULATING")
    st.dataframe(
        [
            {
                "Symbol": item.symbol,
                "Component": item.component.value,
                "Gate": "PASS" if item.ready else item.status.value,
                "Coverage": f"{item.coverage:.2%}",
                "Duration": f"{item.calendar_days:.2f} d",
                "Reason": "; ".join(item.reasons) or "all frozen data gates passed",
            }
            for item in readiness.component_results
        ],
        width="stretch",
        hide_index=True,
    )
    alerts = operations.alerts(unacknowledged_only=True, limit=20)
    if alerts:
        st.warning("Local archive alerts require attention.")
        st.dataframe(
            [{"Time": item.timestamp, "Severity": item.severity.value, "Event": item.event, "Message": item.message} for item in alerts],
            width="stretch", hide_index=True,
        )
    st.caption(f"Local archives: {database_path} · {raw_root} · operations {operations_path}")

    with st.expander("How to read this workspace"):
        st.write(
            "Open interest, taker flow, and positioning are descriptive research "
            "observations—not directional instructions. A crowded-long reading does "
            "not automatically mean SHORT, and a crowded-short reading does not "
            "automatically mean LONG."
        )
        st.write(
            "Only records available by the current timestamp are included by the "
            "point-in-time feature builders. No API keys, authenticated endpoints, "
            "orders, or model retraining are used here."
        )


def _render_news_macro_page() -> None:
    """Render the isolated, point-in-time Phase 5 evidence workspace."""

    st.title("ALFRED Trader — News, Events & Macro Intelligence")
    st.warning(
        "RESEARCH ONLY — this evidence is not connected to Entry, Exit, Risk, or trading."
    )
    store = NewsMacroStore(
        os.environ.get("ALFRED_NEWS_MACRO_DB", "data/news_macro.sqlite3")
    )
    snapshot = build_snapshot(store, datetime.now(timezone.utc))
    st.caption(
        f"Point-in-time snapshot as of {snapshot.as_of.isoformat()} · {snapshot.schema_version}"
    )
    events = [
        {
            "Published": item.published_at,
            "Source": item.source,
            "Category": item.category.value,
            "Importance": item.importance.value,
            "Title": item.title,
            "Symbols": ", ".join(item.symbols),
            "Provenance": item.provenance_url,
        }
        for item in snapshot.events[-100:]
    ]
    macro = [
        {
            "Effective": item.effective_at or item.scheduled_at,
            "Category": item.category.value,
            "Value": item.value,
            "Unit": item.unit,
            "Source": item.source,
            "Availability": item.availability.value,
        }
        for item in snapshot.macro[-100:]
    ]
    left, right = st.columns(2)
    with left:
        st.subheader("Recent events")
        st.dataframe(events, width="stretch", hide_index=True)
    with right:
        st.subheader("Macro state / calendar")
        st.dataframe(macro, width="stretch", hide_index=True)
    st.subheader("Source health and coverage")
    st.dataframe(
        [
            {
                "Source": health.source,
                "Reliability": health.reliability.value,
                "Status": health.status.value,
                "Records": health.records_seen,
                "Coverage start": health.coverage_start,
                "Coverage end": health.coverage_end,
                "Error": health.error,
            }
            for health in snapshot.source_health
        ],
        width="stretch",
        hide_index=True,
    )
    st.info(
        "Raw payloads, provenance URLs, fingerprints, and received-time availability "
        "are preserved in the separate news/macro store. Missing data is not zero-filled."
    )


def _render_phase6_page() -> None:
    st.title("ALFRED Trader — On-chain & Narrative Intelligence")
    st.warning("RESEARCH ONLY — no on-chain or narrative record is connected to trading decisions.")
    store = Phase6Store(os.environ.get("ALFRED_PHASE6_DB", "data/phase6_intelligence.sqlite3"))
    snapshot = build_phase6_snapshot(store, datetime.now(timezone.utc))
    st.caption(f"Point-in-time snapshot as of {snapshot.as_of.isoformat()} · {snapshot.schema_version}")
    left, right = st.columns(2)
    with left:
        st.subheader("On-chain observations")
        st.dataframe([
            {"Observed": x.observed_at, "Source": x.source, "Chain": x.chain,
             "Metric": x.metric, "Value": x.value, "Unit": x.unit,
             "Provenance": x.provenance_url, "Availability": x.availability.value}
            for x in snapshot.on_chain[-200:]
        ], width="stretch", hide_index=True)
    with right:
        st.subheader("Narrative trends")
        st.dataframe([
            {"Observed": x.observed_at, "Source": x.source, "Topic": x.topic,
             "Title": x.title, "Engagement": x.engagement, "Provenance": x.provenance_url}
            for x in snapshot.narratives[-200:]
        ], width="stretch", hide_index=True)
    st.subheader("Research features")
    st.dataframe([
        {"Topic": x.topic, "Mentions": x.mentions, "Velocity": x.mention_velocity,
         "Source diversity": x.source_diversity, "Engagement": x.engagement_total,
         "Acceleration": x.acceleration}
        for x in build_narrative_features(snapshot.narratives, as_of=snapshot.as_of)
    ], width="stretch", hide_index=True)
    st.subheader("Source health")
    st.dataframe([
        {"Source": x.source, "Status": x.status.value, "Records": x.records_seen,
         "Coverage start": x.coverage_start, "Coverage end": x.coverage_end, "Error": x.error}
        for x in snapshot.health
    ], width="stretch", hide_index=True)
    st.info("Missing data remains unavailable; whale observations are not ownership claims or directional signals.")


def _render_phase7_page() -> None:
    st.title("ALFRED Trader — New Token & Scam/Rug Research")
    st.warning("RESEARCH ONLY — no wallet connection, signing, trading, or Entry/Exit/Risk integration.")
    store = Phase7Store(os.environ.get("ALFRED_PHASE7_DB", "data/phase7_token_risk.sqlite3"))
    as_of = datetime.now(timezone.utc)
    discovery = build_discovery_snapshot(store, as_of)
    risks = build_scam_risk_snapshot(store, as_of)
    st.caption(f"Point-in-time snapshot as of {as_of.isoformat()} · {discovery.schema_version}")
    st.subheader("New token candidates")
    st.dataframe([
        {"Chain": item.chain, "Token": item.token_address, "Source": item.source,
         "Age (hours)": None if item.token_age_seconds is None else round(item.token_age_seconds / 3600, 2),
         "Market cap": item.market_cap_usd, "FDV": item.fdv_usd,
         "Provenance": item.provenance_url}
        for item in discovery.candidates[-300:]
    ], width="stretch", hide_index=True)
    st.subheader("Liquidity and volume momentum observations")
    st.dataframe([
        {"Chain": item.chain, "Pool": item.pool_address, "DEX": item.dex,
         "Token": item.base_token_address, "Liquidity USD": item.liquidity_usd,
         "24h volume USD": item.volume_24h_usd, "Buys": item.buy_count,
         "Sells": item.sell_count, "Created": item.created_at,
         "Provenance": item.provenance_url}
        for item in discovery.pools[-300:]
    ], width="stretch", hide_index=True)
    st.subheader("Scam/rug risk evidence")
    st.caption("UNKNOWN is not low risk. No token is labeled safe.")
    st.dataframe([
        {"Chain": item.chain, "Token": item.token_address, "Risk level": item.risk_level.value,
         "Risk score": item.risk_score, "Liquidity depth": item.liquidity_depth.value,
         "Holder concentration": item.holder_concentration.value,
         "LP lock/burn": item.lp_lock_or_burn.value,
         "Admin permissions": item.admin_permissions.value,
         "Honeypot indicators": item.honeypot_indicators.value,
         "Reasons": "; ".join(item.reasons), "Provenance": item.provenance_url}
        for item in risks.risks[-300:]
    ], width="stretch", hide_index=True)
    st.subheader("Source health and coverage")
    st.dataframe([
        {"Source": item.source, "Status": item.status.value, "Records": item.records_seen,
         "Coverage start": item.coverage_start, "Coverage end": item.coverage_end,
         "Error": item.error}
        for item in discovery.health
    ], width="stretch", hide_index=True)
    st.info("Social/activity attention is discovery context only and is not proof of legitimacy, safety, or organic demand.")


def _render_phase8_page() -> None:
    st.title("ALFRED Trader — Unified Intelligence & Regime")
    st.warning("RESEARCH ONLY — this context does not change Entry, Exit, Risk, leverage, or execution.")
    if st.button("Refresh current market and derivatives inputs"):
        with st.spinner("Fetching bounded public market data and deriving new Phase 4 feature rows..."):
            result = refresh_current_inputs()
        st.success(
            f"Refresh complete: {result.market.candles_inserted} candle rows and "
            f"{result.derivatives.rows_inserted} derivative feature rows appended."
        )
    snapshot = build_unified_snapshot(
        datetime.now(timezone.utc),
        historical_path=os.environ.get("ALFRED_HISTORICAL_DB", "data/alfred_historical.sqlite3"),
        derivatives_path=os.environ.get("ALFRED_DERIVATIVES_FEATURE_DB", "data/alfred_derivatives_features.sqlite3"),
        news_path=os.environ.get("ALFRED_NEWS_DB", "data/news_macro.sqlite3"),
        phase6_path=os.environ.get("ALFRED_PHASE6_DB", "data/phase6_intelligence.sqlite3"),
        phase7_path=os.environ.get("ALFRED_PHASE7_DB", "data/phase7_token_risk.sqlite3"),
    )
    Phase8Store(os.environ.get("ALFRED_PHASE8_DB", "data/phase8_unified_intelligence.sqlite3")).save_snapshot(snapshot)
    regime = snapshot.regime
    st.subheader(f"Current regime: {regime.overall}")
    st.caption(f"As of {snapshot.as_of.isoformat()} · heuristic confidence: {regime.confidence if regime.confidence is not None else 'UNKNOWN'}")
    st.info(regime.confidence_method)
    st.dataframe([{
        "Dimension": "Trend", "State": regime.trend.value,
    }, {"Dimension": "Volatility", "State": regime.volatility.value},
    {"Dimension": "Liquidity", "State": regime.liquidity.value},
    {"Dimension": "Derivatives positioning", "State": regime.derivatives_positioning.value},
    {"Dimension": "Event/macro risk", "State": regime.event_macro_risk.value}], width="stretch", hide_index=True)
    st.subheader("Supporting evidence")
    st.write(list(regime.reasons) or ["No decisive evidence."])
    st.write(list(regime.evidence))
    st.subheader("Conflicting evidence")
    st.write(list(snapshot.disagreements) or ["No detected conflict among fresh inputs."])
    st.subheader("Domain availability and freshness")
    st.dataframe([{
        "Domain": component.domain, "Availability": component.availability.value,
        "Freshness seconds": component.freshness_seconds, "Quality": component.quality,
        "Confidence": component.confidence, "Unknowns": "; ".join(component.unknowns),
        "Provenance": "; ".join(component.provenance[:3]),
    } for component in (snapshot.market, snapshot.derivatives, snapshot.news_events,
                        snapshot.macro, snapshot.on_chain, snapshot.narrative,
                        snapshot.token_discovery)], width="stretch", hide_index=True)
    st.subheader("Regime transition history")
    transitions = Phase8Store(os.environ.get("ALFRED_PHASE8_DB", "data/phase8_unified_intelligence.sqlite3")).transitions()
    st.dataframe([{
        "As of": item.as_of, "Previous": item.previous_regime,
        "New": item.new_regime, "Reasons": "; ".join(item.reasons),
    } for item in transitions], width="stretch", hide_index=True)
    st.subheader("Unknown inputs")
    st.write(list(snapshot.unknowns) or ["None"])


def _render_phase9_page() -> None:
    st.title("ALFRED Trader — Shadow Trading / Decision Intelligence")
    st.warning("SHADOW ONLY — public read-only data; no authenticated endpoints and no real orders.")
    store = ShadowStore(os.environ.get("ALFRED_PHASE9_DB", "data/phase9_shadow.sqlite3"))
    if st.button("Run one public-data shadow cycle"):
        with st.spinner("Refreshing bounded public inputs and recording immutable decisions..."):
            result = ShadowTradingRunner(store).run_once(
                as_of=datetime.now(timezone.utc), refresh_public_data=True
            )
        st.success(f"Generated {result['generated']} decisions; inserted {result['inserted']} new traces.")
    positions = store.positions()
    st.subheader("Current shadow positions")
    st.dataframe([{
        "Track": item.track.value, "Symbol": item.state.symbol,
        "Direction": item.state.direction.value, "Entry": item.state.entry_price,
        "Current": item.state.current_price, "Remaining": item.state.remaining_position_size,
        "MFE": item.state.mfe, "MAE": item.state.mae,
        "Regime at entry": item.regime_at_entry,
        "Regime transitions": "; ".join(item.regime_transitions),
    } for item in positions], width="stretch", hide_index=True)
    traces = store.traces(limit=200)
    st.subheader("Baseline vs challenger")
    st.dataframe([{
        "Track": item.track.value, "Decisions": item.decisions,
        "Trades": item.trades, "Abstentions": item.abstentions,
        "Context vetoes": item.contextual_vetoes, "Risk vetoes": item.risk_vetoes,
        "Note": item.note,
    } for item in compare_traces(traces)], width="stretch", hide_index=True)
    st.subheader("Latest immutable DecisionTrace records")
    st.dataframe([{
        "Timestamp": item.get("timestamp"), "Symbol": item.get("symbol"),
        "Track": item.get("track"), "Regime": item.get("regime"),
        "Context": item.get("contextual_decision"),
        "Final": item.get("final_shadow_action"),
        "Unavailable": "; ".join(item.get("unavailable_inputs", ())),
        "Reasons": "; ".join(item.get("reasons", ())),
    } for item in traces[:50]], width="stretch", hide_index=True)
    st.caption(f"Immutable traces: {store.trace_count()} · UNKNOWN inputs remain UNKNOWN; no statistical significance is claimed.")


def _render_phase10_page() -> None:
    st.title("ALFRED Trader — Shadow Evidence Lab")
    st.warning("EVIDENCE ONLY — no real orders, no retraining, and no automatic promotion.")
    phase9_path = Path(os.environ.get("ALFRED_PHASE9_DB", "data/phase9_shadow.sqlite3"))
    if not phase9_path.is_file():
        st.warning("Phase 9 decision store is unavailable; the evidence runner cannot start.")
        return
    phase9 = ShadowStore(phase9_path, read_only=True)
    evidence = EvidenceStore(os.environ.get("ALFRED_PHASE10_DB", "data/phase10_shadow_evidence.sqlite3"))
    runner = ShadowEvidenceRunner(evidence=evidence, phase9=phase9)
    health = evidence.health()
    if st.button("Run evidence cycle"):
        result = runner.run_once(as_of=datetime.now(timezone.utc))
        st.success(f"Observed {result['decisions_seen']} decisions; created {result['outcomes_created']} outcomes.")
    st.subheader("Runner health")
    st.json(None if health is None else {
        "state": health.state, "last_heartbeat": health.last_heartbeat.isoformat(),
        "cycles": health.cycles, "decisions_seen": health.decisions_seen,
        "outcomes_created": health.outcomes_created,
    })
    outcomes = evidence.outcomes()
    st.subheader("Baseline vs challenger evidence")
    st.dataframe([item.__dict__ for item in summarize_outcomes(outcomes)], width="stretch", hide_index=True)
    st.subheader("DecisionTrace → outcome records")
    st.dataframe([{
        "Trace": item.trace_id, "Track": item.track.value, "Symbol": item.symbol,
        "Status": item.status.value, "PnL": item.net_pnl, "R": item.r_multiple,
        "MFE": item.mfe, "MAE": item.mae, "Regime": item.regime_at_entry,
        "Quality": "; ".join(filter(None, item.quality_notes)),
    } for item in outcomes[-100:]], width="stretch", hide_index=True)
    st.caption(f"Immutable outcomes: {evidence.outcome_count()} · Frozen windows: {len(evidence.windows())}")


def _render_evolution_lab() -> None:
    """Beginner-facing view over isolated, controlled research memory."""

    st.title("ALFRED Trader — Evolution Lab")
    st.caption(
        "Controlled research memory and experiment governance. This workspace does "
        "not make LONG/SHORT decisions, modify trading models, or place orders."
    )
    database_path = Path(os.environ.get("ALFRED_EVOLUTION_DB", "data/evolution.db"))
    artifact_root = Path(os.environ.get("ALFRED_PHASE3_ARTIFACTS", "artifacts/phase3"))
    try:
        memory = EvolutionMemory(database_path)
        bootstrap_evolution_foundation(
            memory,
            phase3_artifact_root=artifact_root,
            include_demonstration=True,
        )
    except (EvolutionStorageError, OSError, ValueError, KeyError) as exc:
        st.error(f"Evolution memory is unavailable: {exc}")
        st.info(
            "Fail-safe behavior is active: current reference models and the Risk "
            "Engine remain unchanged; no challenger was activated."
        )
        return

    observations = memory.list_observations()
    hypotheses = memory.list_hypotheses()
    experiments = memory.list_experiments()
    candidates = memory.list_candidates()
    registrations = memory.list_component_registrations()
    decisions = memory.list_promotion_decisions()
    experiment_results = memory.list_experiment_results()
    drift_events = memory.list_drift_events()

    champions = tuple(item for item in registrations if item.active)
    challengers = tuple(
        item
        for item in registrations
        if item.status in {CandidateStatus.CHALLENGER, CandidateStatus.SHADOW}
    )
    research_baselines = tuple(
        item for item in registrations if item.status is CandidateStatus.RESEARCH_BASELINE
    )
    active_experiments = tuple(
        item
        for item in experiments
        if item.status
        in {
            ExperimentStatus.BUILDING,
            ExperimentStatus.READY,
            ExperimentStatus.RUNNING,
            ExperimentStatus.VALIDATING,
            ExperimentStatus.CHALLENGER,
            ExperimentStatus.SHADOW,
            ExperimentStatus.PROMOTION_ELIGIBLE,
        }
    )
    active_drift = tuple(item for item in drift_events if item.status.value == "OPEN")

    st.subheader("Status")
    status_columns = st.columns(5)
    status_columns[0].metric("Reference artifacts", len(research_baselines))
    status_columns[1].metric("Active champions", len(champions))
    status_columns[2].metric("Active challengers", len(challengers))
    status_columns[3].metric("Active experiments", len(active_experiments))
    status_columns[4].metric("Open drift alerts", len(active_drift))
    st.info(
        "The Phase 3 models are registered as RESEARCH_BASELINE—not champions. "
        "No Phase 3 challenger earned promotion. All autonomous switches are OFF."
    )

    operations_path = Path(
        os.environ.get(
            "ALFRED_DERIVATIVES_OPERATIONS_DB",
            str(Path(os.environ.get("ALFRED_DERIVATIVES_RAW_ROOT", "data/derivatives_intelligence")) / "operations.sqlite3"),
        )
    )
    operations = ArchiveOperationsStore(operations_path)
    readiness_record = operations.latest_readiness_report(
        DERIVATIVES_READINESS_POLICY_VERSION
    )
    p4b = next((item for item in experiments if item.experiment_id == "E-P4B-0001"), None)
    st.subheader("Derivatives archive readiness")
    st.info(
        "Technical + Derivatives Challenger — DATA ACCUMULATING · training and promotion remain disabled."
    )
    if p4b is not None:
        st.caption(
            f"E-P4B-0001: {p4b.status.value} · "
            f"training_permitted={p4b.configuration.get('training_permitted', False)}"
        )
    if readiness_record is None:
        st.write(
            f"No persisted {DERIVATIVES_READINESS_POLICY_VERSION} report exists yet."
        )
    else:
        payload = readiness_record["payload"]
        st.write(
            f"Policy: {readiness_record['policy_version']} · evaluated {readiness_record['evaluated_at']} · "
            f"full ready: {'YES' if payload.get('full_derivatives_ml_ready') else 'NO'}"
        )
        reasons = payload.get("failed_reasons", [])
        if reasons:
            for reason in reasons[:12]:
                st.write(f"• {reason}")
    archive_alerts = operations.alerts(unacknowledged_only=True, limit=10)
    if archive_alerts:
        st.dataframe(
            [{"Time": item.timestamp, "Severity": item.severity.value, "Event": item.event, "Message": item.message} for item in archive_alerts],
            width="stretch", hide_index=True,
        )

    st.subheader("Observations")
    st.caption(
        "These are factual, non-causal descriptions. An observation does not prove "
        "why a model behaved this way."
    )
    if observations:
        st.dataframe(
            [
                {
                    "ID": item.observation_id,
                    "Component": item.component,
                    "Category": item.category,
                    "Severity": item.severity.value,
                    "Summary": item.summary,
                    "Source": item.source,
                }
                for item in reversed(observations)
            ],
            width="stretch",
            hide_index=True,
        )

    st.subheader("Hypotheses")
    if hypotheses:
        st.dataframe(
            [
                {
                    "ID": item.hypothesis_id,
                    "Statement": item.statement,
                    "Target component": item.target_component,
                    "Status": item.status.value,
                    "Priority": item.priority_score,
                }
                for item in hypotheses
            ],
            width="stretch",
            hide_index=True,
        )
    st.caption("A hypothesis is a testable proposition—not accepted truth.")

    st.subheader("Experiments")
    st.dataframe(
        [
            {
                "ID": item.experiment_id,
                "Hypothesis": item.hypothesis_id,
                "Status": item.status.value,
                "Candidate": item.candidate_version,
                "Result": (
                    "DEMONSTRATION_ONLY"
                    if item.demonstration_only
                    else "planned" if item.status is ExperimentStatus.PLANNED else "stored"
                ),
            }
            for item in experiments
        ],
        width="stretch",
        hide_index=True,
    )

    with st.expander("Current research priorities and implementation status"):
        st.dataframe(
            [
                {
                    "Rank": item.rank,
                    "Priority": item.title,
                    "Score": item.score,
                    "Why": "; ".join(item.reasons),
                    "Status": item.implementation_status,
                }
                for item in rank_current_priorities()
            ],
            width="stretch",
            hide_index=True,
        )
        st.caption(
            "Ranking preserves the documented research order. Perpetual funding/mark "
            "accounting and mark-to-market equity are implemented Phase 4A foundations; "
            "the remaining items are still research plans and are not started automatically."
        )

    st.subheader("Memory")
    rejected_tab, history_tab, research_tab, audit_tab = st.tabs(
        ("Rejected", "Historical experiments", "Research items", "Audit")
    )
    with rejected_tab:
        rejected = [
            item
            for item in experiments
            if item.status in {ExperimentStatus.REJECTED, ExperimentStatus.FAILED}
        ]
        if rejected:
            st.dataframe(
                [
                    {
                        "Experiment": item.experiment_id,
                        "Status": item.status.value,
                        "Demonstration only": item.demonstration_only,
                    }
                    for item in rejected
                ],
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No rejected experiment records are stored yet.")
    with history_tab:
        st.dataframe(
            [
                {
                    "Experiment": item.experiment_id,
                    "Status": item.status.value,
                    "Target": item.target_component,
                    "Created": item.created_at,
                }
                for item in experiments
            ],
            width="stretch",
            hide_index=True,
        )
    with research_tab:
        research_items = memory.list_research_items()
        if research_items:
            st.dataframe(
                [
                    {
                        "ID": item.research_id,
                        "Title": item.title,
                        "Reliability": item.reliability_grade.value,
                        "Source": item.source_reference,
                    }
                    for item in research_items
                ],
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption(
                "research_provider_not_configured — no source was fabricated or substituted."
            )
    with audit_tab:
        st.dataframe(
            [
                {
                    "Time": item.timestamp,
                    "Event": item.event_type.value,
                    "Entity": item.entity_id,
                    "Actor": item.actor.value,
                    "Reason": item.reason,
                }
                for item in memory.list_audit_events()[-100:]
            ],
            width="stretch",
            hide_index=True,
        )

    st.subheader("Candidate detail")
    if candidates:
        selected_id = st.selectbox(
            "Candidate",
            tuple(item.candidate_id for item in candidates),
            key="evolution-candidate",
        )
        candidate = next(item for item in candidates if item.candidate_id == selected_id)
        candidate_decisions = [item for item in decisions if item.candidate_id == selected_id]
        candidate_experiment = next(
            (
                item
                for item in experiments
                if item.experiment_id == candidate.experiment_id
            ),
            None,
        )
        candidate_results = [
            item
            for item in experiment_results
            if item.experiment_id == candidate.experiment_id
        ]
        st.write(f"**Why created / configuration:** {dict(candidate.configuration)}")
        details = st.columns(4)
        details[0].metric("Component", candidate.component_type.value)
        details[1].metric("Status", candidate.status.value)
        details[2].metric("Experiment", candidate.experiment_id)
        details[3].metric("Version", candidate.version)
        if candidate_experiment is not None:
            st.write(
                f"**Baseline:** {candidate_experiment.baseline_version}  \n"
                f"**Candidate:** {candidate_experiment.candidate_version}"
            )
            st.dataframe(
                [
                    {
                        "Train": candidate_experiment.train_period,
                        "Calibration": candidate_experiment.calibration_period,
                        "Validation": candidate_experiment.validation_period,
                        "Untouched test": candidate_experiment.untouched_test_period,
                    }
                ],
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption(
                "This is a frozen historical Phase 3 research reference; its original "
                "periods and metrics remain in the stored artifact metadata/results."
            )
        if candidate_results:
            latest_result = candidate_results[-1]
            st.write("**Stored result metrics**")
            st.json(latest_result.metric_values())
        if candidate_decisions:
            latest = candidate_decisions[-1]
            st.write(
                f"**Decision:** {latest.decision.value} · "
                f"eligible: {'yes' if latest.eligible else 'no'}"
            )
            st.write("**Passed gates:** " + (", ".join(latest.passed_gates) or "none"))
            st.write("**Failed gates:** " + (", ".join(latest.failed_gates) or "none"))
            for reason in latest.reasons:
                st.write(f"• {reason}")
        if candidate.demonstration_only:
            st.warning("DEMONSTRATION_ONLY — synthetic values are not research evidence.")

    if st.button("Run manual inventory cycle"):
        cycle_service = EvolutionCycleService(memory)
        cycle = cycle_service.start()
        completed = cycle_service.finish(
            cycle.cycle_id,
            observations_created=0,
            hypotheses_created=0,
            experiments_created=0,
        )
        st.success(
            f"Manual cycle {completed.cycle_id} completed. It created no model, "
            "candidate, promotion, code change, or trading action."
        )

    with st.expander("Protected Constitution and autonomy"):
        st.write(
            "Risk limits, Risk Engine veto, hard-stop precedence, credential and "
            "withdrawal rules, live enable control, point-in-time integrity, validation, "
            "and audit requirements cannot be changed by experiments."
        )
        st.code(
            "automatic_diagnostics = false\n"
            "automatic_research = false\n"
            "automatic_hypothesis_generation = false\n"
            "automatic_candidate_build = false\n"
            "automatic_training = false\n"
            "automatic_shadow = false\n"
            "automatic_promotion = false\n"
            "automatic_code_change = false\n"
            "automatic_live_trading_change = false",
            language="text",
        )
    st.warning(
        "The Evolution Engine searches for repeatable evidence and retains failures. "
        "It is not designed to make historical equity curves continuously improve."
    )


def _render_backtest_page() -> None:
    st.title("ALFRED Trader — Historical Backtest")
    st.caption(
        "A point-in-time simulation using the same features, decisions, and Risk Engine "
        "as paper mode. Historical results are not a promise of future performance."
    )

    today = date.today()
    market_type = st.radio(
        "Market",
        ("SPOT", "PERPETUAL"),
        horizontal=True,
        help=(
            "PERPETUAL uses Binance public USD-M perpetual trade candles, separate "
            "mark-price candles, realized funding cash flows, and isolated-margin "
            "accounting. It never falls back to spot data."
        ),
    )
    with st.form("backtest-form"):
        first = st.columns(4)
        symbol = first[0].selectbox("Symbol", ("BTCUSDT", "ETHUSDT", "SOLUSDT"))
        timeframe = first[1].selectbox("Timeframe", ("5m", "15m", "1h", "4h"), index=1)
        start_date = first[2].date_input("Start date (UTC)", value=today - timedelta(days=7))
        end_date = first[3].date_input(
            "End date (UTC, exclusive)", value=today
        )

        second = st.columns(4)
        starting_equity = second[0].number_input(
            "Starting equity (USDT)", min_value=100.0, value=10_000.0, step=100.0
        )
        risk_pct = second[1].slider(
            "Risk per trade", min_value=0.10, max_value=0.50, value=0.50, step=0.05
        )
        fee_type = second[2].selectbox("Fill fee assumption", ("taker", "maker"))
        delay_bars = second[3].number_input(
            "Execution delay (bars)", min_value=1, max_value=10, value=1, step=1
        )
        strategy_options = (
            ("Baseline A", "Challenger B", "Challenger C")
            if market_type == "SPOT"
            else ("Baseline A-Perp", "Challenger B-Perp")
        )
        strategy_variant = st.selectbox(
            "Research strategy",
            strategy_options,
            help=(
                "Baseline A remains frozen. The Perp variant changes only market data "
                "and accounting. Challenger B-Perp keeps frozen entries and reuses the "
                "adaptive Exit Brain; no perpetual ML retraining occurs in Phase 4A."
            ),
        )

        with st.expander("Trading-cost assumptions"):
            costs = st.columns(4)
            maker_fee_bps = costs[0].number_input(
                "Maker fee (bps)", min_value=0.0, value=2.0, step=0.5
            )
            taker_fee_bps = costs[1].number_input(
                "Taker fee (bps)", min_value=0.0, value=5.0, step=0.5
            )
            spread_bps = costs[2].number_input(
                "Round-trip spread (bps)", min_value=0.0, value=2.0, step=0.5
            )
            slippage_bps = costs[3].number_input(
                "Slippage per fill (bps)", min_value=0.0, value=1.0, step=0.5
            )
            st.caption(
                "These are generic configurable assumptions, not a claim about current "
                "Binance fees. PERPETUAL mode additionally applies each supplied "
                "historical funding event as a real cash flow."
            )

        submitted = st.form_submit_button("Run Backtest", type="primary")

    if submitted:
        st.session_state.pop("backtest_result", None)
        st.session_state.pop("backtest_dataset_metadata", None)
        start = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
        end = datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc)
        history_path = Path(
            os.environ.get("ALFRED_HISTORY_DB", "data/alfred_historical.sqlite3")
        )
        try:
            assumptions = CostAssumptions(
                maker_fee_rate=maker_fee_bps / 10_000,
                taker_fee_rate=taker_fee_bps / 10_000,
                spread_bps=spread_bps,
                slippage_bps=slippage_bps,
            )
            run_config = BacktestConfig(
                symbol=symbol,
                timeframe=timeframe,
                start=start,
                end=end,
                starting_equity=starting_equity,
                risk_per_trade=risk_pct / 100,
                execution_delay_bars=int(delay_bars),
                fee_type=fee_type,
                costs=assumptions,
                market_type=market_type,
            )
            with st.spinner("Loading validated candles and running chronologically…"):
                dataset_metadata = ()
                if market_type == "SPOT":
                    candle_data = HistoricalDataService(history_path).get_candles(
                        symbol, timeframe, start, end
                    )
                else:
                    derivatives_path = Path(
                        os.environ.get(
                            "ALFRED_DERIVATIVES_DB",
                            "data/alfred_derivatives.sqlite3",
                        )
                    )
                    derivatives = DerivativesHistoricalDataService(
                        derivatives_path
                    ).get_bundle(symbol, timeframe, start, end)
                    candle_data = derivatives.perpetual_candles
                    dataset_metadata = derivatives.datasets

                position_manager = None
                if strategy_variant in ("Challenger B", "Challenger B-Perp", "Challenger C"):
                    bundle = _load_phase3_bundle()
                    exit_brain = AdaptiveExitBrain(
                        bundle.exit_model,
                        config=bundle.exit_policy,
                        current_entry_probability_provider=(
                            bundle.entry_model.current_direction_probability
                        ),
                    )
                    position_manager = exit_brain

                if market_type == "PERPETUAL":
                    result = PerpetualBacktestEngine(
                        run_config,
                        position_manager=position_manager,
                    ).run(
                        candle_data,
                        mark_price_candles=derivatives.mark_price_candles,
                        funding_rates=derivatives.funding_rates,
                    )
                elif strategy_variant == "Baseline A":
                    result = BacktestEngine(run_config).run(candle_data)
                elif strategy_variant == "Challenger B":
                    result = ChallengerBEngine(
                        run_config, position_manager=position_manager
                    ).run(candle_data)
                else:
                    ml_entry = MLEntryDecisionMaker(
                        bundle.entry_model,
                        policy=EntryPolicy(bundle.entry_policy),
                    )
                    result = ChallengerCEngine(
                        run_config,
                        position_manager=position_manager,
                        ml_entry_decision_maker=ml_entry,
                    ).run(candle_data)
            st.session_state["backtest_result"] = result
            st.session_state["backtest_candle_count"] = len(candle_data)
            st.session_state["backtest_dataset_metadata"] = dataset_metadata
        except (
            HistoricalDataError,
            BacktestDataError,
            ValueError,
            FileNotFoundError,
            KeyError,
            RuntimeError,
        ) as exc:
            st.error(f"Backtest could not run: {exc}")

    result = st.session_state.get("backtest_result")
    if result is not None and result.config.market_type != market_type:
        result = None
    if result is None:
        st.info(
            "Choose a completed UTC interval and select Run Backtest. Candles are cached "
            "in a SQLite database separate from the paper-trade journal."
        )
        return

    metrics = result.metrics
    is_perpetual = result.config.market_type == "PERPETUAL"
    st.subheader("Result")
    result_columns = st.columns(6)
    result_columns[0].metric("Total return", f"{metrics.total_return_pct:.2%}")
    result_columns[1].metric("Net PnL", f"${metrics.net_pnl:,.2f}")
    result_columns[2].metric("Trades", f"{metrics.trade_count}")
    result_columns[3].metric(
        "Win rate", f"{metrics.win_rate:.1%}" if metrics.win_rate is not None else "N/A"
    )
    displayed_drawdown = (
        metrics.mark_to_market_max_drawdown
        if is_perpetual and metrics.mark_to_market_max_drawdown is not None
        else metrics.max_drawdown
    )
    result_columns[4].metric(
        "Mark-to-market drawdown" if is_perpetual else "Max drawdown",
        f"{displayed_drawdown:.2%}",
    )
    result_columns[5].metric(
        "Profit factor",
        f"{metrics.profit_factor:.2f}" if metrics.profit_factor is not None else "N/A",
    )
    st.write(
        "**Sharpe:** "
        + (
            f"{metrics.sharpe_ratio:.2f}"
            if metrics.sharpe_ratio is not None
            else "N/A — requires at least five trades and a valid 30+ bar sample"
        )
    )
    st.caption(
        f"Strategy: {result.strategy_variant}"
        + (
            f" · models: {', '.join(result.model_versions)}"
            if result.model_versions
            else " · deterministic frozen baseline"
        )
    )

    st.subheader("Costs")
    cost_columns = st.columns(6 if is_perpetual else 4)
    cost_columns[0].metric("Fees", f"${metrics.total_fees:,.2f}")
    cost_columns[1].metric(
        "Estimated slippage", f"${metrics.total_estimated_slippage:,.2f}"
    )
    cost_columns[2].metric(
        "Estimated spread", f"${sum(trade.spread_cost for trade in result.trades):,.2f}"
    )
    if is_perpetual:
        cost_columns[3].metric("Funding paid", f"${metrics.total_funding_paid:,.2f}")
        cost_columns[4].metric(
            "Funding received", f"${metrics.total_funding_received:,.2f}"
        )
        cost_columns[5].metric("Net funding", f"${metrics.net_funding:,.2f}")
    else:
        cost_columns[3].metric("Funding", result.integrity.funding)

    if is_perpetual:
        st.subheader("Perpetual account and liquidation safety")
        futures_columns = st.columns(4)
        futures_columns[0].metric("Liquidations", metrics.liquidation_count)
        futures_columns[1].metric(
            "Maximum margin utilization",
            (
                f"{metrics.maximum_margin_utilization:.1%}"
                if metrics.maximum_margin_utilization is not None
                else "N/A"
            ),
        )
        futures_columns[2].metric(
            "Average liquidation buffer",
            (
                f"{metrics.average_liquidation_buffer:.1%}"
                if metrics.average_liquidation_buffer is not None
                else "N/A"
            ),
        )
        futures_columns[3].metric(
            "Minimum liquidation buffer",
            (
                f"{metrics.minimum_liquidation_buffer:.1%}"
                if metrics.minimum_liquidation_buffer is not None
                else "N/A"
            ),
        )
        st.caption(
            "Liquidation prices use the disclosed approximated maintenance-margin "
            "model; they are not exact historical Binance liquidation quotes."
        )

    if "adaptive" in result.strategy_variant:
        st.subheader("Adaptive position management")
        adaptive_columns = st.columns(5)
        adaptive_columns[0].metric(
            "MFE capture",
            (
                f"{metrics.average_mfe_capture_ratio:.1%}"
                if metrics.average_mfe_capture_ratio is not None
                else "N/A"
            ),
        )
        adaptive_columns[1].metric(
            "Profit giveback", f"${metrics.total_profit_giveback:,.2f}"
        )
        adaptive_columns[2].metric("Partial exits", metrics.partial_exit_count)
        adaptive_columns[3].metric("Stop moves", metrics.stop_move_count)
        adaptive_columns[4].metric(
            "Risk vetoes", metrics.risk_engine_veto_count
        )
        if metrics.exit_action_counts:
            st.caption(
                "Position actions: "
                + " · ".join(
                    f"{action} {count}"
                    for action, count in metrics.exit_action_counts
                )
            )

    st.subheader("Comparison")
    st.dataframe(
        [
            {
                "Series": "Strategy",
                "Return": metrics.total_return_pct,
                "Max drawdown": displayed_drawdown,
            },
            {
                "Series": "Buy & hold (raw, no costs)",
                "Return": result.benchmark.total_return_pct,
                "Max drawdown": result.benchmark.max_drawdown,
            },
        ],
        width="stretch",
        hide_index=True,
        column_config={
            "Return": st.column_config.NumberColumn(format="percent"),
            "Max drawdown": st.column_config.NumberColumn(format="percent"),
        },
    )

    st.subheader(
        "Mark-to-market equity curve" if is_perpetual else "Realized-equity curve"
    )
    equity_frame = pd.DataFrame(
        {
            "timestamp": [point.timestamp for point in result.equity_curve],
            "equity": [point.equity for point in result.equity_curve],
        }
    ).set_index("timestamp")
    st.line_chart(equity_frame, y="equity")
    if is_perpetual:
        st.caption(
            "Wallet balance plus mark-price unrealized PnL, including settled funding. "
            "Execution fills still use the separate perpetual trade price."
        )
    else:
        st.caption(
            "The spot curve changes when trades close; open-position mark-to-market "
            "swings are not included in this legacy comparison metric."
        )

    st.subheader("Trades")
    if result.trades:
        st.dataframe(_backtest_trade_rows(result.trades), width="stretch", hide_index=True)
    else:
        st.caption("The strategy completed no trades in this interval.")
    st.download_button(
        "Download trade journal CSV",
        data=trades_to_csv(result.trades),
        file_name=(
            f"alfred_{result.config.symbol}_{result.config.timeframe}_"
            f"{result.config.market_type.lower()}_backtest.csv"
        ),
        mime="text/csv",
    )

    with st.expander("Advanced: integrity and assumptions"):
        st.code(integrity_to_text(result.integrity), language="text")
        st.write(
            f"Validated candles: {st.session_state.get('backtest_candle_count', 0):,} · "
            f"Market: {result.config.market_type} · "
            f"Execution delay: {result.config.execution_delay_bars} bar(s) · "
            f"Fee type: {result.config.fee_type}"
        )
        dataset_rows = _derivatives_dataset_rows(
            st.session_state.get("backtest_dataset_metadata", ())
        )
        if dataset_rows:
            st.caption("Immutable derivatives datasets used by this run")
            st.dataframe(dataset_rows, width="stretch", hide_index=True)
        if result.events:
            st.dataframe(
                [
                    {
                        "Timestamp": event.timestamp,
                        "Event": event.event_type,
                        "Message": event.message,
                    }
                    for event in result.events[-100:]
                ],
                width="stretch",
                hide_index=True,
            )


def main() -> None:
    st.set_page_config(page_title="ALFRED Trader", page_icon="📈", layout="wide")
    with st.sidebar:
        workspace = st.radio(
            "Workspace",
            (
                "Market & Paper",
                "Historical Backtest",
                "Derivatives",
                "News & Macro",
                "On-chain & Narrative",
                "New Token & Scam Risk",
                "Unified Intelligence & Regime",
                "Shadow Trading / Decision Intelligence",
                "Shadow Evidence Lab",
                "Research Dashboard v0.11",
                "Evolution Lab",
            ),
        )
    if workspace == "Research Dashboard v0.11":
        from alfred_trader.phase10.dashboard_ui import render_research_dashboard
        render_research_dashboard()
        return
    if workspace == "Historical Backtest":
        _render_backtest_page()
        return
    if workspace == "Derivatives":
        _render_derivatives_page()
        return
    if workspace == "News & Macro":
        _render_news_macro_page()
        return
    if workspace == "On-chain & Narrative":
        _render_phase6_page()
        return
    if workspace == "New Token & Scam Risk":
        _render_phase7_page()
        return
    if workspace == "Unified Intelligence & Regime":
        _render_phase8_page()
        return
    if workspace == "Shadow Trading / Decision Intelligence":
        _render_phase9_page()
        return
    if workspace == "Shadow Evidence Lab":
        _render_phase10_page()
        return
    if workspace == "Evolution Lab":
        _render_evolution_lab()
        return

    st.title("ALFRED Trader — Market & Paper")
    st.caption("Clear market guidance and local simulation only. Real orders are never sent.")

    with st.sidebar:
        st.header("Settings")
        mode = st.selectbox("Mode", ["DEMO", "LIVE DATA (read-only)"])
        symbol = st.selectbox("Symbol", DEMO_SYMBOLS)
        timeframe = st.selectbox("Timeframe", DEMO_TIMEFRAMES, index=1)
        equity = st.number_input(
            "Account equity (USDT)", min_value=100.0, value=10_000.0, step=100.0
        )
        risk_pct = (
            st.slider(
                "Risk per trade", min_value=0.10, max_value=0.50, value=0.50, step=0.05
            )
            / 100
        )
        drawdown = (
            st.slider(
                "Current drawdown", min_value=0.0, max_value=10.0, value=0.0, step=0.5
            )
            / 100
        )
        paper_enabled = st.checkbox("Enable paper trading", value=True)
        st.caption("Paper mode writes simulated trades to a local SQLite journal.")

    try:
        if mode == "DEMO":
            market_data = get_demo_market_data(symbol, timeframe)
        else:
            market_data = BinancePublicMarketData().fetch_market_data(
                symbol, timeframe, limit=200
            )
        snapshot = build_market_snapshot(market_data)
    except (MarketDataError, ValueError) as exc:
        st.error(f"Market data unavailable: {exc}")
        st.info("No demo data was substituted. Select DEMO explicitly if you want sample data.")
        st.stop()

    idea = make_trade_idea(snapshot)
    risk = assess_risk(
        idea,
        equity=equity,
        requested_risk_pct=risk_pct,
        volatility=snapshot.volatility,
        current_drawdown=drawdown,
    )

    db_path = Path(os.environ.get("ALFRED_PAPER_DB", "data/alfred_paper.sqlite3"))
    journal = PaperJournal(db_path)
    mode_label = "DEMO DATA" if mode == "DEMO" else "LIVE DATA — READ ONLY"
    st.success(
        f"Market status: ready · {mode_label} · {snapshot.data_source} · "
        f"updated {snapshot.timestamp:%Y-%m-%d %H:%M} UTC"
    )

    action_icon = {
        Action.LONG: "🟢",
        Action.SHORT: "🔴",
        Action.WAIT: "⚪",
    }[idea.action]

    with st.container(border=True):
        st.subheader(f"{action_icon} {idea.action.value} — {idea.symbol} · {timeframe}")
        top_columns = st.columns(4)
        top_columns[0].metric("Current price", _price(snapshot.price))
        top_columns[1].metric("Confidence", f"{idea.confidence:.0%}")
        top_columns[2].metric(
            "Leverage", f"{risk.approved_leverage}x" if risk.approved else "REJECTED"
        )
        top_columns[3].metric("Account risk", f"{risk.account_risk_pct:.2%}")

        detail_columns = st.columns(4)
        detail_columns[0].metric("Entry", _price(idea.entry))
        detail_columns[1].metric("Stop", _price(idea.stop))
        detail_columns[2].metric("Dollar risk", f"${risk.dollar_risk:,.2f}")
        detail_columns[3].metric("Position notional", f"${risk.position_notional:,.2f}")

        target_text = " · ".join(
            f"TP{index}: {_price(target)}" for index, target in enumerate(idea.targets, start=1)
        )
        st.write(f"**Targets:** {target_text or 'None while waiting'}")
        st.write(f"**Required margin:** ${risk.required_margin:,.2f}")
        if idea.signal_expiry is not None:
            st.caption(f"Signal expires: {idea.signal_expiry:%Y-%m-%d %H:%M} UTC")

        if idea.action == Action.WAIT:
            st.info("No position is proposed. Waiting is an active risk decision.")
        elif not risk.approved:
            st.error("The Risk Engine rejected this trade. No paper position can be opened.")

    explanation_columns = st.columns(3)
    with explanation_columns[0]:
        st.subheader("Why?")
        for reason in idea.reasons:
            st.write(f"• {reason}")
    with explanation_columns[1]:
        st.subheader("Why this leverage?")
        for reason in risk.reasons:
            st.write(f"• {reason}")
    with explanation_columns[2]:
        st.subheader("What invalidates it?")
        if idea.action == Action.WAIT:
            st.write("A fresh score above 62 or below 38 would create a directional setup.")
        else:
            st.write(f"The idea is invalid if price reaches the stop at {_price(idea.stop)}.")
            st.write("The signal also expires if it is not acted on before the time shown above.")

    st.divider()
    st.subheader("Paper trading")
    if not paper_enabled:
        st.info("Paper trading is disabled. Market analysis remains read-only.")
    else:
        if idea.action != Action.WAIT and risk.approved:
            if st.button("Open simulated position", type="primary"):
                try:
                    opened = journal.open_position(
                        idea,
                        risk,
                        timeframe=timeframe,
                        entry_price=snapshot.price,
                    )
                    st.success(f"Opened paper trade #{opened.id}. No exchange order was sent.")
                except ValueError as exc:
                    st.error(str(exc))

        open_trades = journal.list_open(symbol=symbol)
        if open_trades:
            st.write("**Open positions for this symbol**")
            evaluation_data = _closed_market_data(market_data)
            phase3_bundle: Phase3ModelBundle | None = None
            phase3_error: str | None = None
            try:
                phase3_bundle = _load_phase3_bundle()
            except (FileNotFoundError, KeyError, ValueError, TypeError) as exc:
                phase3_error = str(exc)
            for trade in open_trades:
                columns = st.columns([3, 2, 2, 2])
                columns[0].write(
                    f"#{trade.id} · {trade.action.value} · entry {_price(trade.entry_price)}"
                )
                columns[1].write(f"Stop {_price(trade.stop_price)}")
                columns[2].write(f"Notional ${trade.position_notional:,.2f}")
                if columns[3].button("Close at current price", key=f"close-{trade.id}"):
                    closed = journal.close_position(
                        trade.id, snapshot.price, reason="MANUAL"
                    )
                    st.success(
                        f"Closed paper trade #{closed.id}; realized PnL "
                        f"${closed.realized_pnl:,.2f}."
                    )
                    st.rerun()

                if phase3_bundle is not None and evaluation_data is not None:
                    evaluation_snapshot = build_market_snapshot(evaluation_data)
                    if evaluation_snapshot.timestamp >= trade.entry_timestamp:
                        latest = evaluation_data.candles[-1]
                        journal.update_extremes(
                            trade.id, high=latest.high, low=latest.low
                        )
                        state = journal.build_position_state(
                            trade.id,
                            current_price=evaluation_snapshot.price,
                            evaluated_at=evaluation_snapshot.timestamp,
                            current_confidence=idea.confidence,
                        )
                        exit_brain = AdaptiveExitBrain(
                            phase3_bundle.exit_model,
                            config=phase3_bundle.exit_policy,
                            current_entry_probability_provider=(
                                phase3_bundle.entry_model.current_direction_probability
                            ),
                            audit_logger=_paper_inference_audit(),
                        )
                        position_decision = exit_brain(
                            state, evaluation_data, evaluation_snapshot
                        )
                        position_risk = assess_position_management(
                            state, position_decision
                        )
                        journal.log_position_decision(
                            trade.id, position_decision, applied=False
                        )
                        with st.container(border=True):
                            st.write(
                                f"**Current AI position action: "
                                f"{position_decision.action.value.replace('_', ' ')}**"
                            )
                            detail = st.columns(4)
                            detail[0].metric(
                                "Continuation",
                                (
                                    f"{position_decision.continuation_probability:.0%}"
                                    if position_decision.continuation_probability is not None
                                    else "N/A"
                                ),
                            )
                            detail[1].metric(
                                "Retracement",
                                (
                                    f"{position_decision.retracement_probability:.0%}"
                                    if position_decision.retracement_probability is not None
                                    else "N/A"
                                ),
                            )
                            detail[2].metric(
                                "Expected remaining return",
                                (
                                    f"{position_decision.expected_remaining_return:.2%}"
                                    if position_decision.expected_remaining_return is not None
                                    else "N/A"
                                ),
                            )
                            detail[3].metric(
                                "Current stop",
                                _price(position_decision.new_stop or state.current_stop),
                            )
                            for reason in position_decision.human_readable_reasons:
                                st.write(f"• {reason}")
                            if not position_risk.approved:
                                st.error(
                                    "Risk Engine veto: "
                                    + " ".join(position_risk.reasons)
                                )
                            with st.expander("Advanced model information"):
                                st.write(
                                    f"Model: `{position_decision.model_version}` · "
                                    f"features: `{position_decision.feature_version}`"
                                )
                                st.write(
                                    "Uncertainty: "
                                    + (
                                        f"{position_decision.uncertainty:.1%}"
                                        if position_decision.uncertainty is not None
                                        else "N/A"
                                    )
                                )
                                if position_decision.primary_features:
                                    st.write(
                                        "Most influential model features "
                                        "(association, not causation): "
                                        + ", ".join(
                                            name
                                            for name, _ in position_decision.primary_features
                                        )
                                    )
                            st.caption(
                                "Recommendation logged for paper research only; no real "
                                "or automatic exchange order was placed."
                            )
                    else:
                        st.caption(
                            "The Position Brain will evaluate this trade after the next "
                            "fully closed candle."
                        )
                elif phase3_error:
                    st.caption(
                        "Phase 3 model bundle is not loaded; paper position remains "
                        f"manual. Details: {phase3_error}"
                    )

        recent = journal.list_recent(limit=20)
        if recent:
            st.write("**Recent paper trades**")
            st.dataframe(_trade_rows(recent), width="stretch", hide_index=True)
        else:
            st.caption("No paper trades have been logged yet.")

    with st.expander("Technical details"):
        st.json(
            {
                "mode": mode,
                "source": snapshot.data_source,
                "candles": snapshot.candle_count,
                "24h_quote_volume": snapshot.volume_24h,
                "return_1": snapshot.return_1,
                "ema_fast": snapshot.ema_fast,
                "ema_slow": snapshot.ema_slow,
                "rsi": snapshot.rsi,
                "atr": snapshot.atr,
                "rolling_volatility": snapshot.volatility,
                "volume_change": snapshot.volume_change,
                "trend": snapshot.regime,
                "technical_score": snapshot.technical_score,
                "requested_leverage": idea.requested_leverage,
                "risk_approved": risk.approved,
            }
        )

    st.warning(
        "Paper and backtest modes only. This application has no authenticated trading "
        "connector, no API-key order flow, and no withdrawal capability."
    )


if __name__ == "__main__":
    main()
