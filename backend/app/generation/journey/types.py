"""Frozen array-oriented values shared by journey components."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

UInt64Array = npt.NDArray[np.uint64]
Int64Array = npt.NDArray[np.int64]
ValueArray = npt.NDArray[np.generic]


@dataclass(frozen=True, slots=True)
class JourneyEventBatch:
    event_id: str
    logical_ids: UInt64Array
    predecessor_ids: UInt64Array
    timestamps_ms: Int64Array
    occurrence_ordinals: Int64Array
    source_transition_ids: ValueArray
    actor_values: dict[str, ValueArray]
    correlation_values: dict[str, ValueArray]

    def __post_init__(self) -> None:
        size = self.logical_ids.shape
        aligned = (
            self.predecessor_ids,
            self.timestamps_ms,
            self.occurrence_ordinals,
            self.source_transition_ids,
            *self.actor_values.values(),
            *self.correlation_values.values(),
        )
        if any(value.shape != size for value in aligned):
            raise ValueError("journey event arrays must align")
        if self.logical_ids.ndim != 1:
            raise ValueError("journey event arrays must be one-dimensional")

    @property
    def row_count(self) -> int:
        return len(self.logical_ids)


@dataclass(frozen=True, slots=True)
class TransitionQuality:
    transition_id: str
    eligible: int
    selected_predecessors: int
    emitted_successors: int
    selection_rate: float
    minimum_delay_ms: int | None
    maximum_delay_ms: int | None
    delay_quantiles_ms: dict[str, int] | None
    delay_violations: int


@dataclass(frozen=True, slots=True)
class ExclusiveGroupQuality:
    source_event_id: str
    group_id: str
    eligible: int
    terminated: int
    selected_by_transition: dict[str, int]


@dataclass(frozen=True, slots=True)
class CorrelationQuality:
    transition_id: str
    subject: str
    action: str
    propagated: int
    mismatches: int


@dataclass(frozen=True, slots=True)
class JourneyExecutionResult:
    events: tuple[JourneyEventBatch, ...]
    transitions: tuple[TransitionQuality, ...]
    exclusive_groups: tuple[ExclusiveGroupQuality, ...]
    correlations: tuple[CorrelationQuality, ...]
    total_rows: int


@dataclass(frozen=True, slots=True)
class PhysicalJourneyBatch:
    dataset_id: str
    logical_ids: UInt64Array
    timestamps_ms: Int64Array
    event_ids: ValueArray
    actor_values: dict[str, ValueArray]
    correlation_values: dict[str, ValueArray]
