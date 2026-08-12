"""Atomic downloadable-Parquet reference output adapter.

Data is written beneath an injected server-owned root. Callers select a
registered output ID, never a path. A bundle becomes visible only when the
validated staging directory is atomically renamed into the accepted area.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel

from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical
from app.core.config import settings
from app.generation.contracts import ENGINE_VERSION, CancellationSignal
from app.generation.output.planning import OUTPUT_IDENTIFIER, build_table_plans
from app.generation.output.types import (
    OutputAdapterError,
    OutputManifest,
    OutputPartSummary,
    OutputPlan,
    OutputStageSummary,
    OutputTablePlan,
    OutputTableSummary,
    OutputValidation,
)
from app.generation.quality_gates import QualityAttestation, QualitySigner
from app.generation.specs.compiler import CompiledOutput, GenerationPlan
from app.generation.specs.domain import WritePolicy

_ModelT = TypeVar("_ModelT", bound=BaseModel)


@dataclass(slots=True)
class _TableRuntime:
    schema: pa.Schema | None = None
    writer: pq.ParquetWriter | None = None
    writer_path: Path | None = None
    current_estimated_bytes: int = 0
    current_rows: int = 0
    next_part: int = 0
    parts: list[tuple[Path, int]] = field(default_factory=list)


@dataclass(slots=True)
class _Runtime:
    initialized: bool = False
    finalized: bool = False
    tables: dict[str, _TableRuntime] = field(default_factory=dict)


class ParquetOutputAdapter:
    """Reference adapter retaining one-table/one-file download compatibility."""

    adapter_type = "parquet"

    def __init__(
        self,
        root: Path,
        *,
        signer: QualitySigner,
        target_part_bytes: int | None = None,
        maximum_parts_per_table: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        effective_target = (
            settings.output_target_part_bytes if target_part_bytes is None else target_part_bytes
        )
        effective_maximum = (
            settings.output_maximum_parts_per_table
            if maximum_parts_per_table is None
            else maximum_parts_per_table
        )
        if effective_target < 1 or effective_maximum < 1:
            raise ValueError("output part limits must be positive")
        self._root = root
        self._signer = signer
        self._target_part_bytes = effective_target
        self._maximum_parts = effective_maximum
        self._clock = clock or (lambda: datetime.now(UTC))
        self._runtime: dict[str, _Runtime] = {}

    def plan(
        self,
        generation_plan: GenerationPlan,
        output: CompiledOutput,
        *,
        execution_id: str,
        effective_seed: int,
    ) -> OutputPlan:
        """Purely validate mappings and return an immutable bounded plan."""

        if output.output_type != "parquet":
            raise OutputAdapterError(
                "OUTPUT_ADAPTER_UNAVAILABLE",
                "The requested output adapter is not installed.",
            )
        if output.write_policy is not WritePolicy.CREATE:
            raise OutputAdapterError(
                "OUTPUT_WRITE_POLICY_UNSUPPORTED",
                "Downloadable Parquet bundles support create policy only.",
            )
        if not OUTPUT_IDENTIFIER.fullmatch(output.output_id):
            raise OutputAdapterError("OUTPUT_IDENTIFIER_INVALID", "Output ID is invalid.")
        table_plans = build_table_plans(
            generation_plan,
            output,
            target_part_bytes=self._target_part_bytes,
            maximum_parts_per_table=self._maximum_parts,
            allow_partitions=False,
        )
        stage_id = hashlib.sha256(
            f"stage|{execution_id}|{output.output_id}|{generation_plan.spec_hash}".encode()
        ).hexdigest()
        return OutputPlan(
            adapter_type=self.adapter_type,
            output_id=output.output_id,
            execution_id=execution_id,
            stage_id=stage_id,
            spec_hash=generation_plan.spec_hash,
            profile_id=generation_plan.profile_id,
            profile_version=generation_plan.profile_version,
            privacy_policy_ref=generation_plan.privacy_policy_ref,
            effective_seed=effective_seed,
            destination_id="download",
            namespace="artifacts",
            write_policy=WritePolicy.CREATE,
            tables=table_plans,
        )

    def stage_batch(
        self,
        plan: OutputPlan,
        dataset_id: str,
        batch: pa.RecordBatch,
        *,
        batch_index: int,
        cancellation: CancellationSignal,
    ) -> None:
        del batch_index  # logical content, not scheduling order, owns output
        cancellation.checkpoint()
        published = self._existing_manifest(plan)
        if published is not None:
            self._verify_existing_manifest(published, plan)
            return
        try:
            runtime = self._prepare_runtime(plan)
        except OSError as exc:
            raise OutputAdapterError(
                "OUTPUT_STAGE_UNAVAILABLE",
                "Output staging storage is unavailable.",
            ) from exc
        if runtime.finalized:
            raise OutputAdapterError("OUTPUT_STAGE_FINALIZED", "Output stage is finalized.")
        table_plan = self._table_plan(plan, dataset_id)
        actual_names = tuple(batch.schema.names)
        expected_names = tuple(name for name, _ in table_plan.fields)
        if set(actual_names) != set(expected_names) or len(actual_names) != len(expected_names):
            raise OutputAdapterError(
                "OUTPUT_SCHEMA_MISMATCH",
                "Staged batch schema does not match the immutable output plan.",
            )
        if actual_names != expected_names:
            batch = batch.select(expected_names)
        for arrow_field, (_, declared_type) in zip(
            batch.schema,
            table_plan.fields,
            strict=True,
        ):
            if not _arrow_type_compatible(declared_type, arrow_field.type):
                raise OutputAdapterError(
                    "OUTPUT_SCHEMA_TYPE_MISMATCH",
                    "Staged batch type does not match the immutable output plan.",
                )
        table = runtime.tables.setdefault(dataset_id, _TableRuntime())
        if table.schema is not None and not table.schema.equals(batch.schema):
            raise OutputAdapterError(
                "OUTPUT_SCHEMA_CHANGED",
                "Staged table schema changed between batches.",
            )
        table.schema = batch.schema
        if (
            table.writer is not None
            and table.current_rows > 0
            and table.current_estimated_bytes + batch.nbytes > table_plan.target_part_bytes
        ):
            self._close_part(table)
        if table.writer is None:
            self._open_part(plan, table_plan, table)
        assert table.writer is not None
        try:
            table.writer.write_batch(batch)
        except OSError as exc:
            raise OutputAdapterError(
                "OUTPUT_STAGE_WRITE_FAILED",
                "Output batch could not be staged.",
            ) from exc
        table.current_rows += batch.num_rows
        table.current_estimated_bytes += batch.nbytes
        cancellation.checkpoint()

    def finalize_stage(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputStageSummary:
        cancellation.checkpoint()
        published = self._existing_manifest(plan)
        if published is not None:
            self._verify_existing_manifest(published, plan)
            return OutputStageSummary(
                stage_id=plan.stage_id,
                spec_hash=plan.spec_hash,
                tables=published.tables,
            )
        runtime = self._prepare_runtime(plan, allow_existing_finalized=True)
        existing = self._read_model(
            self._stage_dir(plan) / "stage-summary.json",
            OutputStageSummary,
        )
        if existing is not None:
            runtime.finalized = True
            return existing
        summaries: list[OutputTableSummary] = []
        for table_plan in plan.tables:
            table = runtime.tables.get(table_plan.dataset_id)
            if table is None or table.schema is None:
                raise OutputAdapterError(
                    "OUTPUT_TABLE_NOT_STAGED",
                    "Every output table must stage at least one batch.",
                )
            try:
                self._close_part(table)
                summaries.append(self._summarize_table(plan, table_plan, table))
            except OutputAdapterError:
                raise
            except (OSError, pa.ArrowException) as exc:
                raise OutputAdapterError(
                    "OUTPUT_STAGE_FINALIZE_FAILED",
                    "Output stage could not be finalized.",
                ) from exc
            cancellation.checkpoint()
        summary = OutputStageSummary(
            stage_id=plan.stage_id,
            spec_hash=plan.spec_hash,
            tables=tuple(summaries),
        )
        self._write_model(self._stage_dir(plan) / "stage-summary.json", summary)
        runtime.finalized = True
        return summary

    def validate(
        self,
        plan: OutputPlan,
        attestation: QualityAttestation,
        *,
        cancellation: CancellationSignal,
    ) -> OutputValidation:
        cancellation.checkpoint()
        if not self._signer.verify(attestation, execution_id=plan.execution_id):
            raise OutputAdapterError(
                "QUALITY_ATTESTATION_INVALID",
                "Quality acceptance was not issued for this execution.",
            )
        if attestation.report.spec_hash != plan.spec_hash:
            raise OutputAdapterError(
                "QUALITY_SPEC_MISMATCH",
                "Quality acceptance does not match the output plan.",
            )
        if not attestation.report.accepted:
            raise OutputAdapterError(
                "QUALITY_GATE_BLOCKED",
                "Blocking quality violations prevent output publication.",
            )
        published = self._existing_manifest(plan)
        if published is not None:
            self._verify_existing_manifest(published, plan)
            if published.quality != attestation:
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_COLLISION",
                    "Accepted output quality differs from the retry request.",
                )
            return OutputValidation(
                stage_id=plan.stage_id,
                execution_id=plan.execution_id,
                accepted=True,
                quality=published.quality,
                tables=published.tables,
            )
        summary = self.finalize_stage(plan, cancellation=cancellation)
        self._verify_summary_files(plan, summary.tables)
        plans = {item.dataset_id: item for item in plan.tables}
        for table in summary.tables:
            table_plan = plans[table.dataset_id]
            if table_plan.expected_rows is not None and table.rows != table_plan.expected_rows:
                raise OutputAdapterError(
                    "OUTPUT_ROW_COUNT_MISMATCH",
                    "Staged output row count does not match the immutable plan.",
                )
            if len(table.parts) > table_plan.maximum_parts:
                raise OutputAdapterError(
                    "OUTPUT_PART_LIMIT_EXCEEDED",
                    "Staged output exceeds the accepted part budget.",
                )
            if not set(table_plan.partition_columns) <= {name for name, _ in table.schema_fields}:
                raise OutputAdapterError(
                    "OUTPUT_PARTITION_SCHEMA_MISMATCH",
                    "Output partition columns are missing from the staged schema.",
                )
            cancellation.checkpoint()
        validation = OutputValidation(
            stage_id=plan.stage_id,
            execution_id=plan.execution_id,
            accepted=True,
            quality=attestation,
            tables=summary.tables,
        )
        self._write_model(self._stage_dir(plan) / "validation.json", validation)
        return validation

    def publish(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputManifest:
        cancellation.checkpoint()
        manifest_id = self._manifest_id(plan)
        accepted_dir = self._accepted_dir(manifest_id)
        existing = self._existing_manifest(plan)
        if existing is not None:
            self._verify_existing_manifest(existing, plan)
            return existing
        validation = self._read_model(
            self._stage_dir(plan) / "validation.json",
            OutputValidation,
        )
        if validation is None or not validation.accepted:
            raise OutputAdapterError(
                "OUTPUT_STAGE_NOT_VALIDATED",
                "Output must be finalized and accepted before publication.",
            )
        self._verify_summary_files(plan, validation.tables)
        manifest = OutputManifest(
            manifest_id=manifest_id,
            publication_state="accepted",
            adapter_type=self.adapter_type,
            output_id=plan.output_id,
            execution_id=plan.execution_id,
            spec_hash=plan.spec_hash,
            profile_id=plan.profile_id,
            profile_version=plan.profile_version,
            privacy_policy_ref=plan.privacy_policy_ref,
            engine_version=ENGINE_VERSION,
            effective_seed=plan.effective_seed,
            destination_id=plan.destination_id,
            namespace=plan.namespace,
            write_policy=plan.write_policy,
            published_at=self._clock(),
            tables=validation.tables,
            quality=validation.quality,
            warnings=tuple(
                result.safe_message
                for result in validation.quality.report.results
                if result.violation_count > 0
            ),
        )
        stage_dir = self._stage_dir(plan)
        self._write_model(stage_dir / "manifest.json", manifest)
        accepted_dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(stage_dir, accepted_dir)
        except OSError as exc:
            existing = self._read_model(accepted_dir / "manifest.json", OutputManifest)
            if existing is None:
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_FAILED",
                    "Output commit failed before visibility was confirmed.",
                ) from exc
            self._verify_existing_manifest(existing, plan)
            return existing
        cancellation.checkpoint()
        return manifest

    def abort(self, plan: OutputPlan) -> None:
        runtime = self._runtime.pop(plan.stage_id, None)
        if runtime is not None:
            for table in runtime.tables.values():
                if table.writer is not None:
                    with suppress(Exception):
                        table.writer.close()
                    table.writer = None
        if not self._accepted_dir(self._manifest_id(plan)).exists():
            shutil.rmtree(self._stage_dir(plan), ignore_errors=True)

    def artifact_dir(self, manifest: OutputManifest) -> Path:
        """Resolve a server-issued accepted manifest to its private bundle path."""

        path = self._accepted_dir(manifest.manifest_id)
        existing = self._read_model(path / "manifest.json", OutputManifest)
        if existing is None or existing != manifest:
            raise OutputAdapterError(
                "OUTPUT_MANIFEST_UNAVAILABLE",
                "Output manifest is unavailable.",
            )
        self._verify_table_files(path, existing.tables)
        return path

    def _prepare_runtime(
        self,
        plan: OutputPlan,
        *,
        allow_existing_finalized: bool = False,
    ) -> _Runtime:
        if plan.adapter_type != self.adapter_type:
            raise OutputAdapterError(
                "OUTPUT_ADAPTER_MISMATCH",
                "Output adapter does not match plan.",
            )
        runtime = self._runtime.setdefault(plan.stage_id, _Runtime())
        if runtime.initialized:
            return runtime
        stage_dir = self._stage_dir(plan)
        summary_exists = (stage_dir / "stage-summary.json").exists()
        if stage_dir.exists() and not (summary_exists and allow_existing_finalized):
            shutil.rmtree(stage_dir)
        stage_dir.mkdir(parents=True, exist_ok=True)
        runtime.initialized = True
        runtime.finalized = summary_exists
        return runtime

    def _open_part(
        self,
        plan: OutputPlan,
        table_plan: OutputTablePlan,
        table: _TableRuntime,
    ) -> None:
        if table.next_part >= table_plan.maximum_parts:
            raise OutputAdapterError(
                "OUTPUT_PART_LIMIT_EXCEEDED",
                "Output part budget was exhausted during staging.",
            )
        assert table.schema is not None
        opaque = hashlib.sha256(table_plan.dataset_id.encode()).hexdigest()[:16]
        path = self._stage_dir(plan) / f"d{opaque}.part-{table.next_part:05d}.parquet"
        try:
            table.writer = pq.ParquetWriter(path, table.schema)
        except OSError as exc:
            raise OutputAdapterError(
                "OUTPUT_STAGE_WRITE_FAILED",
                "Output part could not be opened for staging.",
            ) from exc
        table.writer_path = path
        table.current_estimated_bytes = 0
        table.current_rows = 0
        table.next_part += 1

    @staticmethod
    def _close_part(table: _TableRuntime) -> None:
        if table.writer is None or table.writer_path is None:
            return
        table.writer.close()
        table.parts.append((table.writer_path, table.current_rows))
        table.writer = None
        table.writer_path = None
        table.current_estimated_bytes = 0
        table.current_rows = 0

    def _summarize_table(
        self,
        plan: OutputPlan,
        table_plan: OutputTablePlan,
        table: _TableRuntime,
    ) -> OutputTableSummary:
        assert table.schema is not None
        part_summaries: list[OutputPartSummary] = []
        single = len(table.parts) == 1
        for index, (opaque_path, rows) in enumerate(table.parts):
            filename = (
                f"{table_plan.physical_table_name}.parquet"
                if single
                else f"{table_plan.physical_table_name}.part-{index:05d}.parquet"
            )
            final_path = self._stage_dir(plan) / filename
            opaque_path.rename(final_path)
            part_summaries.append(
                OutputPartSummary(
                    object_name=filename,
                    rows=rows,
                    bytes=final_path.stat().st_size,
                    sha256=_sha256_file(final_path),
                )
            )
        return OutputTableSummary(
            dataset_id=table_plan.dataset_id,
            logical_table_name=table_plan.logical_table_name,
            physical_table_name=table_plan.physical_table_name,
            schema_fields=tuple((field.name, str(field.type)) for field in table.schema),
            partition_columns=table_plan.partition_columns,
            rows=sum(item.rows for item in part_summaries),
            bytes=sum(item.bytes for item in part_summaries),
            parts=tuple(part_summaries),
        )

    @staticmethod
    def _table_plan(plan: OutputPlan, dataset_id: str) -> OutputTablePlan:
        table = next((item for item in plan.tables if item.dataset_id == dataset_id), None)
        if table is None:
            raise OutputAdapterError(
                "OUTPUT_DATASET_UNPLANNED",
                "Staged batch does not belong to the immutable output plan.",
            )
        return table

    def _stage_dir(self, plan: OutputPlan) -> Path:
        return self._root / ".staging" / plan.stage_id

    def _accepted_dir(self, manifest_id: str) -> Path:
        return self._root / "accepted" / manifest_id

    def _verify_summary_files(
        self,
        plan: OutputPlan,
        tables: tuple[OutputTableSummary, ...],
    ) -> None:
        self._verify_table_files(self._stage_dir(plan), tables)

    @staticmethod
    def _verify_table_files(
        base_dir: Path,
        tables: tuple[OutputTableSummary, ...],
    ) -> None:
        for table in tables:
            for part in table.parts:
                if Path(part.object_name).name != part.object_name:
                    raise OutputAdapterError(
                        "OUTPUT_PART_IDENTIFIER_INVALID",
                        "Staged output metadata contains an invalid object identifier.",
                    )
                path = base_dir / part.object_name
                try:
                    if path.stat().st_size != part.bytes or _sha256_file(path) != part.sha256:
                        raise OutputAdapterError(
                            "OUTPUT_PART_CHECKSUM_MISMATCH",
                            "Staged output checksum validation failed.",
                        )
                    if pq.ParquetFile(path).metadata.num_rows != part.rows:
                        raise OutputAdapterError(
                            "OUTPUT_PART_ROW_COUNT_MISMATCH",
                            "Staged output row-count validation failed.",
                        )
                except OutputAdapterError:
                    raise
                except (OSError, pa.ArrowException) as exc:
                    raise OutputAdapterError(
                        "OUTPUT_PART_UNREADABLE",
                        "Staged output part is unavailable or unreadable.",
                    ) from exc

    def _existing_manifest(self, plan: OutputPlan) -> OutputManifest | None:
        accepted_dir = self._accepted_dir(self._manifest_id(plan))
        manifest = self._read_model(
            accepted_dir / "manifest.json",
            OutputManifest,
        )
        if manifest is not None:
            self._verify_table_files(accepted_dir, manifest.tables)
        return manifest

    @staticmethod
    def _manifest_id(plan: OutputPlan) -> str:
        return hashlib.sha256(
            f"manifest|{plan.execution_id}|{plan.output_id}|{plan.spec_hash}".encode()
        ).hexdigest()

    @staticmethod
    def _verify_existing_manifest(manifest: OutputManifest, plan: OutputPlan) -> None:
        if (
            manifest.execution_id != plan.execution_id
            or manifest.output_id != plan.output_id
            or manifest.spec_hash != plan.spec_hash
            or manifest.profile_id != plan.profile_id
            or manifest.profile_version != plan.profile_version
            or manifest.privacy_policy_ref != plan.privacy_policy_ref
            or manifest.effective_seed != plan.effective_seed
            or manifest.destination_id != plan.destination_id
            or manifest.namespace != plan.namespace
            or manifest.write_policy is not plan.write_policy
        ):
            raise OutputAdapterError(
                "OUTPUT_COMMIT_COLLISION",
                "Accepted output identity collides with a different plan.",
            )

    @staticmethod
    def _write_model(
        path: Path,
        model: OutputStageSummary | OutputValidation | OutputManifest,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f"{path.suffix}.tmp")
        temporary.write_text(
            json.dumps(model.model_dump(mode="json"), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temporary, path)

    @staticmethod
    def _read_model(path: Path, model_type: type[_ModelT]) -> _ModelT | None:
        if not path.exists():
            return None
        try:
            return model_type.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OutputAdapterError(
                "OUTPUT_METADATA_CORRUPT",
                "Output metadata is unavailable or corrupt.",
            ) from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _arrow_type_compatible(declared_type: str, actual_type: pa.DataType) -> bool:
    if is_boolean(declared_type):
        return bool(pa.types.is_boolean(actual_type))
    if is_numerical(declared_type):
        return bool(
            pa.types.is_integer(actual_type)
            or pa.types.is_floating(actual_type)
            or pa.types.is_decimal(actual_type)
        )
    if is_datetime(declared_type):
        return bool(
            pa.types.is_date(actual_type)
            or pa.types.is_timestamp(actual_type)
            or pa.types.is_string(actual_type)
            or pa.types.is_large_string(actual_type)
        )
    if is_json(declared_type):
        return bool(pa.types.is_string(actual_type) or pa.types.is_large_string(actual_type))
    return bool(
        pa.types.is_string(actual_type)
        or pa.types.is_large_string(actual_type)
        or pa.types.is_binary(actual_type)
        or pa.types.is_large_binary(actual_type)
    )
