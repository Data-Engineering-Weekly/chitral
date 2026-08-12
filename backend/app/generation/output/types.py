"""Versioned, destination-neutral output planning and publication records."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

import pyarrow as pa
from pydantic import BaseModel, ConfigDict

from app.generation.contracts import CancellationSignal
from app.generation.quality_gates import QualityAttestation
from app.generation.specs.compiler import CompiledOutput, GenerationPlan
from app.generation.specs.domain import WritePolicy

OUTPUT_PLAN_SCHEMA_VERSION = 1
OUTPUT_MANIFEST_SCHEMA_VERSION = 2


class OutputAdapterError(RuntimeError):
    """Safe output failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class OutputTablePlan(BaseModel):
    dataset_id: str
    logical_table_name: str
    physical_table_name: str
    fields: tuple[tuple[str, str], ...]
    expected_rows: int | None
    estimated_bytes: int | None
    estimated_parts: int | None
    partition_columns: tuple[str, ...] = ()
    schema_action: Literal["create", "require_compatible"] = "create"
    collision_policy: Literal["fail_if_exists", "require_exists"] = "fail_if_exists"
    target_part_bytes: int
    maximum_parts: int

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputPlan(BaseModel):
    schema_version: int = OUTPUT_PLAN_SCHEMA_VERSION
    adapter_type: str
    output_id: str
    execution_id: str
    stage_id: str
    spec_hash: str
    profile_id: str
    profile_version: str
    privacy_policy_ref: str
    effective_seed: int
    destination_id: str
    namespace: str
    write_policy: WritePolicy
    tables: tuple[OutputTablePlan, ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputPartSummary(BaseModel):
    object_name: str
    rows: int
    bytes: int
    sha256: str

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputTableSummary(BaseModel):
    dataset_id: str
    logical_table_name: str
    physical_table_name: str
    schema_fields: tuple[tuple[str, str], ...]
    partition_columns: tuple[str, ...]
    rows: int
    bytes: int
    parts: tuple[OutputPartSummary, ...]
    snapshot_id: int | None = None
    destination_parts: int | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputStageSummary(BaseModel):
    schema_version: int = 1
    stage_id: str
    spec_hash: str
    tables: tuple[OutputTableSummary, ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputValidation(BaseModel):
    schema_version: int = 1
    stage_id: str
    execution_id: str
    accepted: bool
    quality: QualityAttestation
    tables: tuple[OutputTableSummary, ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputManifest(BaseModel):
    schema_version: int = OUTPUT_MANIFEST_SCHEMA_VERSION
    manifest_id: str
    publication_state: str
    adapter_type: str
    output_id: str
    execution_id: str
    spec_hash: str
    profile_id: str
    profile_version: str
    privacy_policy_ref: str
    engine_version: str
    effective_seed: int
    destination_id: str
    namespace: str
    write_policy: WritePolicy
    published_at: datetime
    tables: tuple[OutputTableSummary, ...]
    quality: QualityAttestation
    warnings: tuple[str, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputAdapter(Protocol):
    """Transactional publication protocol implemented by every destination."""

    def plan(
        self,
        generation_plan: GenerationPlan,
        output: CompiledOutput,
        *,
        execution_id: str,
        effective_seed: int,
    ) -> OutputPlan: ...

    def stage_batch(
        self,
        plan: OutputPlan,
        dataset_id: str,
        batch: pa.RecordBatch,
        *,
        batch_index: int,
        cancellation: CancellationSignal,
    ) -> None: ...

    def finalize_stage(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputStageSummary: ...

    def validate(
        self,
        plan: OutputPlan,
        attestation: QualityAttestation,
        *,
        cancellation: CancellationSignal,
    ) -> OutputValidation: ...

    def publish(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputManifest: ...

    def abort(self, plan: OutputPlan) -> None: ...
