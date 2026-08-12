"""Reusable output-contract tests for the Iceberg REST/S3 adapter."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pytest
from pyiceberg.catalog.memory import InMemoryCatalog
from pyiceberg.catalog.rest import CommitTableRequest
from pyiceberg.io import FileIO
from pyiceberg.partitioning import PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import CreateTableTransaction, Table, Transaction
from pyiceberg.types import StringType

from app.generation.output.iceberg import IcebergOutputAdapter
from app.generation.output.iceberg_rest import (
    IcebergCatalogCommitError,
    IcebergRestDestination,
)
from app.generation.output.publisher import OutputBatch, OutputPublisher
from app.generation.output.types import OutputAdapterError
from app.generation.quality_gates import QualityReport, QualitySigner
from app.generation.specs.compiler import CompiledOutput, GenerationPlan
from app.generation.specs.domain import WritePolicy
from tests.generation.journey.test_journey_engine import _campaign_payload, _compile

_SIGNING_KEY = "phase-6-iceberg-adapter-signing-key"
_PUBLISHED_AT = datetime(2026, 8, 11, 14, 0, tzinfo=UTC)


class _NeverCancelled:
    deadline = None

    def checkpoint(self) -> None:
        return


class _MemoryAtomicCatalog:
    """Test catalog that applies only after the injected atomic boundary."""

    def __init__(self, warehouse: Path) -> None:
        self.catalog = InMemoryCatalog("test", warehouse=str(warehouse))
        self.catalog.create_namespace(("synthetic_test",))
        self.staged: dict[tuple[str, ...], Table] = {}
        self.next_failure: str | None = None
        self.commit_calls = 0

    def namespace_exists(self, namespace: tuple[str, ...]) -> bool:
        return self.catalog.namespace_exists(namespace)

    def table_exists(self, identifier: tuple[str, ...]) -> bool:
        return self.catalog.table_exists(identifier)

    def create_table_transaction(
        self,
        identifier: tuple[str, ...],
        schema: pa.Schema | Schema,
        partition_spec: PartitionSpec,
        properties: dict[str, str],
    ) -> CreateTableTransaction:
        transaction = self.catalog.create_table_transaction(
            identifier,
            schema,
            partition_spec=partition_spec,
            properties=properties,
        )
        self.staged[identifier] = transaction._table
        return transaction

    def load_table(self, identifier: tuple[str, ...]) -> Table:
        return self.catalog.load_table(identifier)

    def commit_bundle(
        self,
        requests_: tuple[CommitTableRequest, ...],
        *,
        idempotency_key: str,
    ) -> None:
        del idempotency_key
        self.commit_calls += 1
        failure = self.next_failure
        self.next_failure = None
        if failure is not None and failure != "unknown_after_commit":
            raise IcebergCatalogCommitError(failure)  # type: ignore[arg-type]
        targets: list[tuple[Table, CommitTableRequest, tuple[str, ...]]] = []
        for request in requests_:
            identifier = (*request.identifier.namespace.root, request.identifier.name)
            table = self.staged.get(identifier)
            if table is None:
                table = self.catalog.load_table(identifier)
            targets.append((table, request, identifier))
        for table, request, identifier in targets:
            self.catalog.commit_table(table, request.requirements, request.updates)
            self.staged.pop(identifier, None)
        if failure == "unknown_after_commit":
            raise IcebergCatalogCommitError("unknown")


def _destination() -> IcebergRestDestination:
    return IcebergRestDestination(
        destination_id="test_iceberg",
        catalog_name="test_rest",
        catalog_uri="https://catalog.example.test/iceberg",
        warehouse="s3://synthetic-test/warehouse",
        allowed_namespaces=("synthetic_test",),
        aws_region="us-east-1",
        atomic_create_enabled=True,
        atomic_create_capability_ref="test-memory-catalog/atomic-create-v1",
    )


def _fixture(rows: int = 8) -> tuple[GenerationPlan, CompiledOutput]:
    payload = _campaign_payload(discriminator=True, rows=rows)
    payload["outputs"] = [
        {
            "output_type": "lakehouse",
            "id": "warehouse",
            "destination_id": "test_iceberg",
            "namespace": "synthetic_test",
            "write_policy": "create",
        }
    ]
    plan = _compile(payload, discriminator=True)
    return plan, plan.outputs[0]


def _adapter(
    root: Path,
    catalog: _MemoryAtomicCatalog,
    **kwargs: object,
) -> IcebergOutputAdapter:
    return IcebergOutputAdapter(
        root,
        destination=_destination(),
        catalog=catalog,
        signer=QualitySigner(_SIGNING_KEY),
        clock=lambda: _PUBLISHED_AT,
        **kwargs,
    )


def _accepted(plan: GenerationPlan, execution_id: str):
    return QualitySigner(_SIGNING_KEY).issue(
        QualityReport(
            spec_hash=plan.spec_hash,
            execution_id=execution_id,
            accepted=True,
            results=(),
        )
    )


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


def _batches(output_plan) -> tuple[OutputBatch, ...]:
    return tuple(
        OutputBatch(
            dataset_id=table.dataset_id,
            batch_index=0,
            record_batch=_batch(table, 0, table.expected_rows or 1),
        )
        for table in output_plan.tables
    )


def _publish(
    adapter: IcebergOutputAdapter,
    generation_plan: GenerationPlan,
    output: CompiledOutput,
    *,
    execution_id: str,
):
    output_plan = adapter.plan(
        generation_plan,
        output,
        execution_id=execution_id,
        effective_seed=19,
    )
    manifest = OutputPublisher().publish(
        adapter,
        output_plan,
        _batches(output_plan),
        _accepted(generation_plan, execution_id),
        cancellation=_NeverCancelled(),
    )
    return output_plan, manifest


def test_create_is_invisible_until_one_bundle_commit_and_receipt_is_recoverable(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture()
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog)
    output_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="iceberg-create",
        effective_seed=19,
    )
    for batch in _batches(output_plan):
        adapter.stage_batch(
            output_plan,
            batch.dataset_id,
            batch.record_batch,
            batch_index=batch.batch_index,
            cancellation=_NeverCancelled(),
        )
    adapter.finalize_stage(output_plan, cancellation=_NeverCancelled())
    adapter.validate(
        output_plan,
        _accepted(generation_plan, output_plan.execution_id),
        cancellation=_NeverCancelled(),
    )
    assert catalog.catalog.list_tables(("synthetic_test",)) == []

    manifest = adapter.publish(output_plan, cancellation=_NeverCancelled())

    assert catalog.commit_calls == 1
    assert manifest.adapter_type == "iceberg"
    assert manifest.publication_state == "accepted"
    assert manifest.published_at == _PUBLISHED_AT
    assert all(table.snapshot_id is not None for table in manifest.tables)
    assert all((table.destination_parts or 0) >= 1 for table in manifest.tables)
    assert sorted(name[-1] for name in catalog.catalog.list_tables(("synthetic_test",))) == [
        "customers",
        "events",
    ]
    for table_summary in manifest.tables:
        table = catalog.catalog.load_table(("synthetic_test", table_summary.physical_table_name))
        assert table.scan().to_arrow().num_rows == table_summary.rows

    retry = _adapter(tmp_path / "stage", catalog)
    assert retry.publish(output_plan, cancellation=_NeverCancelled()) == manifest
    assert catalog.commit_calls == 1


def test_create_requires_an_explicit_catalog_capability(tmp_path: Path) -> None:
    generation_plan, output = _fixture()
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = IcebergOutputAdapter(
        tmp_path / "stage",
        destination=_destination().model_copy(
            update={
                "atomic_create_enabled": False,
                "atomic_create_capability_ref": None,
            }
        ),
        catalog=catalog,
        signer=QualitySigner(_SIGNING_KEY),
    )

    with pytest.raises(OutputAdapterError) as error:
        adapter.plan(
            generation_plan,
            output,
            execution_id="iceberg-create-capability",
            effective_seed=19,
        )

    assert error.value.code == "OUTPUT_ATOMIC_CREATE_UNSUPPORTED"
    assert catalog.commit_calls == 0
    assert catalog.catalog.list_tables(("synthetic_test",)) == []


def test_create_conflict_is_non_visible_and_orphan_data_is_cleaned(tmp_path: Path) -> None:
    generation_plan, output = _fixture()
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    catalog.next_failure = "conflict"
    adapter = _adapter(tmp_path / "stage", catalog)
    output_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="iceberg-conflict",
        effective_seed=19,
    )

    with pytest.raises(OutputAdapterError) as error:
        OutputPublisher().publish(
            adapter,
            output_plan,
            _batches(output_plan),
            _accepted(generation_plan, output_plan.execution_id),
            cancellation=_NeverCancelled(),
        )

    assert error.value.code == "OUTPUT_COMMIT_CONFLICT"
    assert catalog.catalog.list_tables(("synthetic_test",)) == []
    assert not (tmp_path / "stage" / ".staging" / output_plan.stage_id).exists()


def test_ambiguous_commit_preserves_stage_and_reuses_same_prepared_transaction(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture()
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    catalog.next_failure = "unknown"
    adapter = _adapter(tmp_path / "stage", catalog)
    output_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="iceberg-ambiguous",
        effective_seed=19,
    )
    for batch in _batches(output_plan):
        adapter.stage_batch(
            output_plan,
            batch.dataset_id,
            batch.record_batch,
            batch_index=batch.batch_index,
            cancellation=_NeverCancelled(),
        )
    adapter.finalize_stage(output_plan, cancellation=_NeverCancelled())
    adapter.validate(
        output_plan,
        _accepted(generation_plan, output_plan.execution_id),
        cancellation=_NeverCancelled(),
    )

    with pytest.raises(OutputAdapterError) as error:
        adapter.publish(output_plan, cancellation=_NeverCancelled())
    assert error.value.code == "OUTPUT_COMMIT_STATE_UNKNOWN"
    adapter.abort(output_plan)
    assert (tmp_path / "stage" / ".staging" / output_plan.stage_id).exists()

    manifest = adapter.publish(output_plan, cancellation=_NeverCancelled())
    assert manifest.publication_state == "accepted"
    assert catalog.commit_calls == 2


def test_post_commit_transport_loss_repairs_receipt_without_duplicate_rows(
    tmp_path: Path,
) -> None:
    generation_plan, output = _fixture(rows=4)
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    catalog.next_failure = "unknown_after_commit"
    adapter = _adapter(tmp_path / "stage", catalog)

    output_plan, manifest = _publish(
        adapter,
        generation_plan,
        output,
        execution_id="iceberg-post-commit-loss",
    )

    assert manifest.publication_state == "accepted"
    assert catalog.commit_calls == 1
    for table_summary in manifest.tables:
        table = catalog.catalog.load_table(("synthetic_test", table_summary.physical_table_name))
        assert table.scan().to_arrow().num_rows == table_summary.rows
    assert (
        _adapter(tmp_path / "stage", catalog).publish(
            output_plan,
            cancellation=_NeverCancelled(),
        )
        == manifest
    )
    assert catalog.commit_calls == 1


def test_identity_partition_is_created_and_mismatch_is_rejected(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=4)
    partitioned = output.model_copy(
        update={
            "tables": tuple(
                table.model_copy(update={"partition_columns": ("event_type",)})
                if table.dataset_id == "events"
                else table
                for table in output.tables
            )
        }
    )
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog)
    _publish(
        adapter,
        generation_plan,
        partitioned,
        execution_id="iceberg-partition-create",
    )
    events = catalog.catalog.load_table(("synthetic_test", "events"))
    assert [field.name for field in events.spec().fields] == ["event_type"]

    unpartitioned_append = output.model_copy(update={"write_policy": WritePolicy.APPEND})
    output_plan = adapter.plan(
        generation_plan,
        unpartitioned_append,
        execution_id="iceberg-partition-mismatch",
        effective_seed=19,
    )
    with pytest.raises(OutputAdapterError) as error:
        OutputPublisher().publish(
            adapter,
            output_plan,
            _batches(output_plan),
            _accepted(generation_plan, output_plan.execution_id),
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == "OUTPUT_PARTITION_INCOMPATIBLE"


def test_append_then_replace_snapshot_obey_exact_schema_and_row_semantics(
    tmp_path: Path,
) -> None:
    generation_plan, create_output = _fixture(rows=5)
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog)
    _, created_manifest = _publish(
        adapter,
        generation_plan,
        create_output,
        execution_id="iceberg-policy-create",
    )
    expected_rows = {table.physical_table_name: table.rows for table in created_manifest.tables}

    append_output = create_output.model_copy(update={"write_policy": WritePolicy.APPEND})
    _publish(
        adapter,
        generation_plan,
        append_output,
        execution_id="iceberg-policy-append",
    )
    for table_name in ("customers", "events"):
        table = catalog.catalog.load_table(("synthetic_test", table_name))
        assert table.scan().to_arrow().num_rows == expected_rows[table_name] * 2

    replace_output = create_output.model_copy(update={"write_policy": WritePolicy.REPLACE_SNAPSHOT})
    _publish(
        adapter,
        generation_plan,
        replace_output,
        execution_id="iceberg-policy-replace",
    )
    for table_name in ("customers", "events"):
        table = catalog.catalog.load_table(("synthetic_test", table_name))
        assert table.scan().to_arrow().num_rows == expected_rows[table_name]


def test_existing_schema_change_is_rejected_before_any_catalog_commit(tmp_path: Path) -> None:
    generation_plan, create_output = _fixture(rows=3)
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog)
    _publish(
        adapter,
        generation_plan,
        create_output,
        execution_id="iceberg-schema-create",
    )
    customers = catalog.catalog.load_table(("synthetic_test", "customers"))
    with customers.update_schema() as update:
        update.add_column("unexpected", StringType())

    append_output = create_output.model_copy(update={"write_policy": WritePolicy.APPEND})
    output_plan = adapter.plan(
        generation_plan,
        append_output,
        execution_id="iceberg-schema-append",
        effective_seed=19,
    )
    before = catalog.commit_calls
    with pytest.raises(OutputAdapterError) as error:
        OutputPublisher().publish(
            adapter,
            output_plan,
            _batches(output_plan),
            _accepted(generation_plan, output_plan.execution_id),
            cancellation=_NeverCancelled(),
        )
    assert error.value.code == "OUTPUT_SCHEMA_INCOMPATIBLE"
    assert catalog.commit_calls == before


def test_prepare_failure_cleans_objects_from_the_current_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generation_plan, output = _fixture(rows=3)
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog, maximum_parts_per_table=1)
    captured: list[tuple[FileIO, tuple[str, ...]]] = []
    original = IcebergOutputAdapter._new_object_locations

    def exceed_part_limit(transaction: Transaction) -> tuple[tuple[str, ...], int]:
        locations, count = original(transaction)
        captured.append((transaction._table.io, locations))
        return locations, count + 1

    monkeypatch.setattr(
        IcebergOutputAdapter,
        "_new_object_locations",
        staticmethod(exceed_part_limit),
    )
    output_plan = adapter.plan(
        generation_plan,
        output,
        execution_id="iceberg-current-table-cleanup",
        effective_seed=19,
    )

    with pytest.raises(OutputAdapterError) as error:
        OutputPublisher().publish(
            adapter,
            output_plan,
            _batches(output_plan),
            _accepted(generation_plan, output_plan.execution_id),
            cancellation=_NeverCancelled(),
        )

    assert error.value.code == "OUTPUT_PART_LIMIT_EXCEEDED"
    assert captured
    assert all(
        not io.new_input(location).exists() for io, locations in captured for location in locations
    )


def test_retry_rejects_receipt_that_names_a_different_snapshot(tmp_path: Path) -> None:
    generation_plan, output = _fixture(rows=3)
    catalog = _MemoryAtomicCatalog(tmp_path / "warehouse")
    adapter = _adapter(tmp_path / "stage", catalog)
    output_plan, manifest = _publish(
        adapter,
        generation_plan,
        output,
        execution_id="iceberg-corrupt-receipt",
    )
    corrupted_tables = tuple(
        table.model_copy(update={"snapshot_id": (table.snapshot_id or 0) + 1})
        if index == 0
        else table
        for index, table in enumerate(manifest.tables)
    )
    payload = json.dumps(
        manifest.model_copy(update={"tables": corrupted_tables}).model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    for table_summary in manifest.tables:
        table = catalog.load_table(("synthetic_test", table_summary.physical_table_name))
        snapshot = table.current_snapshot()
        assert snapshot is not None and snapshot.summary is not None
        receipt_location = snapshot.summary["chitral.receipt-location"]
        with table.io.new_output(receipt_location).create(overwrite=True) as stream:
            stream.write(payload)

    with pytest.raises(OutputAdapterError) as error:
        _adapter(tmp_path / "stage", catalog).publish(
            output_plan,
            cancellation=_NeverCancelled(),
        )

    assert error.value.code == "OUTPUT_METADATA_CORRUPT"
