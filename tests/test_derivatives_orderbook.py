from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from alfred_trader.derivatives.events import DataQualityStatus
from alfred_trader.derivatives.orderbook import (
    BookSyncState,
    LocalOrderBook,
    OrderBookError,
    OrderBookUnavailableError,
    parse_binance_depth_diff,
    parse_binance_depth_snapshot,
    replay_order_book,
)


UTC = timezone.utc
EVENT_TIME = datetime(2026, 9, 23, 9, 0, tzinfo=UTC)
RECEIVED = EVENT_TIME + timedelta(milliseconds=25)


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1_000)


def _snapshot(
    *,
    update_id: int = 100,
    bids: list[list[str]] | None = None,
    asks: list[list[str]] | None = None,
):
    return parse_binance_depth_snapshot(
        {
            "lastUpdateId": update_id,
            "E": _ms(EVENT_TIME),
            "T": _ms(EVENT_TIME - timedelta(milliseconds=1)),
            "symbol": "BTCUSDT",
            "bids": bids or [["100.00", "2"], ["99.99", "3"]],
            "asks": asks or [["100.02", "1"], ["100.03", "4"]],
        },
        symbol="btcusdt",
        received_time=RECEIVED,
    )


def _diff(
    first: int,
    final: int,
    previous: int,
    *,
    bids: list[list[str]] | None = None,
    asks: list[list[str]] | None = None,
    offset_ms: int = 50,
):
    event = EVENT_TIME + timedelta(milliseconds=offset_ms)
    return parse_binance_depth_diff(
        {
            "e": "depthUpdate",
            "E": _ms(event),
            "T": _ms(event - timedelta(milliseconds=1)),
            "s": "BTCUSDT",
            "U": first,
            "u": final,
            "pu": previous,
            "b": bids or [],
            "a": asks or [],
        },
        received_time=event + timedelta(milliseconds=25),
    )


def test_binance_depth_parsers_preserve_sequence_clocks_and_side_levels():
    snapshot = _snapshot()
    update = _diff(101, 102, 100, bids=[["100.00", "5"]])

    assert snapshot.last_update_id == 100
    assert snapshot.metadata.sequence == 100
    assert snapshot.metadata.point_in_time_available_at == RECEIVED
    assert snapshot.metadata.quality_status is DataQualityStatus.VALID
    assert update.first_update_id == 101
    assert update.final_update_id == 102
    assert update.previous_final_update_id == 100
    assert update.bids[0].price == 100.0
    assert update.bids[0].quantity == 5.0


def test_snapshot_without_source_event_clock_is_explicitly_partial():
    snapshot = parse_binance_depth_snapshot(
        {"lastUpdateId": 10, "bids": [["100", "1"]], "asks": [["101", "1"]]},
        symbol="BTCUSDT",
        received_time=RECEIVED,
    )
    assert snapshot.metadata.quality_status is DataQualityStatus.PARTIAL
    assert snapshot.metadata.event_time == RECEIVED


def test_snapshot_discards_stale_diff_then_requires_first_event_to_bridge():
    book = LocalOrderBook("BTCUSDT")
    book.buffer_update(_diff(90, 99, 89))
    book.buffer_update(_diff(98, 102, 97, bids=[["100", "5"]]))
    result = book.apply_snapshot(_snapshot())

    assert result.state is BookSyncState.SYNCHRONIZED
    assert result.applied
    assert book.last_update_id == 102
    assert book.current_book().bids[0].quantity == 5.0


def test_first_buffered_event_that_does_not_bridge_requires_resync():
    book = LocalOrderBook("BTCUSDT")
    book.buffer_update(_diff(103, 104, 102))
    result = book.apply_snapshot(_snapshot())

    assert result.state is BookSyncState.RESYNC_REQUIRED
    assert result.quality_status is DataQualityStatus.GAP_DETECTED
    with pytest.raises(OrderBookUnavailableError):
        book.current_book()


def test_subsequent_usdm_continuity_uses_previous_final_update_id():
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot())
    assert book.apply_update(_diff(101, 102, 100)).applied

    # USD-M may advance U by more than one while pu still chains exactly to
    # the previous event's u. This is valid venue sequencing.
    assert book.apply_update(_diff(104, 105, 102)).applied

    second = LocalOrderBook("BTCUSDT")
    second.apply_snapshot(_snapshot())
    second.apply_update(_diff(101, 102, 100))
    out_of_order = second.apply_update(_diff(101, 103, 100))
    assert out_of_order.state is BookSyncState.RESYNC_REQUIRED
    assert out_of_order.quality_status is DataQualityStatus.OUT_OF_ORDER


def test_duplicate_diff_is_discarded_without_mutating_book():
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot())
    book.apply_update(_diff(101, 102, 100, bids=[["100", "5"]]))
    before = book.current_book()
    result = book.apply_update(_diff(101, 102, 100, bids=[["100", "99"]]))

    assert result.quality_status is DataQualityStatus.DUPLICATE
    assert not result.applied
    assert book.current_book() == before


def test_zero_quantity_deletes_level_and_book_remains_price_sorted():
    snapshot = _snapshot(
        bids=[["100", "1"], ["99", "1"]],
        asks=[["101", "1"], ["102", "1"]],
    )
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(snapshot)
    book.apply_update(
        _diff(
            101,
            101,
            100,
            bids=[["100", "0"], ["99.5", "2"]],
            asks=[["101", "0"], ["100.5", "3"]],
        )
    )

    current = book.current_book()
    assert [level.price for level in current.bids] == [99.5, 99.0]
    assert [level.price for level in current.asks] == [100.5, 102.0]


def test_crossed_update_explicitly_invalidates_local_book():
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot())
    result = book.apply_update(_diff(101, 101, 100, bids=[["101", "2"]]))
    assert result.state is BookSyncState.INVALID
    with pytest.raises(OrderBookUnavailableError):
        book.features(as_of=RECEIVED + timedelta(seconds=1))


def test_features_cover_level_and_bps_depth_microprice_and_pressure():
    bids = [[f"{100 - index * 0.01:.2f}", str(index + 1)] for index in range(20)]
    asks = [[f"{100.02 + index * 0.01:.2f}", str(index + 2)] for index in range(20)]
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot(bids=bids, asks=asks))
    features = book.features(as_of=RECEIVED + timedelta(seconds=1))

    assert features.best_bid == 100.0
    assert features.best_ask == 100.02
    assert features.mid_price == pytest.approx(100.01)
    assert features.spread_bps == pytest.approx(0.02 / 100.01 * 10_000)
    assert features.bid_depth_5 == 15.0
    assert features.ask_depth_5 == 20.0
    assert features.obi_5 == pytest.approx(-5 / 35)
    assert features.microprice == pytest.approx((100.02 * 1 + 100 * 2) / 3)
    assert features.bid_depth_5bps > 0
    assert features.ask_depth_50bps >= features.ask_depth_5bps
    assert features.bid_pressure + features.ask_pressure == pytest.approx(1.0)
    assert set(features.as_feature_dict()) >= {
        "obi_5",
        "obi_10bps",
        "microprice",
        "freshness_seconds",
    }


def test_freshness_is_explicit_and_future_book_cannot_enter_features():
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot())
    late = book.features(as_of=RECEIVED + timedelta(seconds=3), stale_after_seconds=2)
    assert late.is_stale
    assert late.quality_status is DataQualityStatus.LATE

    with pytest.raises(OrderBookError, match="Future"):
        book.features(as_of=RECEIVED - timedelta(milliseconds=1))


def test_disconnect_forces_snapshot_resync_before_new_updates_are_usable():
    book = LocalOrderBook("BTCUSDT")
    book.apply_snapshot(_snapshot())
    disconnected = book.mark_disconnected()
    assert disconnected.state is BookSyncState.RESYNC_REQUIRED

    pending = book.buffer_update(_diff(200, 201, 199))
    assert pending.state is BookSyncState.RESYNC_REQUIRED
    with pytest.raises(OrderBookUnavailableError):
        book.current_book()

    resynced = book.apply_snapshot(_snapshot(update_id=200))
    assert resynced.state is BookSyncState.SYNCHRONIZED
    assert resynced.quality_status is DataQualityStatus.RESYNCED
    assert book.last_update_id == 201


def test_replay_is_deterministic_and_preserves_arrival_order_gap_detection():
    updates = (
        _diff(99, 102, 98, bids=[["100", "3"]]),
        _diff(103, 104, 102, asks=[["100.02", "2"]]),
    )
    first = replay_order_book(_snapshot(), updates).current_book()
    second = replay_order_book(_snapshot(), updates).current_book()
    assert first == second

    broken = replay_order_book(_snapshot(), tuple(reversed(updates)))
    assert broken.state is BookSyncState.RESYNC_REQUIRED


def test_malformed_or_mismatched_payloads_are_rejected():
    with pytest.raises(OrderBookError):
        parse_binance_depth_diff(
            {
                "E": _ms(EVENT_TIME),
                "s": "BTCUSDT",
                "U": 12,
                "u": 11,
                "pu": 10,
                "b": [],
                "a": [],
            },
            received_time=RECEIVED,
        )
    with pytest.raises(OrderBookError, match="symbol"):
        parse_binance_depth_snapshot(
            {
                "lastUpdateId": 10,
                "symbol": "ETHUSDT",
                "bids": [["100", "1"]],
                "asks": [["101", "1"]],
            },
            symbol="BTCUSDT",
            received_time=RECEIVED,
        )
