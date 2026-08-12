"""Bounded DAG execution for compiled journey scenarios."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

import numpy as np

from app.generation.contracts import CancellationSignal
from app.generation.journey.allocation import allocate_transitions
from app.generation.journey.correlation import propagate_values
from app.generation.journey.delays import grouped_cumulative_delays, sample_transition_delays
from app.generation.journey.quality import TransitionCollector
from app.generation.journey.types import (
    CorrelationQuality,
    ExclusiveGroupQuality,
    JourneyEventBatch,
    JourneyExecutionResult,
    PhysicalJourneyBatch,
    ValueArray,
)
from app.generation.rng import stable_uint64
from app.generation.specs.compiler import CompiledTransition, GenerationPlan


class JourneyExecutionError(RuntimeError):
    """Safe journey failure raised before any output publication."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _empty_like_object(size: int) -> ValueArray:
    return np.full(size, None, dtype=object)


def _merged_values(
    batches: Sequence[JourneyEventBatch],
    attribute: str,
) -> dict[str, ValueArray]:
    dictionaries = [getattr(batch, attribute) for batch in batches]
    columns = sorted({column for values in dictionaries for column in values})
    return {
        column: np.concatenate(
            [
                values[column] if column in values else _empty_like_object(batch.row_count)
                for batch, values in zip(batches, dictionaries, strict=True)
            ]
        )
        for column in columns
    }


def merge_event_batches(
    event_id: str,
    batches: Sequence[JourneyEventBatch],
) -> JourneyEventBatch:
    """Merge batches in stable timestamp/event-ID order."""

    if not batches:
        empty_u64 = np.empty(0, dtype=np.uint64)
        empty_i64 = np.empty(0, dtype=np.int64)
        return JourneyEventBatch(
            event_id,
            empty_u64,
            empty_u64.copy(),
            empty_i64,
            empty_i64.copy(),
            np.empty(0, dtype=object),
            {},
            {},
        )
    if any(batch.event_id != event_id for batch in batches):
        raise JourneyExecutionError("JOURNEY_EVENT_MISMATCH", "Journey event batches do not align.")
    logical_ids = np.concatenate([batch.logical_ids for batch in batches])
    if len(np.unique(logical_ids)) != len(logical_ids):
        raise JourneyExecutionError(
            "JOURNEY_EVENT_ID_COLLISION",
            "Stable journey event identities must be unique.",
        )
    timestamps = np.concatenate([batch.timestamps_ms for batch in batches])
    order = np.lexsort((logical_ids, timestamps))
    return JourneyEventBatch(
        event_id=event_id,
        logical_ids=logical_ids[order],
        predecessor_ids=np.concatenate([batch.predecessor_ids for batch in batches])[order],
        timestamps_ms=timestamps[order],
        occurrence_ordinals=np.concatenate([batch.occurrence_ordinals for batch in batches])[order],
        source_transition_ids=np.concatenate([batch.source_transition_ids for batch in batches])[
            order
        ],
        actor_values={
            key: values[order] for key, values in _merged_values(batches, "actor_values").items()
        },
        correlation_values={
            key: values[order]
            for key, values in _merged_values(batches, "correlation_values").items()
        },
    )


def _successor_ids(
    transition: CompiledTransition,
    predecessor_ids: np.ndarray[tuple[int], np.dtype[np.uint64]],
    ordinals: np.ndarray[tuple[int], np.dtype[np.int64]],
    *,
    job_seed: int,
    spec_hash: str,
) -> np.ndarray[tuple[int], np.dtype[np.uint64]]:
    ordinal_mix = (ordinals.astype(np.uint64) + np.uint64(1)) * np.uint64(0x9E3779B97F4A7C15)
    return stable_uint64(
        job_seed,
        predecessor_ids ^ ordinal_mix,
        "journey",
        spec_hash,
        "event-row",
        transition.transition_id,
    )


class JourneyScenarioEngine:
    """Execute a compiled acyclic journey using array batches, not row objects."""

    def __init__(self, *, job_seed: int, maximum_batch_rows: int = 1_000_000) -> None:
        if maximum_batch_rows < 1:
            raise ValueError("maximum_batch_rows must be positive")
        self._job_seed = job_seed
        self._maximum_batch_rows = maximum_batch_rows

    def execute(
        self,
        plan: GenerationPlan,
        roots: Mapping[str, Sequence[JourneyEventBatch]],
        *,
        cancellation: CancellationSignal,
    ) -> JourneyExecutionResult:
        if not plan.journey_state.event_order or not plan.transitions:
            raise JourneyExecutionError(
                "JOURNEY_PLAN_REQUIRED",
                "A compiled journey plan with transitions is required.",
            )
        cancellation.checkpoint()
        event_definitions = {event.event_id: event for event in plan.events}
        transitions_by_source: dict[str, list[CompiledTransition]] = defaultdict(list)
        for transition in plan.transitions:
            transitions_by_source[transition.from_event_id].append(transition)

        pending: dict[str, list[JourneyEventBatch]] = defaultdict(list)
        for event_id, batches in roots.items():
            if event_id not in event_definitions:
                raise JourneyExecutionError(
                    "JOURNEY_ROOT_EVENT_UNKNOWN",
                    "A root batch references an event outside the compiled plan.",
                )
            pending[event_id].extend(batches)
        total_rows = sum(batch.row_count for batches in roots.values() for batch in batches)
        maximum_rows = min(
            plan.journey_state.maximum_expansion_rows,
            self._maximum_batch_rows,
        )
        if total_rows > maximum_rows:
            raise JourneyExecutionError(
                "JOURNEY_EXPANSION_LIMIT_EXCEEDED",
                "Root rows exceed the admitted journey expansion limit.",
            )

        completed: list[JourneyEventBatch] = []
        collectors = {
            transition.transition_id: TransitionCollector(transition.transition_id)
            for transition in plan.transitions
        }
        group_quality: list[ExclusiveGroupQuality] = []
        correlation_quality: list[CorrelationQuality] = []

        for event_id in plan.journey_state.event_order:
            cancellation.checkpoint()
            if not pending[event_id]:
                continue
            current = merge_event_batches(event_id, pending[event_id])
            source_transitions = tuple(
                sorted(transitions_by_source[event_id], key=lambda item: item.transition_id)
            )
            self_transitions = tuple(item for item in source_transitions if item.is_self_transition)
            outbound = tuple(item for item in source_transitions if not item.is_self_transition)

            if self_transitions:
                repeated, summaries, quality = self._generate_successors(
                    plan,
                    current,
                    self_transitions,
                    remaining_capacity=maximum_rows - total_rows,
                    collectors=collectors,
                )
                for batch in repeated:
                    total_rows += batch.row_count
                current = merge_event_batches(event_id, (current, *repeated))
                group_quality.extend(summaries)
                correlation_quality.extend(quality)

            completed.append(current)
            if outbound:
                successors, summaries, quality = self._generate_successors(
                    plan,
                    current,
                    outbound,
                    remaining_capacity=maximum_rows - total_rows,
                    collectors=collectors,
                )
                for batch in successors:
                    pending[batch.event_id].append(batch)
                    total_rows += batch.row_count
                group_quality.extend(summaries)
                correlation_quality.extend(quality)
            cancellation.checkpoint()

        return JourneyExecutionResult(
            events=tuple(completed),
            transitions=tuple(
                collectors[transition_id].result() for transition_id in sorted(collectors)
            ),
            exclusive_groups=tuple(
                sorted(group_quality, key=lambda item: (item.source_event_id, item.group_id))
            ),
            correlations=tuple(
                sorted(
                    correlation_quality,
                    key=lambda item: (item.transition_id, item.subject, item.action),
                )
            ),
            total_rows=total_rows,
        )

    def _generate_successors(
        self,
        plan: GenerationPlan,
        source: JourneyEventBatch,
        transitions: tuple[CompiledTransition, ...],
        *,
        remaining_capacity: int,
        collectors: dict[str, TransitionCollector],
    ) -> tuple[
        tuple[JourneyEventBatch, ...],
        tuple[ExclusiveGroupQuality, ...],
        tuple[CorrelationQuality, ...],
    ]:
        try:
            allocations, summaries = allocate_transitions(
                transitions,
                source.logical_ids,
                job_seed=self._job_seed,
                spec_hash=plan.spec_hash,
                remaining_capacity=remaining_capacity,
            )
        except ValueError as exc:
            if str(exc) == "JOURNEY_EXPANSION_LIMIT_EXCEEDED":
                raise JourneyExecutionError(
                    "JOURNEY_EXPANSION_LIMIT_EXCEEDED",
                    "Journey occurrence expansion exceeds the admitted limit.",
                ) from exc
            raise

        batches: list[JourneyEventBatch] = []
        quality: list[CorrelationQuality] = []
        compiled_events = {event.event_id: event for event in plan.events}
        for allocation in allocations:
            transition = allocation.transition
            indexes = allocation.predecessor_indexes
            predecessor_ids = source.logical_ids[indexes]
            successor_ids = _successor_ids(
                transition,
                predecessor_ids,
                allocation.occurrence_ordinals,
                job_seed=self._job_seed,
                spec_hash=plan.spec_hash,
            )
            delays = sample_transition_delays(
                transition.delay,
                successor_ids,
                job_seed=self._job_seed,
                spec_hash=plan.spec_hash,
                transition_id=transition.transition_id,
            )
            timestamp_delays = (
                grouped_cumulative_delays(delays, allocation.occurrence_ordinals)
                if transition.is_self_transition
                else delays
            )
            source_timestamps = source.timestamps_ms[indexes]
            if np.any(source_timestamps > np.iinfo(np.int64).max - timestamp_delays):
                raise JourneyExecutionError(
                    "JOURNEY_TIMESTAMP_OVERFLOW",
                    "A transition delay exceeds the supported timestamp range.",
                )
            timestamps = source_timestamps + timestamp_delays
            output_predecessors = predecessor_ids.copy()
            repeat_mask = transition.is_self_transition & (allocation.occurrence_ordinals > 0)
            if np.any(repeat_mask):
                output_predecessors[repeat_mask] = successor_ids[np.flatnonzero(repeat_mask) - 1]
            target = compiled_events[transition.to_event_id]
            actor_values, correlation_values, observations = propagate_values(
                transition,
                predecessor_indexes=indexes,
                successor_ids=successor_ids,
                actor_values=source.actor_values,
                correlation_values=source.correlation_values,
                target_correlation_columns=target.correlation_columns,
                job_seed=self._job_seed,
                spec_hash=plan.spec_hash,
            )
            for subject, action, propagated, mismatches in observations:
                quality.append(
                    CorrelationQuality(
                        transition.transition_id,
                        subject,
                        action,
                        propagated,
                        mismatches,
                    )
                )
            collectors[transition.transition_id].observe(
                eligible=source.row_count,
                selected_predecessors=allocation.selected_predecessors,
                delays=delays,
                minimum_delay_ms=transition.delay.minimum_delay_ms,
                maximum_delay_ms=transition.delay.maximum_delay_ms,
            )
            if allocation.successor_count:
                batches.append(
                    JourneyEventBatch(
                        event_id=transition.to_event_id,
                        logical_ids=successor_ids,
                        predecessor_ids=output_predecessors,
                        timestamps_ms=timestamps,
                        occurrence_ordinals=allocation.occurrence_ordinals,
                        source_transition_ids=np.full(
                            allocation.successor_count,
                            transition.transition_id,
                            dtype=object,
                        ),
                        actor_values=actor_values,
                        correlation_values=correlation_values,
                    )
                )
        return (
            tuple(batches),
            tuple(
                ExclusiveGroupQuality(
                    item.source_event_id,
                    item.group_id,
                    item.eligible,
                    item.terminated,
                    item.selected_by_transition,
                )
                for item in summaries
            ),
            tuple(quality),
        )


def materialize_physical_batches(
    plan: GenerationPlan,
    result: JourneyExecutionResult,
) -> tuple[PhysicalJourneyBatch, ...]:
    """Group logical events by physical dataset with deterministic collision order."""

    event_definitions = {event.event_id: event for event in plan.events}
    grouped: dict[str, list[JourneyEventBatch]] = defaultdict(list)
    for batch in result.events:
        grouped[event_definitions[batch.event_id].dataset_id].append(batch)
    physical: list[PhysicalJourneyBatch] = []
    for dataset_id in sorted(grouped):
        batches = grouped[dataset_id]
        logical_ids = np.concatenate([batch.logical_ids for batch in batches])
        timestamps = np.concatenate([batch.timestamps_ms for batch in batches])
        event_ids = np.concatenate(
            [np.full(batch.row_count, batch.event_id, dtype=object) for batch in batches]
        )
        order = np.lexsort((logical_ids, event_ids.astype(str), timestamps))
        physical.append(
            PhysicalJourneyBatch(
                dataset_id=dataset_id,
                logical_ids=logical_ids[order],
                timestamps_ms=timestamps[order],
                event_ids=event_ids[order],
                actor_values={
                    key: values[order]
                    for key, values in _merged_values(batches, "actor_values").items()
                },
                correlation_values={
                    key: values[order]
                    for key, values in _merged_values(batches, "correlation_values").items()
                },
            )
        )
    return tuple(physical)
