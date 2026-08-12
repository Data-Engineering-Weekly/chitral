"""End-to-end journey execution over profile-engine Parquet artifacts.

The profile engine first creates a relationship-consistent private snapshot.
Root events are derived from that snapshot, expanded by the journey engine,
then materialized into job-scoped Parquet files. Nothing is promoted until the
complete journey has passed its structural checks and a cancellation checkpoint.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.artifacts import ParquetArtifactWriter
from app.generation.contracts import CancellationSignal
from app.generation.journey.engine import (
    JourneyExecutionError,
    JourneyScenarioEngine,
    materialize_physical_batches,
)
from app.generation.journey.types import JourneyEventBatch, JourneyExecutionResult
from app.generation.rng import stable_uint64
from app.generation.specs.compiler import CompiledDataset, CompiledEventDefinition, GenerationPlan
from app.generation.specs.domain import GenerationMode
from app.generation.temporal.serialization import arrow_timestamps_to_utc_ms, utc_ms_to_arrow

if TYPE_CHECKING:
    from app.generation.engine import ProfileSynthesizer


@dataclass(frozen=True, slots=True)
class JourneyMaterializationResult:
    artifact_paths: dict[str, Path]
    profile_quality_score: float
    profile_warnings: tuple[str, ...]
    journey: JourneyExecutionResult


def execute_journey_scenario(
    synthesizer: ProfileSynthesizer,
    plan: GenerationPlan,
    output_dir: Path,
    *,
    seed: int,
    maximum_rows: int,
    cancellation: CancellationSignal,
    scale: float = 1.0,
    batch_size: int = 100_000,
) -> JourneyMaterializationResult:
    """Generate and atomically promote a compiled journey scenario."""

    if plan.mode is not GenerationMode.JOURNEY_SCENARIO:
        raise JourneyExecutionError(
            "JOURNEY_MODE_REQUIRED", "The journey executor requires a journey scenario plan."
        )
    if output_dir.exists():
        raise FileExistsError("journey output directory must not already exist")
    if maximum_rows < 1 or batch_size < 1:
        raise ValueError("journey execution limits must be positive")

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=".chitral-journey-", dir=output_dir.parent))
    base_dir = root / "base"
    accepted_dir = root / "accepted"
    base_dir.mkdir()
    accepted_dir.mkdir()
    promoted = False
    try:
        cancellation.checkpoint()
        with ParquetArtifactWriter(base_dir) as writer:
            profile_score, profile_warnings = synthesizer.generate_to_sink(
                writer.write_batch,
                scale=scale,
            )
        hard_profile_failures = [
            warning
            for warning in profile_warnings
            if "violation" in warning.lower() or "uniqueness violated" in warning.lower()
        ]
        if hard_profile_failures:
            raise JourneyExecutionError(
                "RELATIONAL_QUALITY_BLOCKED",
                "Base relational generation failed a hard quality contract.",
            )
        base_paths = {
            dataset.dataset_id: base_dir / f"{dataset.table_name}.parquet"
            for dataset in plan.datasets
        }
        if any(not path.exists() for path in base_paths.values()):
            raise JourneyExecutionError(
                "JOURNEY_BASE_ARTIFACT_MISSING",
                "The profile engine did not produce every planned dataset artifact.",
            )

        roots = _root_batches(plan, base_paths, seed=seed, maximum_rows=maximum_rows)
        journey = JourneyScenarioEngine(job_seed=seed, maximum_batch_rows=maximum_rows).execute(
            plan,
            roots,
            cancellation=cancellation,
        )
        cancellation.checkpoint()
        _materialize(plan, journey, base_paths, accepted_dir, batch_size=batch_size)
        cancellation.checkpoint()
        os.replace(accepted_dir, output_dir)
        promoted = True
        return JourneyMaterializationResult(
            artifact_paths={
                dataset.table_name: output_dir / f"{dataset.table_name}.parquet"
                for dataset in plan.datasets
            },
            profile_quality_score=profile_score,
            profile_warnings=tuple(profile_warnings),
            journey=journey,
        )
    except BaseException:
        if promoted and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _root_batches(
    plan: GenerationPlan,
    base_paths: dict[str, Path],
    *,
    seed: int,
    maximum_rows: int,
) -> dict[str, tuple[JourneyEventBatch, ...]]:
    incoming = {
        transition.to_event_id
        for transition in plan.transitions
        if not transition.is_self_transition
    }
    root_events = [event for event in plan.events if event.event_id not in incoming]
    if not root_events:
        raise JourneyExecutionError("JOURNEY_ROOT_UNAVAILABLE", "Journey has no root event.")

    events_by_dataset: dict[str, list[CompiledEventDefinition]] = {}
    for event in root_events:
        events_by_dataset.setdefault(event.dataset_id, []).append(event)
    requested = sum(pq.ParquetFile(base_paths[key]).metadata.num_rows for key in events_by_dataset)
    if requested > maximum_rows:
        raise JourneyExecutionError(
            "JOURNEY_EXPANSION_LIMIT_EXCEEDED",
            "Root event rows exceed the configured journey execution limit.",
        )

    result: dict[str, tuple[JourneyEventBatch, ...]] = {}
    for dataset_id, events in sorted(events_by_dataset.items()):
        parquet = pq.ParquetFile(base_paths[dataset_id])
        row_count = parquet.metadata.num_rows
        ordered = sorted(events, key=lambda item: item.event_id)
        offset = 0
        for index, event in enumerate(ordered):
            count = row_count // len(ordered) + (1 if index < row_count % len(ordered) else 0)
            result[event.event_id] = (
                _read_root_event(parquet, event, plan, seed=seed, offset=offset, count=count),
            )
            offset += count
    return result


def _read_root_event(
    parquet: pq.ParquetFile,
    event: CompiledEventDefinition,
    plan: GenerationPlan,
    *,
    seed: int,
    offset: int,
    count: int,
) -> JourneyEventBatch:
    columns = [
        event.timestamp_column,
        *(event_column for _, event_column in event.actor_key_pairs),
        *event.correlation_columns,
    ]
    table = parquet.read(columns=list(dict.fromkeys(columns))).slice(offset, count)
    source = np.arange(offset + 1, offset + count + 1, dtype=np.uint64)
    logical_ids = stable_uint64(seed, source, "journey", plan.spec_hash, "root", event.event_id)
    timestamps, valid = arrow_timestamps_to_utc_ms(table[event.timestamp_column].combine_chunks())
    if np.any(~valid):
        timestamps[~valid] = np.arange(count, dtype=np.int64)[~valid] * 1_000
    return JourneyEventBatch(
        event_id=event.event_id,
        logical_ids=logical_ids,
        predecessor_ids=np.zeros(count, dtype=np.uint64),
        timestamps_ms=timestamps,
        occurrence_ordinals=np.zeros(count, dtype=np.int64),
        source_transition_ids=np.full(count, "root", dtype=object),
        actor_values={
            event_column: np.asarray(table[event_column].to_pylist(), dtype=object)
            for _, event_column in event.actor_key_pairs
        },
        correlation_values={
            column: np.asarray(table[column].to_pylist(), dtype=object)
            for column in event.correlation_columns
        },
    )


def _materialize(
    plan: GenerationPlan,
    journey: JourneyExecutionResult,
    base_paths: dict[str, Path],
    output_dir: Path,
    *,
    batch_size: int,
) -> None:
    datasets = {dataset.dataset_id: dataset for dataset in plan.datasets}
    events = {event.event_id: event for event in plan.events}
    physical = {batch.dataset_id: batch for batch in materialize_physical_batches(plan, journey)}
    for dataset_id, dataset in sorted(datasets.items()):
        base_path = base_paths[dataset_id]
        journey_batch = physical.get(dataset_id)
        if journey_batch is None:
            shutil.copy2(base_path, output_dir / base_path.name)
            continue
        parquet = pq.ParquetFile(base_path)
        template = parquet.read_row_group(0).slice(0, min(batch_size, parquet.metadata.num_rows))
        if template.num_rows == 0:
            raise JourneyExecutionError(
                "JOURNEY_TEMPLATE_EMPTY", "An event dataset has no generated template rows."
            )
        destination = output_dir / f"{dataset.table_name}.parquet"
        writer: pq.ParquetWriter | None = None
        try:
            for start in range(0, len(journey_batch.logical_ids), batch_size):
                stop = min(start + batch_size, len(journey_batch.logical_ids))
                indices = pa.array(
                    np.arange(start, stop, dtype=np.int64) % template.num_rows,
                    type=pa.int64(),
                )
                chunk = template.take(indices)
                event_ids = journey_batch.event_ids[start:stop]
                logical_ids = journey_batch.logical_ids[start:stop]
                timestamps = journey_batch.timestamps_ms[start:stop]
                chunk = _overlay_chunk(
                    chunk,
                    dataset,
                    events,
                    event_ids,
                    logical_ids,
                    timestamps,
                    {key: value[start:stop] for key, value in journey_batch.actor_values.items()},
                    {
                        key: value[start:stop]
                        for key, value in journey_batch.correlation_values.items()
                    },
                )
                if writer is None:
                    writer = pq.ParquetWriter(destination, chunk.schema)
                writer.write_table(chunk)
        finally:
            if writer is not None:
                writer.close()


def _overlay_chunk(
    table: pa.Table,
    dataset: CompiledDataset,
    events: dict[str, CompiledEventDefinition],
    event_ids: np.ndarray,
    logical_ids: np.ndarray,
    timestamps: np.ndarray,
    actor_values: dict[str, np.ndarray],
    correlation_values: dict[str, np.ndarray],
) -> pa.Table:
    values: dict[str, list[object]] = {}
    for index, event_id in enumerate(event_ids):
        event = events[str(event_id)]
        values.setdefault(event.timestamp_column, [None] * len(event_ids))[index] = int(
            timestamps[index]
        )
        if event.discriminator is not None:
            values.setdefault(event.discriminator[0], [None] * len(event_ids))[index] = (
                event.discriminator[1]
            )
    for column, array in actor_values.items():
        values[column] = array.tolist()
    for column, array in correlation_values.items():
        values[column] = array.tolist()

    for column, raw in values.items():
        if column not in table.column_names:
            continue
        position = table.schema.get_field_index(column)
        original = table[column].combine_chunks()
        if any(events[str(event_id)].timestamp_column == column for event_id in event_ids):
            valid = np.asarray([value is not None for value in raw], dtype=bool)
            current_ms, current_valid = arrow_timestamps_to_utc_ms(original)
            replacement = np.asarray(
                [
                    cast(int, value) if value is not None else int(current_ms[index])
                    for index, value in enumerate(raw)
                ],
                dtype=np.int64,
            )
            rendered = utc_ms_to_arrow(
                replacement,
                valid | current_valid,
                semantics="instant_utc",
                original_type=original.type,
            )
        else:
            merged = [
                value if value is not None else original[index].as_py()
                for index, value in enumerate(raw)
            ]
            rendered = pa.array(merged, type=original.type)
        table = table.set_column(position, column, rendered)

    actor_columns = set(actor_values)
    for primary_key in dataset.primary_key_fields:
        if primary_key in actor_columns or primary_key not in table.column_names:
            continue
        position = table.schema.get_field_index(primary_key)
        data_type = table.schema.field(position).type
        if pa.types.is_integer(data_type):
            raw_ids = (logical_ids & np.uint64((1 << 63) - 1)).astype(np.int64)
            rendered = pa.array(raw_ids, type=data_type)
        else:
            rendered = pa.array([f"syn_{int(value):016x}" for value in logical_ids], type=data_type)
        table = table.set_column(position, primary_key, rendered)
    return table
