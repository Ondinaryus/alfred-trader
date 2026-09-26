"""Chronological, never-shuffled walk-forward evaluation windows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Sequence, TypeVar


T = TypeVar("T")


@dataclass(frozen=True)
class WalkForwardWindow:
    """Half-open integer ranges for one train/calibration then test step."""

    index: int
    train_start: int
    train_end: int
    test_start: int
    test_end: int
    anchored: bool = False

    @property
    def train_slice(self) -> slice:
        return slice(self.train_start, self.train_end)

    @property
    def test_slice(self) -> slice:
        return slice(self.test_start, self.test_end)


@dataclass(frozen=True)
class WalkForwardSplit(Generic[T]):
    """One window paired with immutable chronological train/test samples."""

    window: WalkForwardWindow
    train: tuple[T, ...]
    test: tuple[T, ...]


def generate_walk_forward_windows(
    total_size: int,
    *,
    train_size: int,
    test_size: int,
    step_size: int | None = None,
    gap_size: int = 0,
    anchored: bool = False,
) -> tuple[WalkForwardWindow, ...]:
    """Build ordered train/test index windows without random shuffling.

    The default step equals ``test_size``, so test windows do not overlap. A
    smaller step is rejected because overlapping test results would be counted
    more than once. ``gap_size`` can provide a purge/embargo interval. In
    anchored mode the training start remains zero and its end expands; otherwise
    a fixed-width rolling training window is used.
    """

    if total_size <= 0:
        raise ValueError("total_size must be positive.")
    if train_size <= 0 or test_size <= 0:
        raise ValueError("train_size and test_size must be positive.")
    if gap_size < 0:
        raise ValueError("gap_size must be non-negative.")
    step = test_size if step_size is None else step_size
    if step <= 0:
        raise ValueError("step_size must be positive.")
    if step < test_size:
        raise ValueError("step_size must be at least test_size to avoid overlapping tests.")

    windows: list[WalkForwardWindow] = []
    index = 0
    while True:
        if anchored:
            train_start = 0
            train_end = train_size + index * step
        else:
            train_start = index * step
            train_end = train_start + train_size
        test_start = train_end + gap_size
        test_end = test_start + test_size
        if test_end > total_size:
            break
        windows.append(
            WalkForwardWindow(
                index=index,
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
                anchored=anchored,
            )
        )
        index += 1
    return tuple(windows)


def split_walk_forward(
    values: Sequence[T],
    *,
    train_size: int,
    test_size: int,
    step_size: int | None = None,
    gap_size: int = 0,
    anchored: bool = False,
) -> tuple[WalkForwardSplit[T], ...]:
    """Return immutable chronological samples for each generated window."""

    windows = generate_walk_forward_windows(
        len(values),
        train_size=train_size,
        test_size=test_size,
        step_size=step_size,
        gap_size=gap_size,
        anchored=anchored,
    )
    return tuple(
        WalkForwardSplit(
            window=window,
            train=tuple(values[window.train_slice]),
            test=tuple(values[window.test_slice]),
        )
        for window in windows
    )

