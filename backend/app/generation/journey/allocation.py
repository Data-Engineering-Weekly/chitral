"""Pure vectorized independent/exclusive transition allocation."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

import numpy as np

from app.generation.journey.types import Int64Array, UInt64Array
from app.generation.rng import stable_uniform
from app.generation.specs.compiler import CompiledTransition
from app.generation.specs.domain import TransitionSelection


@dataclass(frozen=True, slots=True)
class TransitionAllocation:
    transition: CompiledTransition
    predecessor_indexes: Int64Array
    occurrence_ordinals: Int64Array
    selected_predecessors: int

    @property
    def successor_count(self) -> int:
        return len(self.predecessor_indexes)


@dataclass(frozen=True, slots=True)
class ExclusiveAllocationSummary:
    source_event_id: str
    group_id: str
    eligible: int
    terminated: int
    selected_by_transition: dict[str, int]


def _selected_mask(
    transition: CompiledTransition,
    logical_ids: UInt64Array,
    *,
    job_seed: int,
    spec_hash: str,
) -> np.ndarray[tuple[int], np.dtype[np.bool_]]:
    if transition.probability <= 0:
        return np.zeros(len(logical_ids), dtype=bool)
    if transition.probability >= 1:
        return np.ones(len(logical_ids), dtype=bool)
    draws = stable_uniform(
        job_seed,
        logical_ids,
        "journey",
        spec_hash,
        "select",
        transition.transition_id,
    )
    return draws < transition.probability


def _expand_selection(
    transition: CompiledTransition,
    logical_ids: UInt64Array,
    selected: np.ndarray[tuple[int], np.dtype[np.bool_]],
    *,
    job_seed: int,
    spec_hash: str,
    remaining_capacity: int,
) -> TransitionAllocation:
    indexes = np.flatnonzero(selected).astype(np.int64, copy=False)
    if not len(indexes):
        empty = np.empty(0, dtype=np.int64)
        return TransitionAllocation(transition, empty, empty, 0)
    minimum = transition.minimum_occurrences
    maximum = transition.maximum_occurrences
    if minimum == maximum:
        counts = np.full(len(indexes), minimum, dtype=np.int64)
    else:
        draws = stable_uniform(
            job_seed,
            logical_ids[indexes],
            "journey",
            spec_hash,
            "count",
            transition.transition_id,
        )
        counts = minimum + np.floor(draws * (maximum - minimum + 1)).astype(np.int64)
    total = int(counts.sum())
    if total > remaining_capacity:
        raise ValueError("JOURNEY_EXPANSION_LIMIT_EXCEEDED")
    predecessor_indexes = np.repeat(indexes, counts)
    if total:
        starts = np.repeat(np.cumsum(counts) - counts, counts)
        ordinals = np.arange(total, dtype=np.int64) - starts
    else:
        ordinals = np.empty(0, dtype=np.int64)
    return TransitionAllocation(
        transition=transition,
        predecessor_indexes=predecessor_indexes,
        occurrence_ordinals=ordinals,
        selected_predecessors=len(indexes),
    )


def allocate_transitions(
    transitions: tuple[CompiledTransition, ...],
    logical_ids: UInt64Array,
    *,
    job_seed: int,
    spec_hash: str,
    remaining_capacity: int,
) -> tuple[tuple[TransitionAllocation, ...], tuple[ExclusiveAllocationSummary, ...]]:
    """Allocate all outbound transitions with independent stable namespaces."""

    ordered = tuple(sorted(transitions, key=lambda item: item.transition_id))
    selected_masks: dict[str, np.ndarray[tuple[int], np.dtype[np.bool_]]] = {}
    independent = [item for item in ordered if item.selection is TransitionSelection.INDEPENDENT]
    for transition in independent:
        selected_masks[transition.transition_id] = _selected_mask(
            transition,
            logical_ids,
            job_seed=job_seed,
            spec_hash=spec_hash,
        )

    summaries: list[ExclusiveAllocationSummary] = []
    exclusive = sorted(
        (item for item in ordered if item.selection is TransitionSelection.EXCLUSIVE),
        key=lambda item: (item.from_event_id, item.group_id or "", item.transition_id),
    )

    def group_key(item: CompiledTransition) -> tuple[str, str]:
        return item.from_event_id, item.group_id or ""

    for (source_event_id, group_id), grouped in groupby(exclusive, key=group_key):
        group = tuple(grouped)
        draws = stable_uniform(
            job_seed,
            logical_ids,
            "journey",
            spec_hash,
            "exclusive",
            source_event_id,
            group_id,
        )
        lower = 0.0
        counts: dict[str, int] = {}
        any_selected = np.zeros(len(logical_ids), dtype=bool)
        for transition in group:
            upper = lower + transition.probability
            mask = (draws >= lower) & (draws < upper)
            selected_masks[transition.transition_id] = mask
            any_selected |= mask
            counts[transition.transition_id] = int(mask.sum())
            lower = upper
        summaries.append(
            ExclusiveAllocationSummary(
                source_event_id=source_event_id,
                group_id=group_id,
                eligible=len(logical_ids),
                terminated=int((~any_selected).sum()),
                selected_by_transition=counts,
            )
        )

    allocations: list[TransitionAllocation] = []
    capacity = remaining_capacity
    for transition in ordered:
        allocation = _expand_selection(
            transition,
            logical_ids,
            selected_masks[transition.transition_id],
            job_seed=job_seed,
            spec_hash=spec_hash,
            remaining_capacity=capacity,
        )
        capacity -= allocation.successor_count
        allocations.append(allocation)
    return tuple(allocations), tuple(summaries)
