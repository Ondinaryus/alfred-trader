import pytest

from alfred_trader.backtest.walk_forward import (
    generate_walk_forward_windows,
    split_walk_forward,
)


def test_rolling_walk_forward_windows_are_chronological_and_tests_do_not_overlap():
    windows = generate_walk_forward_windows(100, train_size=40, test_size=10)
    assert len(windows) == 6
    assert (windows[0].train_start, windows[0].train_end) == (0, 40)
    assert (windows[0].test_start, windows[0].test_end) == (40, 50)
    assert (windows[1].train_start, windows[1].train_end) == (10, 50)

    for window in windows:
        assert window.train_end <= window.test_start < window.test_end
    for previous, current in zip(windows, windows[1:]):
        assert previous.test_end <= current.test_start


def test_anchored_training_expands_without_looking_into_test_window():
    windows = generate_walk_forward_windows(
        80, train_size=40, test_size=10, anchored=True
    )
    assert [(item.train_start, item.train_end) for item in windows[:3]] == [
        (0, 40),
        (0, 50),
        (0, 60),
    ]
    assert all(item.train_end == item.test_start for item in windows)


def test_gap_provides_chronological_embargo():
    first = generate_walk_forward_windows(
        70, train_size=40, test_size=10, gap_size=5
    )[0]
    assert first.train_end == 40
    assert first.test_start == 45
    assert first.test_end == 55


def test_split_walk_forward_preserves_original_order():
    values = list(range(30))
    splits = split_walk_forward(values, train_size=10, test_size=5)
    assert splits[0].train == tuple(range(10))
    assert splits[0].test == tuple(range(10, 15))
    assert splits[1].train == tuple(range(5, 15))
    assert splits[1].test == tuple(range(15, 20))


def test_overlapping_test_windows_are_rejected():
    with pytest.raises(ValueError, match="overlapping"):
        generate_walk_forward_windows(
            100, train_size=40, test_size=10, step_size=5
        )

