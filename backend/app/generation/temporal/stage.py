"""Typed temporal batch stage; rule logic stays out of the profile engine."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from app.generation.contracts import CancellationSignal
from app.generation.temporal.intervals import FeasibleIntervals, normalize_date_intervals
from app.generation.temporal.quality import TemporalRuleCollector
from app.generation.temporal.sampling import sample_within_intervals

Int64Array = npt.NDArray[np.int64]
BoolArray = npt.NDArray[np.bool_]


class TemporalStageError(RuntimeError):
    """Safe, typed execution failure raised before artifact publication."""

    def __init__(self, code: str, message: str, *, rule_id: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.rule_id = rule_id


@dataclass(frozen=True, slots=True)
class TemporalRulePlan:
    rule_id: str
    minimum_delay_ms: int
    maximum_delay_ms: int
    null_behavior: str


@dataclass(frozen=True, slots=True)
class ResolvedAnchor:
    values_ms: Int64Array
    valid: BoolArray


@dataclass(frozen=True, slots=True)
class TemporalStagePlan:
    target_ref: str
    timestamp_semantics: str
    rules: tuple[TemporalRulePlan, ...]


@dataclass(frozen=True, slots=True)
class TemporalBatch:
    logical_row_ids: Int64Array
    preferred_ms: Int64Array
    preferred_valid: BoolArray
    anchors: dict[str, ResolvedAnchor]

    def __post_init__(self) -> None:
        size = self.logical_row_ids.shape
        if self.preferred_ms.shape != size or self.preferred_valid.shape != size:
            raise ValueError("temporal target arrays must align")
        if any(
            item.values_ms.shape != size or item.valid.shape != size
            for item in self.anchors.values()
        ):
            raise ValueError("resolved temporal anchors must align with target rows")


@dataclass(frozen=True, slots=True)
class TemporalBatchResult:
    values_ms: Int64Array
    valid: BoolArray


class TemporalGenerationStage:
    """Intersect all active constraints, sample once, then verify each rule."""

    def __init__(
        self,
        *,
        job_seed: int,
        collectors: dict[str, TemporalRuleCollector] | None = None,
    ) -> None:
        self._job_seed = job_seed
        self.collectors = collectors if collectors is not None else {}

    def process_batch(
        self,
        plan: TemporalStagePlan,
        batch: TemporalBatch,
        *,
        batch_index: int,
        cancellation: CancellationSignal,
    ) -> TemporalBatchResult:
        del batch_index  # logical row IDs, not local batch offsets, drive RNG
        cancellation.checkpoint()
        size = len(batch.logical_row_ids)
        int_info = np.iinfo(np.int64)
        lower = np.full(size, int_info.min, dtype=np.int64)
        upper = np.full(size, int_info.max, dtype=np.int64)
        any_evaluated = np.zeros(size, dtype=bool)
        output_valid = batch.preferred_valid.copy()
        evaluated_by_rule: dict[str, BoolArray] = {}

        for rule in plan.rules:
            anchor = batch.anchors.get(rule.rule_id)
            if anchor is None:
                raise TemporalStageError(
                    "TEMPORAL_ANCHOR_UNAVAILABLE",
                    "A required temporal anchor was not resolved.",
                    rule_id=rule.rule_id,
                )
            missing = ~anchor.valid
            if rule.null_behavior == "reject" and missing.any():
                raise TemporalStageError(
                    "TEMPORAL_ANCHOR_NULL_REJECTED",
                    "A required temporal anchor is null or missing.",
                    rule_id=rule.rule_id,
                )
            if rule.null_behavior == "propagate_null":
                output_valid[missing] = False
            evaluated = anchor.valid & output_valid
            evaluated_by_rule[rule.rule_id] = evaluated
            if not evaluated.any():
                continue

            anchor_values = anchor.values_ms
            safe_lower = anchor_values <= int_info.max - rule.minimum_delay_ms
            safe_upper = anchor_values <= int_info.max - rule.maximum_delay_ms
            safe = evaluated & safe_lower & safe_upper
            if not np.array_equal(safe, evaluated):
                raise TemporalStageError(
                    "TEMPORAL_TIMESTAMP_OVERFLOW",
                    "A temporal delay exceeds the supported timestamp range.",
                    rule_id=rule.rule_id,
                )
            rule_lower = anchor_values + np.int64(rule.minimum_delay_ms)
            rule_upper = anchor_values + np.int64(rule.maximum_delay_ms)
            lower[evaluated] = np.maximum(lower[evaluated], rule_lower[evaluated])
            upper[evaluated] = np.minimum(upper[evaluated], rule_upper[evaluated])
            any_evaluated |= evaluated

        intervals = FeasibleIntervals(lower, upper, any_evaluated)
        if plan.timestamp_semantics == "date_midnight_utc":
            intervals = normalize_date_intervals(intervals)
        if intervals.impossible.any():
            raise TemporalStageError(
                "TEMPORAL_WINDOW_IMPOSSIBLE",
                "Temporal constraints produce an empty timestamp window.",
            )

        sampled = sample_within_intervals(
            intervals,
            job_seed=self._job_seed,
            namespace=plan.target_ref,
            logical_row_ids=batch.logical_row_ids,
            preferred_ms=batch.preferred_ms,
        )
        sampled[~any_evaluated] = batch.preferred_ms[~any_evaluated]

        for rule in plan.rules:
            anchor = batch.anchors[rule.rule_id]
            evaluated = evaluated_by_rule[rule.rule_id] & output_valid
            collector = self.collectors.setdefault(
                rule.rule_id,
                TemporalRuleCollector(rule.rule_id),
            )
            collector.observe(
                anchor.values_ms,
                sampled,
                evaluated,
                minimum_delay_ms=rule.minimum_delay_ms,
                maximum_delay_ms=rule.maximum_delay_ms,
            )
        cancellation.checkpoint()
        return TemporalBatchResult(sampled, output_valid)
