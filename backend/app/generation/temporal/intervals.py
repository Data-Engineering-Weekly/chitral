"""Vectorized UTC-millisecond interval construction and intersection."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

Int64Array = npt.NDArray[np.int64]
BoolArray = npt.NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class FeasibleIntervals:
    """Inclusive timestamp bounds and rows on which a rule is evaluable."""

    lower_ms: Int64Array
    upper_ms: Int64Array
    evaluated: BoolArray

    def __post_init__(self) -> None:
        if not (self.lower_ms.shape == self.upper_ms.shape == self.evaluated.shape):
            raise ValueError("temporal interval arrays must have identical shapes")

    @property
    def impossible(self) -> BoolArray:
        return self.evaluated & (self.lower_ms > self.upper_ms)


def interval_from_anchor(
    anchor_ms: Int64Array,
    anchor_valid: BoolArray,
    *,
    minimum_delay_ms: int,
    maximum_delay_ms: int,
) -> FeasibleIntervals:
    """Create inclusive bounds without allowing signed-int overflow."""

    info = np.iinfo(np.int64)
    minimum = np.int64(minimum_delay_ms)
    maximum = np.int64(maximum_delay_ms)
    safe_lower_anchor = np.minimum(anchor_ms, info.max - minimum)
    safe_upper_anchor = np.minimum(anchor_ms, info.max - maximum)
    lower = safe_lower_anchor + minimum
    upper = safe_upper_anchor + maximum
    overflow = (anchor_ms > info.max - minimum) | (anchor_ms > info.max - maximum)
    return FeasibleIntervals(lower, upper, anchor_valid & ~overflow)


def intersect_intervals(intervals: tuple[FeasibleIntervals, ...]) -> FeasibleIntervals:
    """Intersect all rule bounds simultaneously, independent of rule order."""

    if not intervals:
        raise ValueError("at least one temporal interval is required")
    lower = np.maximum.reduce([item.lower_ms for item in intervals])
    upper = np.minimum.reduce([item.upper_ms for item in intervals])
    evaluated = np.logical_and.reduce([item.evaluated for item in intervals])
    return FeasibleIntervals(lower.astype(np.int64), upper.astype(np.int64), evaluated)


def normalize_date_intervals(intervals: FeasibleIntervals) -> FeasibleIntervals:
    """Project inclusive millisecond bounds onto UTC-midnight DATE values."""

    day_ms = np.int64(86_400_000)
    lower = -np.floor_divide(-intervals.lower_ms, day_ms) * day_ms
    upper = np.floor_divide(intervals.upper_ms, day_ms) * day_ms
    return FeasibleIntervals(lower, upper, intervals.evaluated.copy())
