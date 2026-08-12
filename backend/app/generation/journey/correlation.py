"""Vectorized actor and correlation propagation policies."""

from __future__ import annotations

import numpy as np

from app.generation.journey.types import Int64Array, UInt64Array, ValueArray
from app.generation.rng import stable_uint64
from app.generation.specs.compiler import CompiledTransition
from app.generation.specs.domain import CorrelationAction


def _regenerated_values(
    source: ValueArray | None,
    logical_ids: UInt64Array,
    *,
    job_seed: int,
    namespace: tuple[str, ...],
) -> ValueArray:
    generated = stable_uint64(job_seed, logical_ids, *namespace)
    if source is not None and np.issubdtype(source.dtype, np.integer):
        return generated.astype(source.dtype)
    return np.asarray([f"jrn_{value:016x}" for value in generated], dtype=object)


def propagate_values(
    transition: CompiledTransition,
    *,
    predecessor_indexes: Int64Array,
    successor_ids: UInt64Array,
    actor_values: dict[str, ValueArray],
    correlation_values: dict[str, ValueArray],
    target_correlation_columns: tuple[str, ...],
    job_seed: int,
    spec_hash: str,
) -> tuple[
    dict[str, ValueArray],
    dict[str, ValueArray],
    tuple[tuple[str, str, int, int], ...],
]:
    actor_result: dict[str, ValueArray] = {}
    correlation_result: dict[str, ValueArray] = {}
    quality: list[tuple[str, str, int, int]] = []
    for column, values in actor_values.items():
        source = values[predecessor_indexes]
        if transition.actor_action is CorrelationAction.INHERIT:
            actor_result[column] = source.copy()
        elif transition.actor_action is CorrelationAction.REGENERATE:
            actor_result[column] = _regenerated_values(
                source,
                successor_ids,
                job_seed=job_seed,
                namespace=("journey", spec_hash, transition.transition_id, "actor", column),
            )
        else:
            actor_result[column] = _regenerated_values(
                source,
                successor_ids,
                job_seed=job_seed,
                namespace=(
                    "journey",
                    spec_hash,
                    transition.transition_id,
                    "prohibited-actor",
                    column,
                ),
            )
        quality.append((f"actor:{column}", transition.actor_action.value, len(source), 0))

    rules = {rule.column: rule.action for rule in transition.correlation_rules}
    for column in target_correlation_columns:
        action = rules.get(column, CorrelationAction.REGENERATE)
        source_values = correlation_values.get(column)
        inherited = source_values[predecessor_indexes] if source_values is not None else None
        if action is CorrelationAction.INHERIT:
            if inherited is None:
                raise ValueError("CORRELATION_SOURCE_UNAVAILABLE")
            correlation_result[column] = inherited.copy()
        elif action is CorrelationAction.REGENERATE:
            correlation_result[column] = _regenerated_values(
                inherited,
                successor_ids,
                job_seed=job_seed,
                namespace=("journey", spec_hash, transition.transition_id, "correlation", column),
            )
        else:
            correlation_result[column] = _regenerated_values(
                inherited,
                successor_ids,
                job_seed=job_seed,
                namespace=(
                    "journey",
                    spec_hash,
                    transition.transition_id,
                    "prohibited-correlation",
                    column,
                ),
            )
        quality.append((f"correlation:{column}", action.value, len(successor_ids), 0))
    return actor_result, correlation_result, tuple(quality)
