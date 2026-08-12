"""Side-effect-free bounded preview using compiled generation components."""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.connectors.snowflake.profiler import PERCENTILE_GRID, ColumnProfile, TableProfile
from app.core.config import settings
from app.generation.contracts import CancellationSignal
from app.generation.engine import ProfileSynthesizer
from app.generation.journey.engine import (
    JourneyExecutionError,
    JourneyScenarioEngine,
    materialize_physical_batches,
)
from app.generation.journey.types import JourneyEventBatch, JourneyExecutionResult
from app.generation.quality_gates import (
    QualityAttestation,
    QualityObservation,
    QualitySeverity,
    QualitySigner,
    default_quality_registry,
)
from app.generation.rng import stable_uint64
from app.generation.specs.canonical import content_hash
from app.generation.specs.compiler import CompiledDataset, GenerationPlan
from app.generation.specs.domain import GenerationMode, GenerationSpec
from app.generation.temporal.executor import execute_temporal_dataset
from app.generation.temporal.serialization import arrow_timestamps_to_utc_ms
from app.models import Dataset, Field, Relationship
from app.schemas.generation_spec import (
    GenerationPreviewResponse,
    PreviewHistogramBin,
    PreviewProjection,
    PreviewTable,
    PreviewTimestampHistogram,
    PreviewTransitionSummary,
)

_PREVIEW_EPOCH_MS = 1_735_689_600_000  # 2025-01-01T00:00:00Z
_SECRET_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
)
_DIRECT_IDENTIFIER_TOKENS = (
    "email",
    "phone",
    "ssn",
    "social_security",
    "first_name",
    "last_name",
    "full_name",
    "address",
)


class PreviewError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class PreviewDeadlineExceeded(PreviewError):
    def __init__(self) -> None:
        super().__init__(
            "PREVIEW_DEADLINE_EXCEEDED",
            "Preview exceeded its configured execution deadline.",
            status_code=408,
        )


class _DeadlineCancellation:
    deadline: datetime | None

    def __init__(
        self,
        seconds: float,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.deadline = datetime.now(UTC) + timedelta(seconds=seconds)
        self._clock = clock
        self._expires = clock() + seconds

    def checkpoint(self) -> None:
        if self._clock() > self._expires:
            raise PreviewDeadlineExceeded


class _CompositeCancellation:
    def __init__(
        self,
        deadline_signal: _DeadlineCancellation,
        external_signal: CancellationSignal,
    ) -> None:
        self.deadline = deadline_signal.deadline
        self._deadline_signal = deadline_signal
        self._external_signal = external_signal

    def checkpoint(self) -> None:
        self._deadline_signal.checkpoint()
        self._external_signal.checkpoint()


@dataclass(frozen=True, slots=True)
class _PreviewData:
    tables: tuple[PreviewTable, ...]
    histogram_values: dict[tuple[str, str], np.ndarray[tuple[int], np.dtype[np.int64]]]
    journey: JourneyExecutionResult | None
    secret_fields: tuple[str, ...]


def _is_secret(name: str) -> bool:
    normalized = name.lower()
    return any(token in normalized for token in _SECRET_TOKENS)


def _is_direct_identifier(name: str) -> bool:
    normalized = name.lower()
    return any(token in normalized for token in _DIRECT_IDENTIFIER_TOKENS)


def _safe_table_name(dataset: CompiledDataset) -> str:
    value = dataset.table_name
    if "://" in value or "@" in value or _is_secret(value):
        return f"preview_{dataset.dataset_id}"
    return value


def _synthetic_token(seed: int, dataset_id: str, field: str, row_index: int) -> str:
    digest = hashlib.sha256(f"{seed}|{dataset_id}|{field}|{row_index}".encode()).hexdigest()[:16]
    return f"syn_{digest}"


def _synthetic_value(
    *,
    seed: int,
    dataset_id: str,
    field: str,
    data_type: str,
    row_index: int,
) -> str | int | float | bool | None:
    normalized_type = data_type.upper()
    if _is_direct_identifier(field):
        return _synthetic_token(seed, dataset_id, field, row_index)
    if any(token in normalized_type for token in ("INT", "NUMBER", "DECIMAL")):
        return row_index + 1
    if any(token in normalized_type for token in ("FLOAT", "DOUBLE", "REAL")):
        return round((row_index + 1) * 1.125, 6)
    if "BOOL" in normalized_type:
        return row_index % 2 == 0
    if any(token in normalized_type for token in ("DATE", "TIME")):
        return _utc_iso(_PREVIEW_EPOCH_MS + row_index * 1_000)
    if "JSON" in normalized_type or "OBJECT" in normalized_type or "ARRAY" in normalized_type:
        return "{}"
    return _synthetic_token(seed, dataset_id, field, row_index)


def _utc_datetime(timestamp_ms: int) -> datetime:
    return datetime.fromtimestamp(timestamp_ms / 1_000, tz=UTC)


def _utc_iso(timestamp_ms: int) -> str:
    return _utc_datetime(timestamp_ms).isoformat().replace("+00:00", "Z")


def _preview_scalar(value: object) -> str | int | float | bool | None:
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return normalized.isoformat().replace("+00:00", "Z")
    return str(value)


def _base_row(
    dataset: CompiledDataset,
    *,
    seed: int,
    row_index: int,
) -> tuple[dict[str, str | int | float | bool | None], tuple[str, ...]]:
    types = dict(dataset.field_types)
    row: dict[str, str | int | float | bool | None] = {}
    secrets: list[str] = []
    for field in dataset.field_names:
        if _is_secret(field):
            secrets.append(f"{dataset.dataset_id}.{field}")
            continue
        row[field] = _synthetic_value(
            seed=seed,
            dataset_id=dataset.dataset_id,
            field=field,
            data_type=types.get(field, "VARCHAR"),
            row_index=row_index,
        )
    return row, tuple(secrets)


def _journey_root_batch(
    plan: GenerationPlan,
    event_id: str,
    *,
    rows: int,
    seed: int,
    ordinal: int,
) -> JourneyEventBatch:
    event = next(item for item in plan.events if item.event_id == event_id)
    datasets = {dataset.dataset_id: dataset for dataset in plan.datasets}
    actor_dataset = datasets[event.actor_dataset_id]
    actor_types = dict(actor_dataset.field_types)
    source = np.arange(1, rows + 1, dtype=np.uint64)
    logical_ids = stable_uint64(
        seed,
        source,
        "preview",
        plan.spec_hash,
        "root",
        event_id,
    )
    actor_values = {
        event_column: np.asarray(
            [
                _synthetic_value(
                    seed=seed,
                    dataset_id=actor_dataset.dataset_id,
                    field=entity_column,
                    data_type=actor_types.get(entity_column, "VARCHAR"),
                    row_index=index,
                )
                for index in range(rows)
            ]
        )
        for entity_column, event_column in event.actor_key_pairs
    }
    correlation_values = {
        column: np.asarray(
            [f"syn_{column}_{ordinal}_{index}" for index in range(rows)],
            dtype=object,
        )
        for column in event.correlation_columns
    }
    return JourneyEventBatch(
        event_id=event_id,
        logical_ids=logical_ids,
        predecessor_ids=np.zeros(rows, dtype=np.uint64),
        timestamps_ms=np.arange(rows, dtype=np.int64) * 1_000
        + _PREVIEW_EPOCH_MS
        + ordinal * 86_400_000,
        occurrence_ordinals=np.zeros(rows, dtype=np.int64),
        source_transition_ids=np.full(rows, "preview-root", dtype=object),
        actor_values=actor_values,
        correlation_values=correlation_values,
    )


def _journey_preview(
    plan: GenerationPlan,
    *,
    rows_per_table: int,
    seed: int,
    cancellation: CancellationSignal,
) -> _PreviewData:
    incoming = {
        transition.to_event_id
        for transition in plan.transitions
        if not transition.is_self_transition
    }
    roots = tuple(
        event_id for event_id in plan.journey_state.event_order if event_id not in incoming
    )
    if not roots:
        raise PreviewError("PREVIEW_ROOT_UNAVAILABLE", "Journey preview has no root event.")
    root_batches = {
        event_id: (
            _journey_root_batch(
                plan,
                event_id,
                rows=rows_per_table,
                seed=seed,
                ordinal=index,
            ),
        )
        for index, event_id in enumerate(roots)
    }
    maximum_batch_rows = min(
        settings.journey_batch_maximum_rows,
        max(rows_per_table * max(len(plan.events), 1) * 20, rows_per_table),
    )
    try:
        journey = JourneyScenarioEngine(
            job_seed=seed,
            maximum_batch_rows=maximum_batch_rows,
        ).execute(plan, root_batches, cancellation=cancellation)
    except (JourneyExecutionError, ValueError) as exc:
        raise PreviewError(
            "PREVIEW_GENERATION_FAILED",
            "Preview generation could not satisfy the compiled journey plan.",
        ) from exc
    cancellation.checkpoint()
    datasets = {dataset.dataset_id: dataset for dataset in plan.datasets}
    events = {event.event_id: event for event in plan.events}
    physical = materialize_physical_batches(plan, journey)
    preview_tables: list[PreviewTable] = []
    histogram_values: dict[tuple[str, str], np.ndarray[tuple[int], np.dtype[np.int64]]] = {}
    secret_fields: set[str] = set()
    for batch in physical:
        dataset = datasets[batch.dataset_id]
        sample_count = min(rows_per_table, len(batch.logical_ids))
        rows: list[dict[str, str | int | float | bool | None]] = []
        histogram_columns: dict[str, list[int]] = defaultdict(list)
        for row_index in range(sample_count):
            row, secrets = _base_row(dataset, seed=seed, row_index=row_index)
            secret_fields.update(secrets)
            event_id = str(batch.event_ids[row_index])
            event = events[event_id]
            timestamp = int(batch.timestamps_ms[row_index])
            row[event.timestamp_column] = _utc_iso(timestamp)
            histogram_columns[event.timestamp_column].append(timestamp)
            if event.discriminator is not None:
                row[event.discriminator[0]] = event.discriminator[1]
            for column, values in batch.actor_values.items():
                row[column] = _preview_scalar(values[row_index])
            for column, values in batch.correlation_values.items():
                row[column] = _preview_scalar(values[row_index])
            rows.append(row)
        for column, values in histogram_columns.items():
            histogram_values[(batch.dataset_id, column)] = np.asarray(values, dtype=np.int64)
        preview_tables.append(
            PreviewTable(
                dataset_id=batch.dataset_id,
                table_name=_safe_table_name(dataset),
                projected_rows=dataset.output_rows,
                sample_rows=tuple(rows),
            )
        )
    represented = {table.dataset_id for table in preview_tables}
    for dataset in plan.datasets:
        if dataset.dataset_id in represented:
            continue
        count = min(rows_per_table, dataset.output_rows or rows_per_table)
        rows: list[dict[str, str | int | float | bool | None]] = []
        for row_index in range(count):
            row, secrets = _base_row(dataset, seed=seed, row_index=row_index)
            rows.append(row)
            secret_fields.update(secrets)
        preview_tables.append(
            PreviewTable(
                dataset_id=dataset.dataset_id,
                table_name=_safe_table_name(dataset),
                projected_rows=dataset.output_rows,
                sample_rows=tuple(rows),
            )
        )
    return _PreviewData(
        tables=tuple(sorted(preview_tables, key=lambda item: item.dataset_id)),
        histogram_values=histogram_values,
        journey=journey,
        secret_fields=tuple(sorted(secret_fields)),
    )


def _preview_generation_inputs(
    plan: GenerationPlan,
    *,
    rows_per_table: int,
) -> tuple[list[Dataset], list[Relationship], dict[str, int]]:
    """Build detached model inputs for the production profile synthesizer."""

    datasets: list[Dataset] = []
    row_targets: dict[str, int] = {}
    for compiled in plan.datasets:
        dataset = Dataset(id=compiled.dataset_id, name=compiled.table_name, type="preview")
        primary_keys = set(compiled.primary_key_fields)
        dataset.fields = [
            Field(
                id=f"preview:{compiled.dataset_id}:{position}",
                dataset_id=compiled.dataset_id,
                name=name,
                data_type=data_type,
                is_primary_key=name in primary_keys,
                position=position,
            )
            for position, (name, data_type) in enumerate(compiled.field_types)
        ]
        datasets.append(dataset)
        row_targets[compiled.table_name] = min(
            rows_per_table,
            compiled.output_rows or rows_per_table,
        )
    relationships = [
        Relationship(
            id=compiled.relationship_id,
            source_id=compiled.source_dataset_id,
            target_id=compiled.target_dataset_id,
            relationship_type="one_to_many",
            source_column=compiled.column_pairs[0][0] if compiled.column_pairs else None,
            target_column=compiled.column_pairs[0][1] if compiled.column_pairs else None,
            column_pairs=[
                {
                    "source_column": source,
                    "target_column": target,
                    "role": role,
                }
                for source, target, role in compiled.column_pairs
            ],
        )
        for compiled in plan.relationships
    ]
    return datasets, relationships, row_targets


def _preview_profiles(
    plan: GenerationPlan,
    row_targets: dict[str, int],
) -> list[TableProfile]:
    """Create aggregate-only synthetic profiles; no source rows enter preview."""

    profiles: list[TableProfile] = []
    epoch_seconds = _PREVIEW_EPOCH_MS / 1_000
    for dataset in plan.datasets:
        total_rows = row_targets[dataset.table_name]
        primary_keys = set(dataset.primary_key_fields)
        columns: list[ColumnProfile] = []
        for name, data_type in dataset.field_types:
            normalized = data_type.upper()
            is_integer = any(token in normalized for token in ("INT", "NUMBER", "DECIMAL"))
            is_float = any(token in normalized for token in ("FLOAT", "DOUBLE", "REAL"))
            is_temporal = "DATE" in normalized or "TIME" in normalized
            is_boolean = "BOOL" in normalized
            distinct = total_rows if name in primary_keys else min(total_rows, 10)
            profile = ColumnProfile(
                column_name=name,
                data_type=data_type,
                total_rows=total_rows,
                null_count=0,
                null_rate=0.0,
                distinct_count=distinct,
                cardinality_ratio=distinct / total_rows if total_rows else 0.0,
            )
            if is_integer or is_float:
                profile.min_value = 1.0
                profile.max_value = float(max(total_rows, 1))
                profile.mean_value = (profile.min_value + profile.max_value) / 2
                profile.stddev_value = max(total_rows / math.sqrt(12), 1.0)
                profile.quantiles = [
                    1.0 + percentile * max(total_rows - 1, 0) for percentile in PERCENTILE_GRID
                ]
                profile.is_integer = is_integer
            elif is_temporal:
                maximum_seconds = epoch_seconds + max(total_rows - 1, 0) * 60
                profile.min_datetime = _utc_iso(_PREVIEW_EPOCH_MS)
                profile.max_datetime = _utc_iso(int(maximum_seconds * 1_000))
                profile.quantiles = [
                    epoch_seconds + percentile * (maximum_seconds - epoch_seconds)
                    for percentile in PERCENTILE_GRID
                ]
            elif is_boolean:
                profile.true_rate = 0.5
            else:
                profile.top_categories = [
                    _synthetic_token(0, dataset.dataset_id, name, index) for index in range(3)
                ]
                profile.top_category_freqs = [0.5, 0.3, 0.2]
                profile.min_length = 8
                profile.max_length = 20
                profile.avg_length = 14.0
            if name in primary_keys:
                profile.uniqueness = "declared"
                profile.pk_strategy = "sequential" if is_integer else "pattern"
            columns.append(profile)
        profiles.append(
            TableProfile(
                table_name=dataset.table_name,
                schema_name="preview",
                database="preview",
                total_rows=total_rows,
                columns=columns,
            )
        )
    return profiles


def _record_batch_rows(
    batch: pa.RecordBatch,
    dataset: CompiledDataset,
    *,
    remaining: int,
) -> tuple[list[dict[str, str | int | float | bool | None]], set[str]]:
    secret_names = {name for name in dataset.field_names if _is_secret(name)}
    rows: list[dict[str, str | int | float | bool | None]] = []
    for raw_row in batch.slice(0, remaining).to_pylist():
        rows.append(
            {
                name: _preview_scalar(value)
                for name, value in raw_row.items()
                if name not in secret_names
            }
        )
    return rows, {f"{dataset.dataset_id}.{name}" for name in secret_names}


def _timestamp_values(batch: pa.RecordBatch, dataset: CompiledDataset) -> dict[str, list[int]]:
    values: dict[str, list[int]] = {}
    types = dict(dataset.field_types)
    for column in dataset.field_names:
        normalized = types.get(column, "").upper()
        if "DATE" not in normalized and "TIME" not in normalized:
            continue
        index = batch.schema.get_field_index(column)
        if index < 0:
            continue
        timestamp_values, valid = arrow_timestamps_to_utc_ms(batch.column(index))
        values[column] = [
            int(value) for value, is_valid in zip(timestamp_values, valid, strict=True) if is_valid
        ]
    return values


def _tabular_preview(
    plan: GenerationPlan,
    *,
    rows_per_table: int,
    seed: int,
    cancellation: CancellationSignal,
) -> _PreviewData:
    model_datasets, model_relationships, row_targets = _preview_generation_inputs(
        plan,
        rows_per_table=rows_per_table,
    )
    synthesizer = ProfileSynthesizer(
        model_datasets,
        model_relationships,
        profiles=_preview_profiles(plan, row_targets),
        seed=seed,
        row_targets=row_targets,
    )
    synthesizer.train([])
    rows_by_dataset: dict[str, list[dict[str, str | int | float | bool | None]]] = {
        dataset.dataset_id: [] for dataset in plan.datasets
    }
    secrets: set[str] = set()
    datasets = {dataset.dataset_id: dataset for dataset in plan.datasets}
    histogram_values: dict[tuple[str, str], np.ndarray[tuple[int], np.dtype[np.int64]]] = {}

    def accept_batch(table_name: str, batch: pa.RecordBatch) -> None:
        cancellation.checkpoint()
        dataset = next(item for item in plan.datasets if item.table_name == table_name)
        remaining = rows_per_table - len(rows_by_dataset[dataset.dataset_id])
        rows, found = _record_batch_rows(batch, dataset, remaining=remaining)
        rows_by_dataset[dataset.dataset_id].extend(rows)
        secrets.update(found)
        for column, values in _timestamp_values(batch.slice(0, remaining), dataset).items():
            key = (dataset.dataset_id, column)
            existing = histogram_values.get(key, np.empty(0, dtype=np.int64))
            histogram_values[key] = np.concatenate((existing, np.asarray(values, dtype=np.int64)))

    try:
        if plan.mode is GenerationMode.TEMPORAL_DATASET:
            with tempfile.TemporaryDirectory(prefix="chitral-preview-") as temporary:
                result = execute_temporal_dataset(
                    synthesizer,
                    plan,
                    Path(temporary) / "accepted",
                    seed=seed,
                    batch_size=rows_per_table,
                    cancellation=cancellation,
                )
                for dataset_id, path in result.artifact_paths.items():
                    dataset = datasets[dataset_id]
                    for batch in pq.ParquetFile(path).iter_batches(batch_size=rows_per_table):
                        accept_batch(dataset.table_name, batch)
        else:
            synthesizer.generate_to_sink(accept_batch)
    except PreviewError:
        raise
    except Exception as exc:
        raise PreviewError(
            "PREVIEW_GENERATION_FAILED",
            "Preview generation could not satisfy the compiled dataset plan.",
        ) from exc
    cancellation.checkpoint()

    tables = tuple(
        PreviewTable(
            dataset_id=dataset.dataset_id,
            table_name=_safe_table_name(dataset),
            projected_rows=dataset.output_rows,
            sample_rows=tuple(rows_by_dataset[dataset.dataset_id]),
        )
        for dataset in sorted(datasets.values(), key=lambda item: item.dataset_id)
    )
    return _PreviewData(tables, histogram_values, None, tuple(sorted(secrets)))


def _histograms(
    values_by_subject: dict[tuple[str, str], np.ndarray[tuple[int], np.dtype[np.int64]]],
    *,
    maximum_bins: int,
) -> tuple[PreviewTimestampHistogram, ...]:
    results: list[PreviewTimestampHistogram] = []
    for (dataset_id, column), values in sorted(values_by_subject.items()):
        if not len(values):
            continue
        bin_count = min(maximum_bins, max(1, math.ceil(math.sqrt(len(values)))))
        minimum = int(values.min())
        maximum = int(values.max())
        if minimum == maximum:
            edges = np.asarray([minimum, maximum + 1], dtype=np.int64)
        else:
            edges = np.linspace(minimum, maximum + 1, bin_count + 1).astype(np.int64)
            edges = np.unique(edges)
        counts, edges = np.histogram(values, bins=edges)
        bins = tuple(
            PreviewHistogramBin(
                start_utc=_utc_datetime(int(edges[index])),
                end_utc=_utc_datetime(int(edges[index + 1])),
                count=int(count),
            )
            for index, count in enumerate(counts)
        )
        results.append(
            PreviewTimestampHistogram(dataset_id=dataset_id, timestamp_column=column, bins=bins)
        )
    return tuple(results)


def _quality_observations(
    plan: GenerationPlan,
    data: _PreviewData,
    *,
    rows_per_table: int,
) -> tuple[QualityObservation, ...]:
    total_rows = sum(len(table.sample_rows) for table in data.tables)
    datasets = {dataset.dataset_id: dataset for dataset in plan.datasets}
    tables = {table.dataset_id: table for table in data.tables}
    schema_violations = 0
    uniqueness_violations = 0
    for dataset_id, table in tables.items():
        dataset = datasets[dataset_id]
        expected = {field for field in dataset.field_names if not _is_secret(field)}
        for row in table.sample_rows:
            schema_violations += len(set(row) ^ expected)
        for key in dataset.primary_key_fields:
            values = [row.get(key) for row in table.sample_rows]
            uniqueness_violations += len(values) - len(set(values))
    fk_orphans = 0
    for relationship in plan.relationships:
        source_table = tables.get(relationship.source_dataset_id)
        target_table = tables.get(relationship.target_dataset_id)
        if source_table is None or target_table is None:
            continue
        for source_column, target_column, role in relationship.column_pairs:
            if role != "join_key":
                continue
            source_values = {row.get(source_column) for row in source_table.sample_rows}
            fk_orphans += sum(
                row.get(target_column) not in source_values for row in target_table.sample_rows
            )
    row_violations = sum(max(0, len(table.sample_rows) - rows_per_table) for table in data.tables)
    ordering_violations = 0
    if data.journey is not None:
        timestamps = {
            int(logical_id): int(timestamp)
            for batch in data.journey.events
            for logical_id, timestamp in zip(
                batch.logical_ids,
                batch.timestamps_ms,
                strict=True,
            )
        }
        ordering_violations = sum(
            int(timestamp < timestamps.get(int(predecessor), timestamp))
            for batch in data.journey.events
            for predecessor, timestamp in zip(
                batch.predecessor_ids,
                batch.timestamps_ms,
                strict=True,
            )
            if int(predecessor) != 0
        )
    observations: list[QualityObservation] = [
        QualityObservation(
            "SCHEMA_CONTRACT_VIOLATION",
            QualitySeverity.BLOCKING,
            "all_tables",
            len(plan.datasets),
            schema_violations,
            schema_violations,
            0,
            "Generated schemas match the immutable preview plan.",
        ),
        QualityObservation(
            "ROW_COUNT_VIOLATION",
            QualitySeverity.BLOCKING,
            "preview_caps",
            len(plan.datasets),
            row_violations,
            total_rows,
            rows_per_table,
            "Preview row counts remain within the accepted cap.",
        ),
        QualityObservation(
            "UNIQUENESS_VIOLATION",
            QualitySeverity.BLOCKING,
            "declared_keys",
            total_rows,
            uniqueness_violations,
            uniqueness_violations,
            0,
            "Declared preview keys are unique.",
        ),
        QualityObservation(
            "FK_ORPHAN_VIOLATION",
            QualitySeverity.BLOCKING,
            "relationships",
            len(plan.relationships),
            fk_orphans,
            fk_orphans,
            0,
            "Preview relationship keys contain no orphans.",
        ),
        QualityObservation(
            "ORDERING_VIOLATION",
            QualitySeverity.BLOCKING,
            "ordering_rules",
            total_rows,
            ordering_violations,
            ordering_violations,
            0,
            "Preview ordering rules are satisfied.",
        ),
    ]
    temporal_violations = 0
    if data.journey is not None:
        temporal_violations = sum(item.delay_violations for item in data.journey.transitions)
    observations.append(
        QualityObservation(
            "TEMPORAL_RULE_VIOLATION",
            QualitySeverity.BLOCKING,
            "temporal_rules",
            len(plan.temporal_constraints),
            temporal_violations,
            temporal_violations,
            0,
            "Temporal constraints are independently verified.",
        )
    )
    if data.journey is not None:
        transitions = {item.transition_id: item for item in plan.transitions}
        for quality in data.journey.transitions:
            expected = transitions[quality.transition_id].probability
            tolerance = (
                max(0.01, 3 * math.sqrt(expected * (1 - expected) / quality.eligible))
                if quality.eligible
                else 0.01
            )
            outside = abs(quality.selection_rate - expected) > tolerance
            observations.append(
                QualityObservation(
                    "TRANSITION_RATE_VIOLATION",
                    QualitySeverity.WARNING,
                    quality.transition_id,
                    quality.eligible,
                    int(outside),
                    quality.selection_rate,
                    tolerance,
                    "Preview transition rate is compared with its statistical tolerance.",
                )
            )
            observations.append(
                QualityObservation(
                    "DELAY_DISTRIBUTION_VIOLATION",
                    QualitySeverity.BLOCKING,
                    quality.transition_id,
                    quality.emitted_successors,
                    quality.delay_violations,
                    quality.maximum_delay_ms,
                    transitions[quality.transition_id].delay.maximum_delay_ms,
                    "Transition delays remain inside compiled distribution bounds.",
                )
            )
        correlation_violations = sum(item.mismatches for item in data.journey.correlations)
        correlation_evaluated = sum(item.propagated for item in data.journey.correlations)
    else:
        observations.extend(
            (
                QualityObservation(
                    "TRANSITION_RATE_VIOLATION",
                    QualitySeverity.INFO,
                    "not_applicable",
                    0,
                    0,
                    None,
                    None,
                    "No journey transitions apply to this preview.",
                ),
                QualityObservation(
                    "DELAY_DISTRIBUTION_VIOLATION",
                    QualitySeverity.INFO,
                    "not_applicable",
                    0,
                    0,
                    None,
                    None,
                    "No journey delay distributions apply to this preview.",
                ),
            )
        )
        correlation_violations = 0
        correlation_evaluated = 0
    observations.append(
        QualityObservation(
            "CORRELATION_VIOLATION",
            QualitySeverity.BLOCKING,
            "actor_and_correlation",
            correlation_evaluated,
            correlation_violations,
            correlation_violations,
            0,
            "Actor and declared correlation propagation is independently verified.",
        )
    )
    observations.append(
        QualityObservation(
            "PRIVACY_POLICY_VIOLATION",
            QualitySeverity.BLOCKING,
            "preview_fields",
            sum(len(dataset.field_names) for dataset in plan.datasets),
            len(data.secret_fields),
            len(data.secret_fields),
            0,
            "Secret and authentication fields are prohibited from preview output.",
        )
    )
    return tuple(observations)


class GenerationPreviewService:
    """Construct a deterministic preview; this type has no output-adapter dependency."""

    def __init__(
        self,
        *,
        signing_key: str | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._signer = QualitySigner(signing_key or settings.quality_signing_key)
        self._clock = clock

    def preview(
        self,
        *,
        spec_id: str,
        version: int,
        specification: GenerationSpec,
        plan: GenerationPlan,
        rows_per_table: int | None = None,
        cancellation: CancellationSignal | None = None,
    ) -> GenerationPreviewResponse:
        requested_rows = rows_per_table or settings.preview_default_rows_per_table
        maximum_rows = min(settings.preview_maximum_rows_per_table, 500)
        if requested_rows > maximum_rows:
            raise PreviewError(
                "PREVIEW_ROW_LIMIT_EXCEEDED",
                "Requested preview rows exceed the configured maximum.",
                status_code=413,
            )
        if content_hash(specification) != plan.spec_hash:
            raise PreviewError(
                "PREVIEW_PLAN_MISMATCH",
                "Published specification and immutable execution plan do not match.",
            )
        deadline_cancellation = _DeadlineCancellation(
            settings.preview_deadline_seconds,
            clock=self._clock,
        )
        active_cancellation: CancellationSignal = (
            _CompositeCancellation(deadline_cancellation, cancellation)
            if cancellation is not None
            else deadline_cancellation
        )
        active_cancellation.checkpoint()
        seed = specification.seed_policy.explicit_seed or 0
        execution_id = hashlib.sha256(
            f"preview|{spec_id}|{version}|{plan.spec_hash}|{seed}|{requested_rows}".encode()
        ).hexdigest()
        if plan.mode is GenerationMode.JOURNEY_SCENARIO:
            data = _journey_preview(
                plan,
                rows_per_table=requested_rows,
                seed=seed,
                cancellation=active_cancellation,
            )
        else:
            data = _tabular_preview(
                plan,
                rows_per_table=requested_rows,
                seed=seed,
                cancellation=active_cancellation,
            )
        active_cancellation.checkpoint()
        report = default_quality_registry().evaluate(
            _quality_observations(plan, data, rows_per_table=requested_rows),
            spec_hash=plan.spec_hash,
            execution_id=execution_id,
        )
        attestation: QualityAttestation = self._signer.issue(report)
        diagnostics = tuple(
            {
                "code": result.code,
                "severity": result.severity.value,
                "subject": result.subject,
                "violation_count": result.violation_count,
                "message": result.safe_message,
            }
            for result in report.results
            if result.violation_count > 0
        )[: settings.preview_maximum_diagnostics]
        transition_summaries = (
            tuple(
                PreviewTransitionSummary(
                    transition_id=item.transition_id,
                    eligible=item.eligible,
                    selected_predecessors=item.selected_predecessors,
                    emitted_successors=item.emitted_successors,
                    selection_rate=item.selection_rate,
                    delay_quantiles_ms=item.delay_quantiles_ms,
                )
                for item in data.journey.transitions
            )
            if data.journey is not None
            else ()
        )
        response = GenerationPreviewResponse(
            spec_id=spec_id,
            version=version,
            content_hash=plan.spec_hash,
            execution_id=execution_id,
            effective_seed=seed,
            rows_per_table_cap=requested_rows,
            serialized_bytes=0,
            projection=PreviewProjection(
                estimated_rows=plan.estimated_rows,
                estimated_anchor_rows=plan.temporal_state.estimated_anchor_rows,
                estimated_anchor_bytes=plan.temporal_state.estimated_anchor_bytes,
                estimated_journey_rows=plan.journey_state.estimated_maximum_rows,
                physical_table_count=len(plan.datasets),
            ),
            tables=data.tables,
            timestamp_histograms=_histograms(
                data.histogram_values,
                maximum_bins=settings.preview_maximum_histogram_bins,
            ),
            transitions=transition_summaries,
            diagnostics=diagnostics,
            quality=attestation,
        )
        serialized_bytes = 0
        for _ in range(3):
            response = response.model_copy(update={"serialized_bytes": serialized_bytes})
            measured = len(
                json.dumps(
                    response.model_dump(mode="json"),
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            if measured == serialized_bytes:
                break
            serialized_bytes = measured
        response = response.model_copy(update={"serialized_bytes": serialized_bytes})
        if serialized_bytes > settings.preview_maximum_bytes:
            raise PreviewError(
                "PREVIEW_BYTE_LIMIT_EXCEEDED",
                "Serialized preview exceeds the configured byte limit.",
                status_code=413,
            )
        active_cancellation.checkpoint()
        return response
