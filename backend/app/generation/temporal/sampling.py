"""Batch-invariant deterministic timestamp sampling inside feasible bounds."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from app.generation.rng import stable_uniform
from app.generation.temporal.intervals import FeasibleIntervals

Int64Array = npt.NDArray[np.int64]


def sample_within_intervals(
    intervals: FeasibleIntervals,
    *,
    job_seed: int,
    namespace: str,
    logical_row_ids: Int64Array,
    preferred_ms: Int64Array | None = None,
) -> Int64Array:
    """Sample inclusive intervals using stateless per-row random values.

    A profiled/base value is preserved whenever it is feasible. Rows outside
    the interval are deterministically projected with a stable uniform draw.
    Therefore output is unchanged by batch boundaries, scheduling, or retry.
    """

    if logical_row_ids.shape != intervals.lower_ms.shape:
        raise ValueError("logical row IDs and temporal bounds must align")
    if intervals.impossible.any():
        raise ValueError("cannot sample an empty temporal interval")

    result = intervals.lower_ms.copy()
    use_preferred = np.zeros(len(result), dtype=bool)
    if preferred_ms is not None:
        if preferred_ms.shape != result.shape:
            raise ValueError("preferred timestamps and temporal bounds must align")
        use_preferred = (
            intervals.evaluated
            & (preferred_ms >= intervals.lower_ms)
            & (preferred_ms <= intervals.upper_ms)
        )
        result[use_preferred] = preferred_ms[use_preferred]

    draw_mask = intervals.evaluated & ~use_preferred
    if draw_mask.any():
        ids = logical_row_ids[draw_mask].astype(np.uint64, copy=False)
        lower = intervals.lower_ms[draw_mask]
        upper = intervals.upper_ms[draw_mask]
        # Convert the top 53 random bits to [0, 1), avoiding inclusive-width
        # overflow at datetime extremes.
        unit = stable_uniform(job_seed, ids, namespace)
        span = upper.astype(np.float64) - lower.astype(np.float64) + 1.0
        offsets = np.minimum((unit * span).astype(np.int64), upper - lower)
        result[draw_mask] = lower + offsets
    return result
