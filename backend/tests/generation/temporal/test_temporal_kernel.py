from __future__ import annotations

import numpy as np
import pyarrow as pa
import pytest

from app.generation.temporal.intervals import (
    FeasibleIntervals,
    intersect_intervals,
    interval_from_anchor,
    normalize_date_intervals,
)
from app.generation.temporal.quality import TemporalRuleCollector
from app.generation.temporal.sampling import sample_within_intervals
from app.generation.temporal.serialization import (
    arrow_timestamps_to_utc_ms,
    utc_ms_to_arrow,
)
from app.generation.temporal.stage import (
    ResolvedAnchor,
    TemporalBatch,
    TemporalGenerationStage,
    TemporalRulePlan,
    TemporalStageError,
    TemporalStagePlan,
)


class _Cancellation:
    deadline = None

    def __init__(self) -> None:
        self.checkpoints = 0

    def checkpoint(self) -> None:
        self.checkpoints += 1


def test_interval_intersection_is_order_independent_and_inclusive() -> None:
    valid = np.array([True, True, False])
    first = interval_from_anchor(
        np.array([1_000, 2_000, 3_000], dtype=np.int64),
        valid,
        minimum_delay_ms=100,
        maximum_delay_ms=500,
    )
    second = FeasibleIntervals(
        np.array([1_200, 2_100, 0], dtype=np.int64),
        np.array([1_400, 2_700, 9_000], dtype=np.int64),
        np.array([True, True, True]),
    )

    left = intersect_intervals((first, second))
    right = intersect_intervals((second, first))

    np.testing.assert_array_equal(left.lower_ms, [1_200, 2_100, 3_100])
    np.testing.assert_array_equal(left.upper_ms, [1_400, 2_500, 3_500])
    np.testing.assert_array_equal(left.evaluated, [True, True, False])
    np.testing.assert_array_equal(left.lower_ms, right.lower_ms)
    np.testing.assert_array_equal(left.upper_ms, right.upper_ms)


def test_date_projection_uses_feasible_utc_midnights() -> None:
    day = 86_400_000
    projected = normalize_date_intervals(
        FeasibleIntervals(
            np.array([day + 1, 2 * day], dtype=np.int64),
            np.array([3 * day - 1, 3 * day], dtype=np.int64),
            np.ones(2, dtype=bool),
        )
    )
    np.testing.assert_array_equal(projected.lower_ms, [2 * day, 2 * day])
    np.testing.assert_array_equal(projected.upper_ms, [2 * day, 3 * day])


def test_sampling_is_identical_across_batch_boundaries() -> None:
    size = 1_003
    ids = np.arange(size, dtype=np.int64)
    intervals = FeasibleIntervals(
        np.arange(size, dtype=np.int64) * 1_000,
        np.arange(size, dtype=np.int64) * 1_000 + 999,
        np.ones(size, dtype=bool),
    )
    whole = sample_within_intervals(
        intervals,
        job_seed=41,
        namespace="rule-a",
        logical_row_ids=ids,
    )
    parts = []
    for start in range(0, size, 73):
        stop = min(start + 73, size)
        parts.append(
            sample_within_intervals(
                FeasibleIntervals(
                    intervals.lower_ms[start:stop],
                    intervals.upper_ms[start:stop],
                    intervals.evaluated[start:stop],
                ),
                job_seed=41,
                namespace="rule-a",
                logical_row_ids=ids[start:stop],
            )
        )
    np.testing.assert_array_equal(whole, np.concatenate(parts))
    assert np.all(whole >= intervals.lower_ms)
    assert np.all(whole <= intervals.upper_ms)


def test_sampling_preserves_preferred_values_only_when_feasible() -> None:
    intervals = FeasibleIntervals(
        np.array([100, 100], dtype=np.int64),
        np.array([200, 200], dtype=np.int64),
        np.ones(2, dtype=bool),
    )
    sampled = sample_within_intervals(
        intervals,
        job_seed=7,
        namespace="preferred",
        logical_row_ids=np.array([0, 1], dtype=np.int64),
        preferred_ms=np.array([150, 999], dtype=np.int64),
    )
    assert sampled[0] == 150
    assert 100 <= sampled[1] <= 200


def test_impossible_interval_blocks_sampling() -> None:
    intervals = FeasibleIntervals(
        np.array([2], dtype=np.int64),
        np.array([1], dtype=np.int64),
        np.array([True]),
    )
    with pytest.raises(ValueError, match="empty temporal interval"):
        sample_within_intervals(
            intervals,
            job_seed=1,
            namespace="impossible",
            logical_row_ids=np.array([0], dtype=np.int64),
        )


def test_temporal_collector_counts_coverage_violations_and_quantiles() -> None:
    collector = TemporalRuleCollector("rule")
    collector.observe(
        np.array([100, 100, 100], dtype=np.int64),
        np.array([100, 150, 500], dtype=np.int64),
        np.array([True, True, False]),
        minimum_delay_ms=0,
        maximum_delay_ms=100,
    )
    assert collector.evaluated == 2
    assert collector.skipped == 1
    assert collector.violated == 0
    assert collector.quantiles() is not None


def test_stage_intersects_rules_once_and_reports_zero_violations() -> None:
    stage = TemporalGenerationStage(job_seed=11)
    cancellation = _Cancellation()
    plan = TemporalStagePlan(
        target_ref="event:click",
        timestamp_semantics="instant_utc",
        rules=(
            TemporalRulePlan("after-send", 100, 1_000, "reject"),
            TemporalRulePlan("after-delivery", 0, 300, "reject"),
        ),
    )
    batch = TemporalBatch(
        logical_row_ids=np.arange(3, dtype=np.int64),
        preferred_ms=np.array([0, 2_250, 9_999], dtype=np.int64),
        preferred_valid=np.ones(3, dtype=bool),
        anchors={
            "after-send": ResolvedAnchor(
                np.array([1_000, 2_000, 3_000], dtype=np.int64),
                np.ones(3, dtype=bool),
            ),
            "after-delivery": ResolvedAnchor(
                np.array([1_100, 2_100, 3_100], dtype=np.int64),
                np.ones(3, dtype=bool),
            ),
        },
    )
    result = stage.process_batch(
        plan,
        batch,
        batch_index=99,
        cancellation=cancellation,
    )
    assert np.all(result.values_ms >= np.array([1_100, 2_100, 3_100]))
    assert np.all(result.values_ms <= np.array([1_400, 2_400, 3_400]))
    assert all(item.violated == 0 for item in stage.collectors.values())
    assert cancellation.checkpoints == 2


@pytest.mark.parametrize(
    ("behavior", "raises", "valid"),
    [
        ("reject", True, True),
        ("propagate_null", False, False),
        ("skip_when_anchor_null", False, True),
    ],
)
def test_stage_null_policies(behavior: str, raises: bool, valid: bool) -> None:
    stage = TemporalGenerationStage(job_seed=1)
    plan = TemporalStagePlan(
        target_ref="event:target",
        timestamp_semantics="instant_utc",
        rules=(TemporalRulePlan("rule", 0, 10, behavior),),
    )
    batch = TemporalBatch(
        logical_row_ids=np.array([0], dtype=np.int64),
        preferred_ms=np.array([50], dtype=np.int64),
        preferred_valid=np.array([True]),
        anchors={"rule": ResolvedAnchor(np.array([0], dtype=np.int64), np.array([False]))},
    )
    if raises:
        with pytest.raises(TemporalStageError, match="null or missing"):
            stage.process_batch(plan, batch, batch_index=0, cancellation=_Cancellation())
    else:
        result = stage.process_batch(plan, batch, batch_index=0, cancellation=_Cancellation())
        assert bool(result.valid[0]) is valid


def test_stage_rejects_impossible_multi_anchor_window() -> None:
    stage = TemporalGenerationStage(job_seed=1)
    plan = TemporalStagePlan(
        target_ref="event:target",
        timestamp_semantics="instant_utc",
        rules=(
            TemporalRulePlan("late", 100, 200, "reject"),
            TemporalRulePlan("early", 0, 10, "reject"),
        ),
    )
    batch = TemporalBatch(
        logical_row_ids=np.array([0], dtype=np.int64),
        preferred_ms=np.array([0], dtype=np.int64),
        preferred_valid=np.array([True]),
        anchors={
            "late": ResolvedAnchor(np.array([1_000], dtype=np.int64), np.array([True])),
            "early": ResolvedAnchor(np.array([0], dtype=np.int64), np.array([True])),
        },
    )
    with pytest.raises(TemporalStageError, match="empty timestamp window"):
        stage.process_batch(plan, batch, batch_index=0, cancellation=_Cancellation())


def test_timezone_dst_and_leap_day_round_trip_to_utc() -> None:
    source = pa.array(
        [
            "2024-03-10T01:30:00-05:00",
            "2024-03-10T03:30:00-04:00",
            "2024-02-29T00:00:00Z",
            None,
        ]
    )
    values, valid = arrow_timestamps_to_utc_ms(source)
    assert values[1] - values[0] == 3_600_000
    assert valid.tolist() == [True, True, True, False]
    rendered = utc_ms_to_arrow(
        values,
        valid,
        semantics="instant_utc",
        original_type=pa.string(),
    )
    assert rendered[0].as_py().startswith("2024-03-10 06:30:00")
    assert rendered[3].as_py() is None
