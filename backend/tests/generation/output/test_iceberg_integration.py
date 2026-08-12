"""Real Iceberg REST + S3-compatible publication integration gate."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from pyiceberg.catalog.rest import RestCatalog
from pyiceberg.partitioning import PartitionSpec

from app.generation.output.iceberg import IcebergOutputAdapter
from app.generation.output.iceberg_rest import (
    IcebergRestDestination,
    PyIcebergRestCatalogClient,
)
from app.generation.output.types import OutputAdapterError
from app.generation.quality_gates import QualitySigner
from app.generation.specs.domain import WritePolicy
from tests.generation.output.test_iceberg_output_adapter import (
    _accepted,
    _batches,
    _fixture,
    _NeverCancelled,
)

pytestmark = pytest.mark.integration

_SIGNING_KEY = "phase-6-iceberg-adapter-signing-key"


def test_existing_journey_bundle_is_atomically_committed_and_recoverable_on_rest_s3(
    tmp_path: Path,
) -> None:
    rest_uri = os.getenv("TEST_ICEBERG_REST_URI")
    s3_endpoint = os.getenv("TEST_ICEBERG_S3_ENDPOINT")
    if not rest_uri or not s3_endpoint:
        pytest.skip("isolated Iceberg REST/S3 fixture is not configured")

    namespace = f"synthetic_test_{uuid.uuid4().hex[:12]}"
    destination = IcebergRestDestination(
        destination_id="test_iceberg",
        catalog_name="test_rest",
        catalog_uri=rest_uri,
        warehouse="s3://chitral-iceberg-test/warehouse",
        allowed_namespaces=(namespace,),
        auth_mode="none",
        aws_region="us-east-1",
        s3_endpoint=s3_endpoint,
        allow_insecure_localhost=True,
    )
    catalog = RestCatalog(
        "test_rest",
        **destination.catalog_properties(),
    )
    client = PyIcebergRestCatalogClient(destination, catalog=catalog)
    catalog.create_namespace((namespace,))
    generation_plan, compiled_output = _fixture(rows=12)
    compiled_output = compiled_output.model_copy(
        update={"namespace": namespace, "write_policy": WritePolicy.APPEND}
    )
    adapter = IcebergOutputAdapter(
        tmp_path / "staging",
        destination=destination,
        catalog=client,
        signer=QualitySigner(_SIGNING_KEY),
        target_part_bytes=1024 * 1024,
        maximum_parts_per_table=16,
    )
    output_plan = adapter.plan(
        generation_plan,
        compiled_output,
        execution_id=f"integration-{uuid.uuid4().hex}",
        effective_seed=91,
    )
    identifiers = [(namespace, table.physical_table_name) for table in output_plan.tables]
    try:
        batches = _batches(output_plan)
        for table_plan, batch in zip(output_plan.tables, batches, strict=True):
            catalog.create_table(
                (namespace, table_plan.physical_table_name),
                schema=batch.record_batch.schema,
                partition_spec=PartitionSpec(),
                properties={"format-version": "2"},
            )
        assert sorted(catalog.list_tables((namespace,))) == sorted(identifiers)
        assert all(
            catalog.load_table(identifier).scan().to_arrow().num_rows == 0
            for identifier in identifiers
        )

        for batch in batches:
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
        assert all(
            catalog.load_table(identifier).scan().to_arrow().num_rows == 0
            for identifier in identifiers
        )

        manifest = adapter.publish(output_plan, cancellation=_NeverCancelled())

        assert manifest.publication_state == "accepted"
        assert manifest.adapter_type == "iceberg"
        assert len(manifest.tables) == 2
        assert sorted(catalog.list_tables((namespace,))) == sorted(identifiers)
        for summary in manifest.tables:
            table = catalog.load_table((namespace, summary.physical_table_name))
            assert table.scan().to_arrow().num_rows == summary.rows
            assert table.current_snapshot() is not None
            assert summary.snapshot_id is not None
            data_files = table.inspect.data_files().to_pylist()
            assert len(data_files) == summary.destination_parts
            assert all(item["file_path"].startswith("s3://") for item in data_files)

        retry_adapter = IcebergOutputAdapter(
            tmp_path / "staging",
            destination=destination,
            catalog=client,
            signer=QualitySigner(_SIGNING_KEY),
            target_part_bytes=1024 * 1024,
            maximum_parts_per_table=16,
        )
        assert (
            retry_adapter.publish(
                output_plan,
                cancellation=_NeverCancelled(),
            )
            == manifest
        )
        for summary in manifest.tables:
            table = catalog.load_table((namespace, summary.physical_table_name))
            assert table.scan().to_arrow().num_rows == summary.rows

        replace_output = compiled_output.model_copy(
            update={"write_policy": WritePolicy.REPLACE_SNAPSHOT}
        )
        replace_adapter = IcebergOutputAdapter(
            tmp_path / "replace-staging",
            destination=destination,
            catalog=client,
            signer=QualitySigner(_SIGNING_KEY),
            target_part_bytes=1024 * 1024,
            maximum_parts_per_table=16,
        )
        replace_plan = replace_adapter.plan(
            generation_plan,
            replace_output,
            execution_id=f"replace-integration-{uuid.uuid4().hex}",
            effective_seed=92,
        )
        replace_batches = _batches(replace_plan)
        for batch in replace_batches:
            replace_adapter.stage_batch(
                replace_plan,
                batch.dataset_id,
                batch.record_batch,
                batch_index=batch.batch_index,
                cancellation=_NeverCancelled(),
            )
        replace_adapter.finalize_stage(
            replace_plan,
            cancellation=_NeverCancelled(),
        )
        replace_adapter.validate(
            replace_plan,
            _accepted(generation_plan, replace_plan.execution_id),
            cancellation=_NeverCancelled(),
        )
        replaced = replace_adapter.publish(
            replace_plan,
            cancellation=_NeverCancelled(),
        )
        assert replaced.write_policy is WritePolicy.REPLACE_SNAPSHOT
        for summary in replaced.tables:
            table = catalog.load_table((namespace, summary.physical_table_name))
            assert table.scan().to_arrow().num_rows == summary.rows
            assert summary.snapshot_id is not None
            assert summary.snapshot_id != next(
                item.snapshot_id
                for item in manifest.tables
                if item.dataset_id == summary.dataset_id
            )
        assert (
            IcebergOutputAdapter(
                tmp_path / "replace-staging",
                destination=destination,
                catalog=client,
                signer=QualitySigner(_SIGNING_KEY),
            ).publish(replace_plan, cancellation=_NeverCancelled())
            == replaced
        )
    finally:
        for identifier in identifiers:
            if catalog.table_exists(identifier):
                catalog.purge_table(identifier)
        if catalog.namespace_exists((namespace,)):
            catalog.drop_namespace((namespace,))
        client.close()


def test_absent_multi_table_create_fails_closed_on_standard_rest_fixture(
    tmp_path: Path,
) -> None:
    """The REST spec routes staged create through a per-table commit endpoint.

    The multi-table transaction endpoint in the official fixture consequently
    cannot atomically create absent tables. This capability probe must remain a
    fail-closed success until a selected catalog proves a stronger extension.
    """

    rest_uri = os.getenv("TEST_ICEBERG_REST_URI")
    s3_endpoint = os.getenv("TEST_ICEBERG_S3_ENDPOINT")
    if not rest_uri or not s3_endpoint:
        pytest.skip("isolated Iceberg REST/S3 fixture is not configured")

    namespace = f"synthetic_create_probe_{uuid.uuid4().hex[:12]}"
    destination = IcebergRestDestination(
        destination_id="test_iceberg",
        catalog_name="test_rest",
        catalog_uri=rest_uri,
        warehouse="s3://chitral-iceberg-test/warehouse",
        allowed_namespaces=(namespace,),
        auth_mode="none",
        aws_region="us-east-1",
        s3_endpoint=s3_endpoint,
        allow_insecure_localhost=True,
        atomic_create_enabled=True,
        atomic_create_capability_ref="apache-fixture/negative-create-probe",
    )
    catalog = RestCatalog("test_rest", **destination.catalog_properties())
    client = PyIcebergRestCatalogClient(destination, catalog=catalog)
    catalog.create_namespace((namespace,))
    generation_plan, compiled_output = _fixture(rows=3)
    compiled_output = compiled_output.model_copy(update={"namespace": namespace})
    adapter = IcebergOutputAdapter(
        tmp_path / "staging",
        destination=destination,
        catalog=client,
        signer=QualitySigner(_SIGNING_KEY),
        target_part_bytes=1024 * 1024,
        maximum_parts_per_table=16,
    )
    output_plan = adapter.plan(
        generation_plan,
        compiled_output,
        execution_id=f"create-probe-{uuid.uuid4().hex}",
        effective_seed=91,
    )
    try:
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

        assert error.value.code == "OUTPUT_ATOMIC_COMMIT_UNSUPPORTED"
        assert catalog.list_tables((namespace,)) == []
    finally:
        for table_plan in output_plan.tables:
            identifier = (namespace, table_plan.physical_table_name)
            if catalog.table_exists(identifier):
                catalog.purge_table(identifier)
        if catalog.namespace_exists((namespace,)):
            catalog.drop_namespace((namespace,))
        client.close()
