"""Staged temporal execution over profile-engine Parquet artifacts.

The profile engine remains the sole owner of base relational generation. Its
private Parquet output is transformed batch-wise, independently verified, and
atomically promoted only after every temporal rule passes.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.artifacts import ParquetArtifactWriter
from app.generation.specs.compiler import (
    CompiledEventDefinition,
    CompiledTemporalConstraint,
    GenerationPlan,
)
from app.generation.specs.domain import GenerationMode
from app.generation.temporal.direct import DirectTemporalStage
from app.generation.temporal.quality import TemporalRuleCollector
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

if TYPE_CHECKING:
    from app.generation.contracts import CancellationSignal
    from app.generation.engine import ProfileSynthesizer


class _NeverCancelled:
    deadline: datetime | None = None

    def checkpoint(self) -> None:
        return


@dataclass(frozen=True, slots=True)
class TemporalExecutionResult:
    artifact_paths: dict[str, Path]
    profile_quality_score: float
    profile_warnings: tuple[str, ...]
    temporal_quality: tuple[dict[str, object], ...]
    peak_anchor_state_bytes: int
    anchor_state_strategy: str


@dataclass(frozen=True, slots=True)
class _ReferenceMapping:
    anchor_dataset_id: str
    anchor_column: str
    anchor_key_columns: tuple[str, ...]
    target_dataset_id: str
    target_column: str
    target_key_columns: tuple[str, ...]
    anchor_event: CompiledEventDefinition | None
    target_event: CompiledEventDefinition | None
    row_aligned: bool = False


class _AnchorIndex:
    """Bounded key/timestamp index that spills to job-scoped SQLite."""

    def __init__(self, *, memory_limit_bytes: int, spill_path: Path) -> None:
        if memory_limit_bytes < 1:
            raise ValueError("temporal anchor memory limit must be positive")
        self._limit = memory_limit_bytes
        self._spill_path = spill_path
        self._memory: dict[str, list[int | None]] | None = {}
        self._connection: sqlite3.Connection | None = None
        self.estimated_bytes = 0
        self.peak_bytes = 0

    @property
    def strategy(self) -> str:
        return "sqlite_spill" if self._connection is not None else "memory"

    def add(self, keys: list[tuple[object, ...]], values: list[int | None]) -> None:
        if len(keys) != len(values):
            raise ValueError("anchor keys and values must align")
        for key, value in zip(keys, values, strict=True):
            encoded = _encode_key(key)
            if encoded is None:
                continue
            if self._connection is None:
                assert self._memory is not None
                bucket = self._memory.setdefault(encoded, [])
                bucket.append(value)
                self.estimated_bytes += len(encoded) + 24
                self.peak_bytes = max(self.peak_bytes, self.estimated_bytes)
                if self.estimated_bytes > self._limit:
                    self._spill()
            else:
                self._insert_sqlite(encoded, value)
        if self._connection is not None:
            self._connection.commit()

    def resolve(
        self,
        keys: list[tuple[object, ...]],
        logical_row_ids: np.ndarray,
    ) -> ResolvedAnchor:
        values = np.zeros(len(keys), dtype=np.int64)
        valid = np.zeros(len(keys), dtype=bool)
        for index, (key, row_id) in enumerate(zip(keys, logical_row_ids, strict=True)):
            encoded = _encode_key(key)
            if encoded is None:
                continue
            bucket = self._get(encoded)
            if not bucket:
                continue
            selected = bucket[int(row_id) % len(bucket)]
            if selected is not None:
                values[index] = selected
                valid[index] = True
        return ResolvedAnchor(values, valid)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _spill(self) -> None:
        self._spill_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._spill_path)
        connection.execute(
            "CREATE TABLE anchors (key TEXT NOT NULL, ordinal INTEGER NOT NULL, "
            "value INTEGER, PRIMARY KEY (key, ordinal))"
        )
        assert self._memory is not None
        for key, bucket in self._memory.items():
            connection.executemany(
                "INSERT INTO anchors(key, ordinal, value) VALUES (?, ?, ?)",
                ((key, ordinal, value) for ordinal, value in enumerate(bucket)),
            )
        connection.commit()
        self._memory = None
        self._connection = connection
        self.estimated_bytes = 0

    def _insert_sqlite(self, key: str, value: int | None) -> None:
        assert self._connection is not None
        row = self._connection.execute(
            "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM anchors WHERE key = ?",
            (key,),
        ).fetchone()
        ordinal = int(row[0]) if row is not None else 0
        self._connection.execute(
            "INSERT INTO anchors(key, ordinal, value) VALUES (?, ?, ?)",
            (key, ordinal, value),
        )

    def _get(self, key: str) -> list[int | None]:
        if self._connection is None:
            assert self._memory is not None
            return self._memory.get(key, [])
        rows = self._connection.execute(
            "SELECT value FROM anchors WHERE key = ? ORDER BY ordinal",
            (key,),
        ).fetchall()
        return [int(row[0]) if row[0] is not None else None for row in rows]


def execute_temporal_dataset(
    synthesizer: ProfileSynthesizer,
    plan: GenerationPlan,
    output_dir: Path,
    *,
    seed: int,
    batch_size: int = 100_000,
    anchor_memory_limit_bytes: int | None = None,
    cancellation: CancellationSignal | None = None,
    scale: float = 1.0,
) -> TemporalExecutionResult:
    """Generate, temporally constrain, verify, then atomically publish files."""

    if plan.mode is not GenerationMode.TEMPORAL_DATASET:
        raise TemporalStageError(
            "TEMPORAL_MODE_REQUIRED",
            "The temporal executor accepts only temporal_dataset plans.",
        )
    if batch_size < 1:
        raise ValueError("temporal batch size must be positive")
    state_limit = (
        anchor_memory_limit_bytes
        if anchor_memory_limit_bytes is not None
        else plan.temporal_state.memory_limit_bytes
    )
    if output_dir.exists():
        raise FileExistsError("temporal output directory must not already exist")
    signal = cancellation or _NeverCancelled()
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=".chitral-temporal-", dir=output_dir.parent))
    base_dir = root / "base"
    final_dir = root / "accepted"
    base_dir.mkdir()
    final_dir.mkdir()
    promoted = False

    try:
        signal.checkpoint()
        direct_stage = (
            DirectTemporalStage(plan, seed=seed, cancellation=signal)
            if DirectTemporalStage.supports(plan)
            and (
                plan.temporal_state.estimated_anchor_bytes is None
                or plan.temporal_state.estimated_anchor_bytes <= state_limit
            )
            else None
        )
        generation_dir = final_dir if direct_stage is not None else base_dir
        if direct_stage is not None:
            synthesizer.configure_temporal_stage(direct_stage)
        with ParquetArtifactWriter(generation_dir) as writer:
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
            raise TemporalStageError(
                "RELATIONAL_QUALITY_BLOCKED",
                "Base relational generation failed a hard quality contract.",
            )
        generated_paths = {
            item.dataset_id: generation_dir / f"{item.table_name}.parquet" for item in plan.datasets
        }
        missing = sorted(str(path) for path in generated_paths.values() if not path.exists())
        if missing:
            raise TemporalStageError(
                "TEMPORAL_BASE_ARTIFACT_MISSING",
                "The profile engine did not produce every planned dataset artifact.",
            )

        if direct_stage is not None:
            temporal_collectors = direct_stage.collectors
            peak_state = synthesizer.temporal_retained_bytes
            strategy = "direct_memory"
        elif not plan.temporal_constraints:
            for path in generated_paths.values():
                shutil.copy2(path, final_dir / path.name)
            temporal_collectors = {}
            peak_state = 0
            strategy = "none"
        else:
            temporal_collectors, peak_state, strategy = _transform_artifacts(
                plan,
                generated_paths,
                final_dir,
                seed=seed,
                batch_size=batch_size,
                anchor_memory_limit_bytes=state_limit,
                cancellation=signal,
                work_dir=root / "state",
            )
        violations = {
            rule_id: collector.violated
            for rule_id, collector in temporal_collectors.items()
            if collector.violated
        }
        if violations:
            raise TemporalStageError(
                "TEMPORAL_QUALITY_BLOCKED",
                "Independent temporal verification found rule violations.",
            )
        signal.checkpoint()
        os.replace(final_dir, output_dir)
        promoted = True
        artifact_paths = {
            item.table_name: output_dir / f"{item.table_name}.parquet" for item in plan.datasets
        }
        return TemporalExecutionResult(
            artifact_paths=artifact_paths,
            profile_quality_score=profile_score,
            profile_warnings=tuple(profile_warnings),
            temporal_quality=tuple(
                temporal_collectors[key].as_dict() for key in sorted(temporal_collectors)
            ),
            peak_anchor_state_bytes=peak_state,
            anchor_state_strategy=strategy,
        )
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        if promoted and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _transform_artifacts(
    plan: GenerationPlan,
    base_paths: dict[str, Path],
    final_dir: Path,
    *,
    seed: int,
    batch_size: int,
    anchor_memory_limit_bytes: int,
    cancellation: CancellationSignal,
    work_dir: Path,
) -> tuple[dict[str, TemporalRuleCollector], int, str]:
    datasets = {item.dataset_id: item for item in plan.datasets}
    paths = {dataset_id: base_paths[dataset_id] for dataset_id in datasets}
    events = {item.event_id: item for item in plan.events}
    rules_by_target: dict[str, list[CompiledTemporalConstraint]] = defaultdict(list)
    for rule in plan.temporal_constraints:
        rules_by_target[rule.target_ref].append(rule)

    collectors: dict[str, TemporalRuleCollector] = {}
    stage = TemporalGenerationStage(job_seed=seed, collectors=collectors)
    peak_state = 0
    strategies: set[str] = set()
    processed_targets: set[str] = set()
    ordered_targets = [ref for ref in plan.dependency_view.temporal_order if ref in rules_by_target]
    ordered_targets.extend(sorted(set(rules_by_target) - set(ordered_targets)))

    for target_ref in ordered_targets:
        cancellation.checkpoint()
        rules = sorted(rules_by_target[target_ref], key=lambda item: item.constraint_id)
        mappings = [_reference_mapping(plan, events, rule.anchor_ref, target_ref) for rule in rules]
        target_dataset_id = mappings[0].target_dataset_id
        if any(item.target_dataset_id != target_dataset_id for item in mappings):
            raise TemporalStageError(
                "TEMPORAL_TARGET_MAPPING_UNSUPPORTED",
                "Temporal rules for one target resolve to different physical datasets.",
            )
        source_path = paths[target_dataset_id]
        target_path = work_dir / f"{target_dataset_id}-{len(processed_targets)}.parquet"
        target_path.parent.mkdir(parents=True, exist_ok=True)
        indices: dict[str, _AnchorIndex] = {}
        try:
            for rule, mapping in zip(rules, mappings, strict=True):
                if mapping.row_aligned:
                    continue
                index = _build_anchor_index(
                    mapping,
                    paths[mapping.anchor_dataset_id],
                    batch_size=batch_size,
                    memory_limit_bytes=anchor_memory_limit_bytes,
                    spill_path=work_dir / f"anchor-{rule.constraint_id}.sqlite",
                    cancellation=cancellation,
                )
                indices[rule.constraint_id] = index
                peak_state = max(peak_state, index.peak_bytes)
                strategies.add(index.strategy)
            _rewrite_target(
                source_path,
                target_path,
                target_ref=target_ref,
                target_event=mappings[0].target_event,
                mappings=mappings,
                rules=rules,
                indices=indices,
                stage=stage,
                batch_size=batch_size,
                cancellation=cancellation,
            )
        finally:
            for index in indices.values():
                strategies.add(index.strategy)
                index.close()
        paths[target_dataset_id] = target_path
        processed_targets.add(target_ref)

    for dataset_id, dataset in datasets.items():
        shutil.copy2(paths[dataset_id], final_dir / f"{dataset.table_name}.parquet")
    strategy = "+".join(sorted(strategies)) if strategies else "row_aligned"
    return collectors, peak_state, strategy


def _reference_mapping(
    plan: GenerationPlan,
    events: dict[str, CompiledEventDefinition],
    anchor_ref: str,
    target_ref: str,
) -> _ReferenceMapping:
    anchor_event = (
        events.get(anchor_ref.removeprefix("event:")) if anchor_ref.startswith("event:") else None
    )
    target_event = (
        events.get(target_ref.removeprefix("event:")) if target_ref.startswith("event:") else None
    )
    anchor_dataset, anchor_column = _reference_dataset_column(plan, events, anchor_ref)
    target_dataset, target_column = _reference_dataset_column(plan, events, target_ref)

    if anchor_dataset == target_dataset and anchor_event is None and target_event is None:
        return _ReferenceMapping(
            anchor_dataset,
            anchor_column,
            (),
            target_dataset,
            target_column,
            (),
            anchor_event,
            target_event,
            row_aligned=True,
        )
    if anchor_event is not None and target_event is not None:
        return _ReferenceMapping(
            anchor_dataset,
            anchor_column,
            tuple(pair[1] for pair in anchor_event.actor_key_pairs)
            + anchor_event.correlation_columns,
            target_dataset,
            target_column,
            tuple(pair[1] for pair in target_event.actor_key_pairs)
            + target_event.correlation_columns,
            anchor_event,
            target_event,
        )
    if target_event is not None and anchor_dataset == target_event.actor_dataset_id:
        return _ReferenceMapping(
            anchor_dataset,
            anchor_column,
            tuple(pair[0] for pair in target_event.actor_key_pairs),
            target_dataset,
            target_column,
            tuple(pair[1] for pair in target_event.actor_key_pairs),
            anchor_event,
            target_event,
        )
    relationship = next(
        (
            item
            for item in plan.relationships
            if item.source_dataset_id == anchor_dataset and item.target_dataset_id == target_dataset
        ),
        None,
    )
    if relationship is not None:
        pairs = [pair for pair in relationship.column_pairs if pair[2] == "join_key"]
        return _ReferenceMapping(
            anchor_dataset,
            anchor_column,
            tuple(pair[0] for pair in pairs),
            target_dataset,
            target_column,
            tuple(pair[1] for pair in pairs),
            anchor_event,
            target_event,
        )
    raise TemporalStageError(
        "TEMPORAL_ANCHOR_MAPPING_UNAVAILABLE",
        "No supported actor or direct relational key mapping resolves the temporal anchor.",
    )


def _reference_dataset_column(
    plan: GenerationPlan,
    events: dict[str, CompiledEventDefinition],
    reference: str,
) -> tuple[str, str]:
    if reference.startswith("event:"):
        event = events.get(reference.removeprefix("event:"))
        if event is None:
            raise TemporalStageError(
                "TEMPORAL_EVENT_UNAVAILABLE",
                "A compiled temporal event reference is unavailable.",
            )
        return event.dataset_id, event.timestamp_column
    if reference.startswith("field:"):
        _, dataset_id, column = reference.split(":", 2)
        return dataset_id, column
    raise TemporalStageError(
        "TEMPORAL_REFERENCE_INVALID",
        "A compiled temporal reference has an unsupported format.",
    )


def _build_anchor_index(
    mapping: _ReferenceMapping,
    path: Path,
    *,
    batch_size: int,
    memory_limit_bytes: int,
    spill_path: Path,
    cancellation: CancellationSignal,
) -> _AnchorIndex:
    index = _AnchorIndex(memory_limit_bytes=memory_limit_bytes, spill_path=spill_path)
    parquet = pq.ParquetFile(path)
    columns = [mapping.anchor_column, *mapping.anchor_key_columns]
    if mapping.anchor_event is not None and mapping.anchor_event.discriminator is not None:
        columns.append(mapping.anchor_event.discriminator[0])
    for batch in parquet.iter_batches(batch_size=batch_size, columns=list(dict.fromkeys(columns))):
        cancellation.checkpoint()
        mask = _event_mask(batch, mapping.anchor_event)
        timestamp, valid = arrow_timestamps_to_utc_ms(_column(batch, mapping.anchor_column))
        keys = _keys(batch, mapping.anchor_key_columns, mask)
        selected_values = [
            int(value) if is_valid else None
            for value, is_valid in zip(timestamp[mask], valid[mask], strict=True)
        ]
        index.add(keys, selected_values)
    return index


def _rewrite_target(
    source_path: Path,
    target_path: Path,
    *,
    target_ref: str,
    target_event: CompiledEventDefinition | None,
    mappings: list[_ReferenceMapping],
    rules: list[CompiledTemporalConstraint],
    indices: dict[str, _AnchorIndex],
    stage: TemporalGenerationStage,
    batch_size: int,
    cancellation: CancellationSignal,
) -> None:
    parquet = pq.ParquetFile(source_path)
    writer: pq.ParquetWriter | None = None
    row_offset = 0
    try:
        for batch_index, batch in enumerate(parquet.iter_batches(batch_size=batch_size)):
            cancellation.checkpoint()
            mask = _event_mask(batch, target_event)
            selected = np.nonzero(mask)[0]
            if not len(selected):
                if writer is None:
                    writer = pq.ParquetWriter(target_path, batch.schema)
                writer.write_batch(batch)
                row_offset += batch.num_rows
                continue
            target_column = mappings[0].target_column
            preferred, preferred_valid = arrow_timestamps_to_utc_ms(_column(batch, target_column))
            logical_ids = row_offset + selected.astype(np.int64)
            anchors: dict[str, ResolvedAnchor] = {}
            for rule, mapping in zip(rules, mappings, strict=True):
                if mapping.row_aligned:
                    anchor_values, anchor_valid = arrow_timestamps_to_utc_ms(
                        _column(batch, mapping.anchor_column)
                    )
                    anchors[rule.constraint_id] = ResolvedAnchor(
                        anchor_values[selected], anchor_valid[selected]
                    )
                else:
                    target_keys = _keys(batch, mapping.target_key_columns, mask)
                    anchors[rule.constraint_id] = indices[rule.constraint_id].resolve(
                        target_keys,
                        logical_ids,
                    )
            stage_plan = TemporalStagePlan(
                target_ref=target_ref,
                timestamp_semantics=rules[0].target_timestamp_semantics,
                rules=tuple(
                    TemporalRulePlan(
                        rule.constraint_id,
                        rule.minimum_delay_ms,
                        rule.maximum_delay_ms,
                        rule.null_behavior,
                    )
                    for rule in rules
                ),
            )
            result = stage.process_batch(
                stage_plan,
                TemporalBatch(
                    logical_row_ids=logical_ids,
                    preferred_ms=preferred[selected],
                    preferred_valid=preferred_valid[selected],
                    anchors=anchors,
                ),
                batch_index=batch_index,
                cancellation=cancellation,
            )
            preferred[selected] = result.values_ms
            preferred_valid[selected] = result.valid
            replacement = utc_ms_to_arrow(
                preferred,
                preferred_valid,
                semantics=stage_plan.timestamp_semantics,
                original_type=_column(batch, target_column).type,
            )
            column_index = batch.schema.get_field_index(target_column)
            output = batch.set_column(column_index, target_column, replacement)
            if writer is None:
                writer = pq.ParquetWriter(target_path, output.schema)
            writer.write_batch(output)
            row_offset += batch.num_rows
    finally:
        if writer is not None:
            writer.close()


def _event_mask(
    batch: pa.RecordBatch,
    event: CompiledEventDefinition | None,
) -> np.ndarray:
    if event is None or event.discriminator is None:
        return np.ones(batch.num_rows, dtype=bool)
    column, expected = event.discriminator
    return np.asarray(
        [value == expected for value in _column(batch, column).to_pylist()],
        dtype=bool,
    )


def _keys(
    batch: pa.RecordBatch,
    columns: tuple[str, ...],
    mask: np.ndarray,
) -> list[tuple[object, ...]]:
    if not columns:
        return [(int(index),) for index in np.nonzero(mask)[0]]
    materialized = [_column(batch, column).to_pylist() for column in columns]
    return [tuple(values[index] for values in materialized) for index in np.nonzero(mask)[0]]


def _column(batch: pa.RecordBatch, name: str) -> pa.Array:
    index = batch.schema.get_field_index(name)
    if index < 0:
        raise TemporalStageError(
            "TEMPORAL_COLUMN_UNAVAILABLE",
            "A compiled temporal column is missing from the generated artifact.",
        )
    return batch.column(index)


def _encode_key(key: tuple[object, ...]) -> str | None:
    if any(value is None for value in key):
        return None
    return json.dumps(key, sort_keys=True, separators=(",", ":"), default=str)
