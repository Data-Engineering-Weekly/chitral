"""Reusable output-contract tests for the downloadable Parquet adapter."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.core.artifacts import build_download_zip
from app.generation.output.parquet import ParquetOutputAdapter
from app.generation.output.publisher import OutputBatch, OutputPublisher
from app.generation.output.registry import OutputAdapterRegistry
from app.generation.output.types import OutputAdapterError
from app.generation.quality_gates import (
    QualityGateResult,
    QualityReport,
    QualitySeverity,
    QualitySigner,
)
from app.generation.specs.compiler import compile_spec
from app.generation.specs.domain import GenerationSpec
from tests.generation.journey.test_journey_engine import (
    _campaign_payload,
    _compile,
    _context,
)

_SIGNING_KEY = "phase-6-reference-adapter-signing-key"
_PUBLISHED_AT = datetime(2026, 8, 11, 12, 0, tzinfo=UTC)


class _NeverCancelled:
    deadline = None

    def checkpoint(self) -> None:
        return


class _CancelAt:
    deadline = None

    def __init__(self, checkpoint: int) -> None:
        self._checkpoint = checkpoint
        self._seen = 0

    def checkpoint(self) -> None:
        self._seen += 1
        if self._seen >= self._checkpoint:
            raise RuntimeError("injected cancellation")


def _fixture(rows: int = 10):
    payload = _campaign_payload(discriminator=True, rows=rows)
    plan = _compile(payload, discriminator=True)
    assert len(plan.outputs) == 1
    return plan, plan.outputs[0]


def _adapter(root: Path, **kwargs) -> ParquetOutputAdapter:
    return ParquetOutputAdapter(
        root,
        signer=QualitySigner(_SIGNING_KEY),
        clock=lambda: _PUBLISHED_AT,
        **kwargs,
    )


def _accepted(plan, execution_id: str):
    report = QualityReport(
        spec_hash=plan.spec_hash,
        execution_id=execution_id,
        accepted=True,
        results=(),
    )
    return QualitySigner(_SIGNING_KEY).issue(report)


def _blocked(plan, execution_id: str):
    report = QualityReport(
        spec_hash=plan.spec_hash,
        execution_id=execution_id,
        accepted=False,
        results=(
            QualityGateResult(
                code="SCHEMA_CONTRACT_VIOLATION",
                severity=QualitySeverity.BLOCKING,
                subject="all_tables",
                evaluated_count=1,
                violation_count=1,
                metric=1,
                threshold=0,
                safe_message="Generated schema is invalid.",
            ),
        ),
    )
    return QualitySigner(_SIGNING_KEY).issue(report)


def _batch(table, start: int, rows: int) -> pa.RecordBatch:
    arrays: list[pa.Array] = []
    names: list[str] = []
    for name, data_type in table.fields:
        normalized = data_type.upper()
        names.append(name)
        if "INT" in normalized or "NUMBER" in normalized:
            arrays.append(pa.array(range(start + 1, start + rows + 1), type=pa.int64()))
        elif "DATE" in normalized or "TIME" in normalized:
            arrays.append(
                pa.array(
                    [
                        datetime(2026, 1, 1, 0, index, tzinfo=UTC)
                        for index in range(start, start + rows)
                    ],
                    type=pa.timestamp("ms", tz="UTC"),
                )
            )
        else:
            arrays.append(pa.array([f"syn_{name}_{index}" for index in range(start, start + rows)]))
    return pa.RecordBatch.from_arrays(arrays, names=names)


def _stage_all(adapter, output_plan, *, split: bool = False) -> None:
    signal = _NeverCancelled()
    for table in output_plan.tables:
        rows = table.expected_rows or 1
        if split and rows > 1:
            first = rows // 2
            adapter.stage_batch(
                output_plan,
                table.dataset_id,
                _batch(table, 0, first),
                batch_index=0,
                cancellation=signal,
            )
            adapter.stage_batch(
                output_plan,
                table.dataset_id,
                _batch(table, first, rows - first),
                batch_index=1,
                cancellation=signal,
            )
        else:
            adapter.stage_batch(
                output_plan,
                table.dataset_id,
                _batch(table, 0, rows),
                batch_index=0,
                cancellation=signal,
            )


def _output_batches(output_plan) -> tuple[OutputBatch, ...]:
    return tuple(
        OutputBatch(
            dataset_id=table.dataset_id,
            batch_index=0,
            record_batch=_batch(table, 0, table.expected_rows or 1),
        )
        for table in output_plan.tables
    )


def test_plan_is_pure_complete_and_uses_registered_destination(tmp_path: Path) -> None:
    generation_plan, output = _fixture()
    root = tmp_path / "output"
    adapter = _adapter(root)

    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-1",
        effective_seed=42,
    )

    assert not root.exists()
    assert plan.destination_id == "download"
    assert plan.profile_id == generation_plan.profile_id
    assert plan.profile_version == generation_plan.profile_version
    assert plan.privacy_policy_ref == generation_plan.privacy_policy_ref
    assert {item.dataset_id for item in plan.tables} == {
        item.dataset_id for item in generation_plan.datasets
    }
    customers = next(item for item in plan.tables if item.dataset_id == "customers")
    assert customers.schema_action == "create"
    assert customers.collision_policy == "fail_if_exists"
    assert customers.estimated_bytes == 80
    assert customers.estimated_parts == 1
    assert (
        plan.stage_id
        == hashlib.sha256(
            f"stage|execution-1|download|{generation_plan.spec_hash}".encode()
        ).hexdigest()
    )


def test_compiler_freezes_output_policy_and_rejects_incomplete_mapping() -> None:
    payload = _campaign_payload(discriminator=True, rows=10)
    payload["outputs"] = [
        {
            "output_type": "lakehouse",
            "id": "warehouse",
            "destination_id": "example-catalog",
            "namespace": "synthetic_test",
            "write_policy": "append",
        }
    ]
    result = compile_spec(
        GenerationSpec.model_validate(payload),
        _context(discriminator=True),
    )
    assert result.valid and result.plan is not None
    compiled = result.plan.outputs[0]
    assert compiled.output_type == "lakehouse"
    assert compiled.destination_id == "example-catalog"
    assert compiled.namespace == "synthetic_test"
    assert compiled.write_policy.value == "append"
    assert {item.dataset_id for item in compiled.tables} == {"customers", "events"}

    payload["outputs"] = [
        {
            "output_type": "parquet",
            "id": "download",
            "tables": [{"dataset_id": "customers", "table_name": "customers"}],
        }
    ]
    rejected = compile_spec(
        GenerationSpec.model_validate(payload),
        _context(discriminator=True),
    )
    assert rejected.valid is False
    assert "OUTPUT_TABLE_SET_INCOMPLETE" in {item.code for item in rejected.diagnostics}


def test_registry_resolves_only_server_registered_destination_ids(tmp_path: Path) -> None:
    generation_plan, _output = _fixture()
    adapter = _adapter(tmp_path)
    registry = OutputAdapterRegistry()
    registry.register("download", adapter)
    resolved, plan = registry.plan(
        generation_plan,
        "download",
        execution_id="execution-registry",
        effective_seed=5,
    )
    assert resolved is adapter
    assert plan.destination_id == "download"
    with pytest.raises(ValueError, match="already registered"):
        registry.register("download", adapter)

    payload = _campaign_payload(discriminator=True, rows=10)
    payload["outputs"] = [
        {
            "output_type": "lakehouse",
            "id": "warehouse",
            "destination_id": "example-catalog",
            "namespace": "synthetic_test",
            "write_policy": "create",
        }
    ]
    result = compile_spec(
        GenerationSpec.model_validate(payload),
        _context(discriminator=True),
    )
    assert result.valid and result.plan is not None
    with pytest.raises(OutputAdapterError) as error:
        registry.plan(
            result.plan,
            "warehouse",
            execution_id="execution-registry-lakehouse",
            effective_seed=5,
        )
    assert error.value.code == "OUTPUT_DESTINATION_UNREGISTERED"


def test_atomic_publish_manifest_checksums_retry_and_download_compatibility(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture(rows=10)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-accepted",
        effective_seed=7,
    )
    _stage_all(adapter, plan)
    summary = adapter.finalize_stage(plan, cancellation=_NeverCancelled())

    assert len(summary.tables) == 2
    assert not (tmp_path / "accepted").exists()
    validation = adapter.validate(
        plan,
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    assert validation.accepted is True
    assert not (tmp_path / "accepted").exists()

    manifest = adapter.publish(plan, cancellation=_NeverCancelled())
    artifact_dir = adapter.artifact_dir(manifest)
    assert manifest.publication_state == "accepted"
    assert manifest.profile_id == generation_plan.profile_id
    assert manifest.profile_version == generation_plan.profile_version
    assert manifest.privacy_policy_ref == generation_plan.privacy_policy_ref
    assert manifest.published_at == _PUBLISHED_AT
    assert all(len(table.parts) == 1 for table in manifest.tables)
    for table in manifest.tables:
        part = table.parts[0]
        path = artifact_dir / part.object_name
        assert path.exists()
        assert pq.ParquetFile(path).metadata.num_rows == table.rows
        assert hashlib.sha256(path.read_bytes()).hexdigest() == part.sha256

    parquet_zip = build_download_zip(str(artifact_dir), fmt="parquet")
    with zipfile.ZipFile(parquet_zip) as archive:
        assert sorted(archive.namelist()) == ["customers.parquet", "events.parquet"]

    retried = _adapter(tmp_path).publish(plan, cancellation=_NeverCancelled())
    assert retried == manifest
    assert len(list((tmp_path / "accepted").iterdir())) == 1

    full_retry = _adapter(tmp_path)
    _stage_all(full_retry, plan)
    assert full_retry.finalize_stage(plan, cancellation=_NeverCancelled()).tables == manifest.tables
    assert (
        full_retry.validate(
            plan,
            _accepted(generation_plan, plan.execution_id),
            cancellation=_NeverCancelled(),
        ).tables
        == manifest.tables
    )
    assert full_retry.publish(plan, cancellation=_NeverCancelled()) == manifest
    assert not (tmp_path / ".staging" / plan.stage_id).exists()


def test_streaming_publisher_commits_success_and_aborts_any_failed_boundary(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture(rows=3)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-coordinator",
        effective_seed=7,
    )
    manifest = OutputPublisher().publish(
        adapter,
        plan,
        _output_batches(plan),
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    assert manifest.publication_state == "accepted"

    failed_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-coordinator-failure",
        effective_seed=7,
    )
    good = _output_batches(failed_plan)[0]
    bad = OutputBatch(
        dataset_id="unplanned",
        batch_index=1,
        record_batch=good.record_batch,
    )
    with pytest.raises(OutputAdapterError) as error:
        OutputPublisher().publish(
            adapter,
            failed_plan,
            (good, bad),
            _accepted(generation_plan, failed_plan.execution_id),
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == "OUTPUT_DATASET_UNPLANNED"
    assert not (tmp_path / ".staging" / failed_plan.stage_id).exists()
    assert len(list((tmp_path / "accepted").iterdir())) == 1


def test_manifest_is_deterministic_and_contains_no_private_root(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=4)
    adapter = _adapter(tmp_path / "canary-secret-root")
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-golden",
        effective_seed=11,
    )
    _stage_all(adapter, plan)
    adapter.validate(
        plan,
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    manifest = adapter.publish(plan, cancellation=_NeverCancelled())
    serialized = json.dumps(manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    assert "canary-secret-root" not in serialized
    assert str(tmp_path) not in serialized
    assert hashlib.sha256(serialized.encode()).hexdigest() == (
        "2efbce44f055cba03c6b59df0187f17ea10d6df54c260b19c9b4403a86945224"
    )


def test_part_rotation_and_budget_prevent_small_file_explosion(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=10)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-parts",
        effective_seed=1,
    )
    table = plan.tables[0]
    constrained = table.model_copy(update={"target_part_bytes": 1, "maximum_parts": 1})
    plan = plan.model_copy(
        update={
            "tables": tuple(
                constrained if item.dataset_id == table.dataset_id else item for item in plan.tables
            )
        }
    )
    table = constrained
    adapter.stage_batch(
        plan,
        table.dataset_id,
        _batch(table, 0, 5),
        batch_index=0,
        cancellation=_NeverCancelled(),
    )
    with pytest.raises(OutputAdapterError) as error:
        adapter.stage_batch(
            plan,
            table.dataset_id,
            _batch(table, 5, 5),
            batch_index=1,
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == "OUTPUT_PART_LIMIT_EXCEEDED"
    adapter.abort(plan)
    adapter.abort(plan)
    assert not (tmp_path / ".staging" / plan.stage_id).exists()


def test_plan_rejects_estimated_part_budget_before_creating_storage(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=10)
    root = tmp_path / "output"
    with pytest.raises(OutputAdapterError) as error:
        _adapter(root, target_part_bytes=1, maximum_parts_per_table=1).plan(
            generation_plan,
            output,
            execution_id="execution-estimated-parts",
            effective_seed=1,
        )
    assert error.value.code == "OUTPUT_ESTIMATED_PART_LIMIT_EXCEEDED"
    assert not root.exists()


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        ("unsafe_name", "OUTPUT_TABLE_IDENTIFIER_INVALID"),
        ("duplicate_name", "OUTPUT_MAPPING_COLLISION"),
        ("unknown_dataset", "OUTPUT_DATASET_UNAVAILABLE"),
        ("high_cardinality_partition", "OUTPUT_PARTITION_HIGH_CARDINALITY"),
        ("reference_partition", "OUTPUT_PARTITION_UNSUPPORTED_REFERENCE"),
        ("unsupported_adapter", "OUTPUT_ADAPTER_UNAVAILABLE"),
        ("unsupported_write_policy", "OUTPUT_WRITE_POLICY_UNSUPPORTED"),
    ],
)
def test_output_mapping_policy_rejects_unsafe_plans(
    tmp_path: Path,
    mutation: str,
    code: str,
) -> None:
    generation_plan, output = _fixture()
    root = tmp_path / "output"
    tables = list(output.tables)
    if mutation == "unsafe_name":
        tables[0] = tables[0].model_copy(update={"table_name": "../../escape"})
    elif mutation == "duplicate_name":
        tables[1] = tables[1].model_copy(update={"table_name": tables[0].table_name})
    elif mutation == "unknown_dataset":
        tables[0] = tables[0].model_copy(update={"dataset_id": "missing"})
    elif mutation == "high_cardinality_partition":
        tables[0] = tables[0].model_copy(update={"partition_columns": ("customer_id",)})
    elif mutation == "reference_partition":
        tables[1] = tables[1].model_copy(update={"partition_columns": ("event_type",)})
    elif mutation == "unsupported_adapter":
        output = output.model_copy(update={"output_type": "lakehouse"})
    elif mutation == "unsupported_write_policy":
        output = output.model_copy(update={"write_policy": "append"})
    output = output.model_copy(update={"tables": tuple(tables)})

    with pytest.raises(OutputAdapterError) as error:
        _adapter(root).plan(
            generation_plan,
            output,
            execution_id="execution-invalid",
            effective_seed=1,
        )
    assert error.value.code == code
    assert not root.exists()


def test_failure_and_cancellation_boundaries_never_expose_partial_bundle(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=6)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-failure",
        effective_seed=1,
    )
    table = plan.tables[0]
    bad_batch = pa.RecordBatch.from_arrays([pa.array([1])], names=["wrong"])
    with pytest.raises(OutputAdapterError) as schema_error:
        adapter.stage_batch(
            plan,
            table.dataset_id,
            bad_batch,
            batch_index=0,
            cancellation=_NeverCancelled(),
        )
    assert schema_error.value.code == "OUTPUT_SCHEMA_MISMATCH"
    assert not (tmp_path / "accepted").exists()
    adapter.abort(plan)

    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-blocked",
        effective_seed=1,
    )
    _stage_all(adapter, plan)
    with pytest.raises(OutputAdapterError) as quality_error:
        adapter.validate(
            plan,
            _blocked(generation_plan, plan.execution_id),
            cancellation=_NeverCancelled(),
        )
    assert quality_error.value.code == "QUALITY_GATE_BLOCKED"
    with pytest.raises(OutputAdapterError) as publish_error:
        adapter.publish(plan, cancellation=_NeverCancelled())
    assert publish_error.value.code == "OUTPUT_STAGE_NOT_VALIDATED"
    assert not (tmp_path / "accepted").exists()
    adapter.abort(plan)

    cancelled_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-cancelled",
        effective_seed=1,
    )
    with pytest.raises(RuntimeError, match="injected cancellation"):
        adapter.stage_batch(
            cancelled_plan,
            cancelled_plan.tables[0].dataset_id,
            _batch(cancelled_plan.tables[0], 0, 1),
            batch_index=0,
            cancellation=_CancelAt(1),
        )
    assert not (tmp_path / "accepted").exists()
    adapter.abort(cancelled_plan)


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        ("add", "OUTPUT_SCHEMA_MISMATCH"),
        ("drop", "OUTPUT_SCHEMA_MISMATCH"),
        ("type", "OUTPUT_SCHEMA_TYPE_MISMATCH"),
    ],
)
def test_schema_add_drop_and_type_change_are_rejected_before_finalize(
    tmp_path: Path,
    mutation: str,
    code: str,
) -> None:
    generation_plan, output = _fixture(rows=2)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id=f"execution-schema-{mutation}",
        effective_seed=1,
    )
    table = plan.tables[0]
    batch = _batch(table, 0, 2)
    if mutation == "add":
        batch = pa.RecordBatch.from_arrays(
            [*batch.columns, pa.array([1, 2])],
            names=[*batch.schema.names, "added"],
        )
    elif mutation == "drop":
        batch = batch.select(batch.schema.names[:-1])
    else:
        first_name = batch.schema.names[0]
        batch = pa.RecordBatch.from_arrays(
            [pa.array(["wrong", "type"]), *batch.columns[1:]],
            names=[first_name, *batch.schema.names[1:]],
        )
    with pytest.raises(OutputAdapterError) as error:
        adapter.stage_batch(
            plan,
            table.dataset_id,
            batch,
            batch_index=0,
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == code
    assert not (tmp_path / "accepted").exists()
    adapter.abort(plan)


def test_cancellation_after_atomic_commit_is_recoverable_by_idempotent_retry(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture(rows=3)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-commit-cancel",
        effective_seed=4,
    )
    _stage_all(adapter, plan)
    adapter.validate(
        plan,
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )

    with pytest.raises(RuntimeError, match="injected cancellation"):
        adapter.publish(plan, cancellation=_CancelAt(2))
    recovered = _adapter(tmp_path).publish(plan, cancellation=_NeverCancelled())
    assert recovered.publication_state == "accepted"
    assert len(list((tmp_path / "accepted").iterdir())) == 1


@pytest.mark.parametrize("corrupt_after_validation", [False, True])
def test_checksum_corruption_before_commit_never_becomes_visible(
    tmp_path: Path,
    corrupt_after_validation: bool,
) -> None:
    generation_plan, output = _fixture(rows=3)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id=f"execution-corrupt-{corrupt_after_validation}",
        effective_seed=4,
    )
    _stage_all(adapter, plan)
    summary = adapter.finalize_stage(plan, cancellation=_NeverCancelled())
    part = summary.tables[0].parts[0]
    part_path = tmp_path / ".staging" / plan.stage_id / part.object_name
    if corrupt_after_validation:
        adapter.validate(
            plan,
            _accepted(generation_plan, plan.execution_id),
            cancellation=_NeverCancelled(),
        )
        part_path.write_bytes(b"corrupt-after-validation")
        with pytest.raises(OutputAdapterError) as error:
            adapter.publish(plan, cancellation=_NeverCancelled())
    else:
        part_path.write_bytes(b"corrupt-before-validation")
        with pytest.raises(OutputAdapterError) as error:
            adapter.validate(
                plan,
                _accepted(generation_plan, plan.execution_id),
                cancellation=_NeverCancelled(),
            )
    assert error.value.code == "OUTPUT_PART_CHECKSUM_MISMATCH"
    assert not (tmp_path / "accepted").exists()
    adapter.abort(plan)


def test_unavailable_registered_storage_returns_safe_error_without_path(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=1)
    unavailable = tmp_path / "not-a-directory"
    unavailable.write_text("occupied", encoding="utf-8")
    adapter = _adapter(unavailable)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-permission",
        effective_seed=1,
    )
    with pytest.raises(OutputAdapterError) as error:
        adapter.stage_batch(
            plan,
            plan.tables[0].dataset_id,
            _batch(plan.tables[0], 0, 1),
            batch_index=0,
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == "OUTPUT_STAGE_UNAVAILABLE"
    assert str(tmp_path) not in str(error.value)


def test_orphan_stage_is_reconciled_before_retry(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=2)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-orphan",
        effective_seed=1,
    )
    orphan = tmp_path / ".staging" / plan.stage_id
    orphan.mkdir(parents=True)
    (orphan / "canary-orphan").write_text("partial", encoding="utf-8")

    _stage_all(adapter, plan)
    assert not (orphan / "canary-orphan").exists()
    adapter.validate(
        plan,
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    manifest = adapter.publish(plan, cancellation=_NeverCancelled())
    assert manifest.publication_state == "accepted"


def test_finalize_storage_failure_is_safe_and_non_visible(tmp_path: Path, monkeypatch) -> None:
    generation_plan, output = _fixture(rows=2)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-finalize-failure",
        effective_seed=1,
    )
    _stage_all(adapter, plan)

    def fail_finalize(*_args, **_kwargs):
        raise PermissionError("canary-private-path")

    monkeypatch.setattr(adapter, "_summarize_table", fail_finalize)
    with pytest.raises(OutputAdapterError) as error:
        adapter.finalize_stage(plan, cancellation=_NeverCancelled())
    assert error.value.code == "OUTPUT_STAGE_FINALIZE_FAILED"
    assert "canary-private-path" not in str(error.value)
    assert not (tmp_path / "accepted").exists()
    adapter.abort(plan)


def test_accepted_bundle_corruption_is_detected_on_retry_and_resolution(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=2)
    adapter = _adapter(tmp_path)
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="execution-accepted-corruption",
        effective_seed=1,
    )
    _stage_all(adapter, plan)
    adapter.validate(
        plan,
        _accepted(generation_plan, plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    manifest = adapter.publish(plan, cancellation=_NeverCancelled())
    part = manifest.tables[0].parts[0]
    (adapter.artifact_dir(manifest) / part.object_name).write_bytes(b"corrupt-accepted")

    with pytest.raises(OutputAdapterError) as retry_error:
        _adapter(tmp_path).publish(plan, cancellation=_NeverCancelled())
    assert retry_error.value.code == "OUTPUT_PART_CHECKSUM_MISMATCH"
    with pytest.raises(OutputAdapterError) as resolve_error:
        adapter.artifact_dir(manifest)
    assert resolve_error.value.code == "OUTPUT_PART_CHECKSUM_MISMATCH"
