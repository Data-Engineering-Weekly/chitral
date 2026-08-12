"""Atomic Apache Iceberg-on-S3 output adapter using the REST catalog protocol."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pyarrow as pa
import pyarrow.parquet as pq
from pyiceberg.catalog import Catalog
from pyiceberg.catalog.rest import CommitTableRequest, TableIdentifier
from pyiceberg.expressions import AlwaysTrue
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.manifest import ManifestEntryStatus
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema, assign_fresh_schema_ids
from pyiceberg.table import CreateTableTransaction, Namespace, Table, Transaction
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.table.update import AssertCreate, AssertTableUUID
from pyiceberg.transforms import IdentityTransform

from app.core.config import settings
from app.generation.contracts import ENGINE_VERSION, CancellationSignal
from app.generation.output.iceberg_rest import (
    AtomicIcebergCatalog,
    IcebergCatalogCommitError,
    IcebergRestDestination,
)
from app.generation.output.parquet import ParquetOutputAdapter
from app.generation.output.planning import build_table_plans, validate_namespace
from app.generation.output.types import (
    OutputAdapterError,
    OutputManifest,
    OutputPlan,
    OutputStageSummary,
    OutputTablePlan,
    OutputTableSummary,
    OutputValidation,
)
from app.generation.quality_gates import QualityAttestation, QualitySigner
from app.generation.specs.compiler import CompiledOutput, GenerationPlan
from app.generation.specs.domain import WritePolicy

_MANIFEST_ID_PROPERTY = "chitral.manifest-id"
_EXECUTION_ID_PROPERTY = "chitral.execution-id"
_SPEC_HASH_PROPERTY = "chitral.spec-hash"
_OUTPUT_ID_PROPERTY = "chitral.output-id"
_TABLE_HASH_PROPERTY = "chitral.table-summary-sha256"
_RECEIPT_PROPERTY = "chitral.receipt-location"
_PUBLISHED_AT_PROPERTY = "chitral.published-at"
_MAX_RECEIPT_BYTES = 16 * 1024 * 1024
_MAX_MANIFEST_PARTS = 20_000


@dataclass(frozen=True, slots=True)
class _PreparedTable:
    identifier: tuple[str, ...]
    transaction: Transaction
    request: CommitTableRequest
    io: FileIO
    snapshot_id: int
    receipt_location: str
    orphan_locations: tuple[str, ...]
    summary: OutputTableSummary


@dataclass(slots=True)
class _Runtime:
    prepared: tuple[_PreparedTable, ...] = ()
    manifest: OutputManifest | None = None
    committed: bool = False
    ambiguous: bool = False
    published_at: datetime | None = None


class IcebergOutputAdapter:
    """Stage bounded Parquet locally, then atomically commit all Iceberg tables."""

    adapter_type = "iceberg"

    def __init__(
        self,
        root: Path,
        *,
        destination: IcebergRestDestination,
        catalog: AtomicIcebergCatalog,
        signer: QualitySigner,
        target_part_bytes: int | None = None,
        maximum_parts_per_table: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._root = root
        self._destination = destination
        self._catalog = catalog
        self._signer = signer
        self._target_part_bytes = (
            settings.output_target_part_bytes if target_part_bytes is None else target_part_bytes
        )
        self._maximum_parts = (
            settings.output_maximum_parts_per_table
            if maximum_parts_per_table is None
            else maximum_parts_per_table
        )
        if self._target_part_bytes < 1 or self._maximum_parts < 1:
            raise ValueError("output part limits must be positive")
        self._clock = clock or (lambda: datetime.now(UTC))
        self._stager = ParquetOutputAdapter(
            root,
            signer=signer,
            target_part_bytes=self._target_part_bytes,
            maximum_parts_per_table=self._maximum_parts,
            clock=self._clock,
        )
        self._runtime: dict[str, _Runtime] = {}

    def plan(
        self,
        generation_plan: GenerationPlan,
        output: CompiledOutput,
        *,
        execution_id: str,
        effective_seed: int,
    ) -> OutputPlan:
        if output.output_type != "lakehouse":
            raise OutputAdapterError(
                "OUTPUT_ADAPTER_UNAVAILABLE",
                "The requested output adapter is not installed.",
            )
        if output.destination_id != self._destination.destination_id:
            raise OutputAdapterError(
                "OUTPUT_DESTINATION_MISMATCH",
                "Output destination does not match the registered adapter.",
            )
        if output.namespace is None or not self._destination.allows_namespace(output.namespace):
            raise OutputAdapterError(
                "OUTPUT_NAMESPACE_NOT_ALLOWED",
                "Output namespace is not registered for this destination.",
            )
        if (
            output.write_policy is WritePolicy.CREATE
            and not self._destination.atomic_create_enabled
        ):
            raise OutputAdapterError(
                "OUTPUT_ATOMIC_CREATE_UNSUPPORTED",
                "The registered Iceberg catalog does not support atomic bundle creation.",
            )
        namespace = ".".join(validate_namespace(output.namespace))
        tables = build_table_plans(
            generation_plan,
            output,
            target_part_bytes=self._target_part_bytes,
            maximum_parts_per_table=self._maximum_parts,
            allow_partitions=True,
        )
        if sum(item.estimated_parts or 1 for item in tables) > _MAX_MANIFEST_PARTS:
            raise OutputAdapterError(
                "OUTPUT_MANIFEST_PART_LIMIT_EXCEEDED",
                "Estimated output exceeds the accepted manifest part budget.",
            )
        require_existing = output.write_policy is not WritePolicy.CREATE
        tables = tuple(
            table.model_copy(
                update={
                    "schema_action": "require_compatible" if require_existing else "create",
                    "collision_policy": "require_exists" if require_existing else "fail_if_exists",
                }
            )
            for table in tables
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
            destination_id=self._destination.destination_id,
            namespace=namespace,
            write_policy=output.write_policy,
            tables=tables,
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
        self._assert_plan(plan)
        if self._existing_manifest(plan) is not None:
            return
        self._stager.stage_batch(
            self._local_plan(plan),
            dataset_id,
            batch,
            batch_index=batch_index,
            cancellation=cancellation,
        )

    def finalize_stage(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputStageSummary:
        self._assert_plan(plan)
        existing = self._existing_manifest(plan)
        if existing is not None:
            return OutputStageSummary(
                stage_id=plan.stage_id,
                spec_hash=plan.spec_hash,
                tables=existing.tables,
            )
        summary = self._stager.finalize_stage(
            self._local_plan(plan),
            cancellation=cancellation,
        )
        if sum(len(table.parts) for table in summary.tables) > _MAX_MANIFEST_PARTS:
            raise OutputAdapterError(
                "OUTPUT_MANIFEST_PART_LIMIT_EXCEEDED",
                "Staged output exceeds the accepted manifest part budget.",
            )
        return summary

    def validate(
        self,
        plan: OutputPlan,
        attestation: QualityAttestation,
        *,
        cancellation: CancellationSignal,
    ) -> OutputValidation:
        self._assert_plan(plan)
        existing = self._existing_manifest(plan)
        if existing is not None:
            if not self._signer.verify(attestation, execution_id=plan.execution_id):
                raise OutputAdapterError(
                    "QUALITY_ATTESTATION_INVALID",
                    "Quality acceptance was not issued for this execution.",
                )
            if existing.quality != attestation:
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_COLLISION",
                    "Accepted output quality differs from the retry request.",
                )
            return OutputValidation(
                stage_id=plan.stage_id,
                execution_id=plan.execution_id,
                accepted=True,
                quality=existing.quality,
                tables=existing.tables,
            )
        validation = self._stager.validate(
            self._local_plan(plan),
            attestation,
            cancellation=cancellation,
        )
        self._preflight_catalog(plan, validation)
        return validation

    def publish(
        self,
        plan: OutputPlan,
        *,
        cancellation: CancellationSignal,
    ) -> OutputManifest:
        self._assert_plan(plan)
        cancellation.checkpoint()
        existing = self._existing_manifest(plan)
        if existing is not None:
            return existing
        validation = self._read_validation(plan)
        recovered = self._recover_committed(plan, validation)
        if recovered is not None:
            self._stager.abort(self._local_plan(plan))
            return recovered
        self._preflight_catalog(plan, validation)
        runtime = self._runtime.setdefault(plan.stage_id, _Runtime())
        if not runtime.prepared:
            runtime.published_at = self._clock()
            runtime.prepared = self._prepare_bundle(
                plan,
                validation,
                published_at=runtime.published_at,
                cancellation=cancellation,
            )
        try:
            self._catalog.commit_bundle(
                tuple(item.request for item in runtime.prepared),
                idempotency_key=self._manifest_id(plan),
            )
            runtime.committed = True
            runtime.ambiguous = False
        except IcebergCatalogCommitError as exc:
            if exc.kind == "unknown":
                runtime.ambiguous = True
                recovered = self._recover_committed(plan, validation)
                if recovered is not None:
                    runtime.manifest = recovered
                    runtime.committed = True
                    cancellation.checkpoint()
                    self._stager.abort(self._local_plan(plan))
                    return recovered
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_STATE_UNKNOWN",
                    "Iceberg commit state is unknown; retry with the same execution.",
                ) from exc
            self._delete_orphans(runtime.prepared)
            runtime.prepared = ()
            code = {
                "conflict": "OUTPUT_COMMIT_CONFLICT",
                "permission": "OUTPUT_DESTINATION_PERMISSION_DENIED",
                "unsupported": "OUTPUT_ATOMIC_COMMIT_UNSUPPORTED",
                "invalid": "OUTPUT_COMMIT_REJECTED",
            }[exc.kind]
            raise OutputAdapterError(code, "Iceberg catalog rejected output publication.") from exc
        manifest = self._build_manifest(
            plan,
            validation,
            tuple(item.summary for item in runtime.prepared),
            published_at=runtime.published_at or self._clock(),
        )
        try:
            self._verify_committed_snapshots(plan, runtime.prepared)
            self._write_receipts(runtime.prepared, manifest)
        except Exception as exc:
            runtime.ambiguous = True
            raise OutputAdapterError(
                "OUTPUT_COMMIT_STATE_UNKNOWN",
                "Iceberg commit succeeded but acceptance verification is incomplete.",
            ) from exc
        runtime.manifest = manifest
        cancellation.checkpoint()
        self._stager.abort(self._local_plan(plan))
        return manifest

    def abort(self, plan: OutputPlan) -> None:
        local_plan = self._local_plan(plan)
        runtime = self._runtime.get(plan.stage_id)
        if runtime is None:
            self._stager.abort(local_plan)
            return
        if runtime.committed or runtime.manifest is not None:
            self._stager.abort(local_plan)
            return
        if runtime.ambiguous:
            try:
                if self._existing_manifest(plan) is not None:
                    self._stager.abort(local_plan)
            except Exception:
                pass
            return
        self._delete_orphans(runtime.prepared)
        runtime.prepared = ()
        self._stager.abort(local_plan)

    def _preflight_catalog(self, plan: OutputPlan, validation: OutputValidation) -> None:
        namespace = validate_namespace(plan.namespace)
        try:
            if not self._catalog.namespace_exists(namespace):
                raise OutputAdapterError(
                    "OUTPUT_NAMESPACE_UNAVAILABLE",
                    "Registered output namespace is unavailable.",
                )
            summaries = {table.dataset_id: table for table in validation.tables}
            for table_plan in plan.tables:
                identifier = (*namespace, table_plan.physical_table_name)
                exists = self._catalog.table_exists(identifier)
                if plan.write_policy is WritePolicy.CREATE:
                    if exists:
                        raise OutputAdapterError(
                            "OUTPUT_TABLE_COLLISION",
                            "Create policy requires every output table to be absent.",
                        )
                    continue
                if not exists:
                    raise OutputAdapterError(
                        "OUTPUT_TABLE_UNAVAILABLE",
                        "Append/replace policy requires every output table to exist.",
                    )
                table = self._catalog.load_table(identifier)
                staged_schema = self._staged_schema(plan, summaries[table_plan.dataset_id])
                self._verify_existing_schema(table, staged_schema)
                self._verify_existing_partition(table, table_plan)
        except OutputAdapterError:
            raise
        except Exception as exc:
            raise OutputAdapterError(
                "OUTPUT_CATALOG_UNAVAILABLE",
                "Iceberg catalog preflight is unavailable.",
            ) from exc

    def _prepare_bundle(
        self,
        plan: OutputPlan,
        validation: OutputValidation,
        *,
        published_at: datetime,
        cancellation: CancellationSignal,
    ) -> tuple[_PreparedTable, ...]:
        namespace = validate_namespace(plan.namespace)
        summaries = {table.dataset_id: table for table in validation.tables}
        prepared: list[_PreparedTable] = []
        current_transaction: Transaction | None = None
        try:
            for table_plan in plan.tables:
                cancellation.checkpoint()
                summary = summaries[table_plan.dataset_id]
                arrow_schema = self._staged_schema(plan, summary)
                schema = self._iceberg_schema(arrow_schema)
                identifier = (*namespace, table_plan.physical_table_name)
                if plan.write_policy is WritePolicy.CREATE:
                    transaction: Transaction = self._catalog.create_table_transaction(
                        identifier,
                        schema,
                        self._partition_spec(schema, table_plan.partition_columns),
                        {
                            "format-version": "2",
                            "write.object-storage.enabled": "true",
                            "write.target-file-size-bytes": str(table_plan.target_part_bytes),
                        },
                    )
                else:
                    transaction = self._catalog.load_table(identifier).transaction()
                current_transaction = transaction
                table = self._transaction_table(transaction)
                receipt_location = (
                    f"{table.location().rstrip('/')}/metadata/"
                    f"chitral-manifests/{self._manifest_id(plan)}.json"
                )
                snapshot_properties = {
                    _MANIFEST_ID_PROPERTY: self._manifest_id(plan),
                    _EXECUTION_ID_PROPERTY: plan.execution_id,
                    _SPEC_HASH_PROPERTY: plan.spec_hash,
                    _OUTPUT_ID_PROPERTY: plan.output_id,
                    _TABLE_HASH_PROPERTY: self._table_hash(summary),
                    _RECEIPT_PROPERTY: receipt_location,
                    _PUBLISHED_AT_PROPERTY: published_at.isoformat(),
                }
                if plan.write_policy is WritePolicy.REPLACE_SNAPSHOT:
                    transaction.delete(
                        AlwaysTrue(),
                        snapshot_properties=snapshot_properties,
                    )
                for part in summary.parts:
                    cancellation.checkpoint()
                    transaction.append(
                        pq.read_table(self._staged_part_path(plan, part.object_name)),
                        snapshot_properties=snapshot_properties,
                    )
                metadata = transaction.table_metadata
                snapshot = metadata.current_snapshot()
                if snapshot is None:
                    raise OutputAdapterError(
                        "OUTPUT_ICEBERG_SNAPSHOT_MISSING",
                        "Iceberg did not produce a staged snapshot.",
                    )
                orphan_locations, data_file_count = self._new_object_locations(transaction)
                if data_file_count > table_plan.maximum_parts:
                    raise OutputAdapterError(
                        "OUTPUT_PART_LIMIT_EXCEEDED",
                        "Iceberg output exceeds the accepted part budget.",
                    )
                request = self._commit_request(identifier, transaction)
                prepared.append(
                    _PreparedTable(
                        identifier=identifier,
                        transaction=transaction,
                        request=request,
                        io=table.io,
                        snapshot_id=snapshot.snapshot_id,
                        receipt_location=receipt_location,
                        orphan_locations=orphan_locations,
                        summary=summary.model_copy(
                            update={
                                "snapshot_id": snapshot.snapshot_id,
                                "destination_parts": data_file_count,
                            }
                        ),
                    )
                )
                current_transaction = None
            return tuple(prepared)
        except Exception:
            if current_transaction is not None:
                with suppress(Exception):
                    current_table = self._transaction_table(current_transaction)
                    current_locations, _ = self._new_object_locations(current_transaction)
                    self._delete_locations(current_table.io, current_locations)
            self._delete_orphans(tuple(prepared))
            raise

    @staticmethod
    def _commit_request(
        identifier: tuple[str, ...],
        transaction: Transaction,
    ) -> CommitTableRequest:
        # PyIceberg 0.11 does not expose staged requirements/updates publicly;
        # the dependency is pinned and this compatibility boundary is tested.
        updates = transaction._updates
        requirements = transaction._requirements
        if isinstance(transaction, CreateTableTransaction):
            # Matches PyIceberg CreateTableTransaction.commit_transaction:
            # creation has one AssertCreate requirement; staged snapshot
            # assertions refer to metadata that is not catalog-visible yet.
            requirements = (AssertCreate(),)
        else:
            requirements = (
                *requirements,
                AssertTableUUID(uuid=transaction.table_metadata.table_uuid),
            )
        return CommitTableRequest(
            identifier=TableIdentifier(
                namespace=Namespace(root=list(identifier[:-1])),
                name=identifier[-1],
            ),
            requirements=requirements,
            updates=updates,
        )

    @staticmethod
    def _new_object_locations(transaction: Transaction) -> tuple[tuple[str, ...], int]:
        table = IcebergOutputAdapter._transaction_table(transaction)
        base_snapshot_ids = {item.snapshot_id for item in table.metadata.snapshots}
        metadata = transaction.table_metadata
        new_snapshots = [
            item for item in metadata.snapshots if item.snapshot_id not in base_snapshot_ids
        ]
        new_snapshot_ids = {item.snapshot_id for item in new_snapshots}
        locations: set[str] = set()
        data_locations: set[str] = set()
        for snapshot in new_snapshots:
            if snapshot.manifest_list:
                locations.add(snapshot.manifest_list)
            for manifest in snapshot.manifests(table.io):
                if manifest.added_snapshot_id in new_snapshot_ids:
                    locations.add(manifest.manifest_path)
                for entry in manifest.fetch_manifest_entry(table.io, discard_deleted=False):
                    if (
                        entry.status is ManifestEntryStatus.ADDED
                        and entry.snapshot_id in new_snapshot_ids
                    ):
                        data_locations.add(entry.data_file.file_path)
        locations.update(data_locations)
        return tuple(sorted(locations)), len(data_locations)

    def _build_manifest(
        self,
        plan: OutputPlan,
        validation: OutputValidation,
        tables: tuple[OutputTableSummary, ...],
        *,
        published_at: datetime,
    ) -> OutputManifest:
        by_dataset = {item.dataset_id: item for item in tables}
        return OutputManifest(
            manifest_id=self._manifest_id(plan),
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
            published_at=published_at,
            tables=tuple(by_dataset[table.dataset_id] for table in plan.tables),
            quality=validation.quality,
            warnings=tuple(
                result.safe_message
                for result in validation.quality.report.results
                if result.violation_count > 0
            ),
        )

    def _existing_manifest(self, plan: OutputPlan) -> OutputManifest | None:
        namespace = validate_namespace(plan.namespace)
        discovered: list[tuple[Table, Snapshot]] = []
        missing = 0
        try:
            for table_plan in plan.tables:
                identifier = (*namespace, table_plan.physical_table_name)
                if not self._catalog.table_exists(identifier):
                    missing += 1
                    continue
                table = self._catalog.load_table(identifier)
                snapshot = self._find_snapshot(table, self._manifest_id(plan))
                if snapshot is None:
                    missing += 1
                else:
                    discovered.append((table, snapshot))
        except Exception as exc:
            raise OutputAdapterError(
                "OUTPUT_CATALOG_UNAVAILABLE",
                "Iceberg acceptance reconciliation is unavailable.",
            ) from exc
        if discovered and missing:
            raise OutputAdapterError(
                "OUTPUT_PARTIAL_COMMIT_DETECTED",
                "Iceberg catalog contains a partial accepted bundle.",
            )
        if not discovered:
            return None
        for table, snapshot in discovered:
            receipt_location = self._snapshot_property(snapshot, _RECEIPT_PROPERTY)
            if not receipt_location:
                continue
            manifest = self._read_receipt(table.io, receipt_location)
            if manifest is None:
                continue
            self._verify_manifest_identity(manifest, plan)
            expected_snapshots = {
                item.physical_table_name: item.snapshot_id for item in manifest.tables
            }
            snapshots_match = all(
                expected_snapshots.get(table_plan.physical_table_name)
                == discovered_snapshot.snapshot_id
                for table_plan, (_, discovered_snapshot) in zip(
                    plan.tables, discovered, strict=True
                )
            )
            if len(expected_snapshots) != len(plan.tables) or not snapshots_match:
                raise OutputAdapterError(
                    "OUTPUT_METADATA_CORRUPT",
                    "Iceberg receipt does not match every committed table snapshot.",
                )
            return manifest
        return None

    def _recover_committed(
        self,
        plan: OutputPlan,
        validation: OutputValidation,
    ) -> OutputManifest | None:
        """Repair a missing receipt after a successful or ambiguous REST commit."""

        namespace = validate_namespace(plan.namespace)
        local_summaries = {item.dataset_id: item for item in validation.tables}
        recovered: list[OutputTableSummary] = []
        receipt_targets: list[tuple[FileIO, str]] = []
        published_at: datetime | None = None
        found = 0
        try:
            for table_plan in plan.tables:
                identifier = (*namespace, table_plan.physical_table_name)
                if not self._catalog.table_exists(identifier):
                    continue
                table = self._catalog.load_table(identifier)
                snapshots = [
                    snapshot
                    for snapshot in table.metadata.snapshots
                    if self._snapshot_property(snapshot, _MANIFEST_ID_PROPERTY)
                    == self._manifest_id(plan)
                ]
                if not snapshots:
                    continue
                found += 1
                snapshot = snapshots[-1]
                local_summary = local_summaries[table_plan.dataset_id]
                if self._snapshot_property(snapshot, _TABLE_HASH_PROPERTY) != self._table_hash(
                    local_summary
                ):
                    raise OutputAdapterError(
                        "OUTPUT_COMMIT_COLLISION",
                        "Committed Iceberg snapshot differs from the validated stage.",
                    )
                receipt_location = self._snapshot_property(snapshot, _RECEIPT_PROPERTY)
                published_value = self._snapshot_property(snapshot, _PUBLISHED_AT_PROPERTY)
                if receipt_location is None or published_value is None:
                    raise OutputAdapterError(
                        "OUTPUT_METADATA_CORRUPT",
                        "Committed Iceberg snapshot is missing acceptance metadata.",
                    )
                candidate_time = datetime.fromisoformat(published_value)
                if candidate_time.tzinfo is None:
                    raise ValueError("published timestamp must be timezone-aware")
                if published_at is not None and candidate_time != published_at:
                    raise OutputAdapterError(
                        "OUTPUT_COMMIT_COLLISION",
                        "Committed Iceberg tables disagree on acceptance time.",
                    )
                published_at = candidate_time
                destination_parts = sum(
                    int(self._snapshot_property(item, "added-data-files") or "0")
                    for item in snapshots
                )
                recovered.append(
                    local_summary.model_copy(
                        update={
                            "snapshot_id": snapshot.snapshot_id,
                            "destination_parts": destination_parts,
                        }
                    )
                )
                receipt_targets.append((table.io, receipt_location))
        except OutputAdapterError:
            raise
        except Exception as exc:
            raise OutputAdapterError(
                "OUTPUT_CATALOG_UNAVAILABLE",
                "Iceberg commit reconciliation is unavailable.",
            ) from exc
        if found == 0:
            return None
        if found != len(plan.tables) or published_at is None:
            raise OutputAdapterError(
                "OUTPUT_PARTIAL_COMMIT_DETECTED",
                "Iceberg catalog contains a partial accepted bundle.",
            )
        manifest = self._build_manifest(
            plan,
            validation,
            tuple(recovered),
            published_at=published_at,
        )
        self._write_receipt_targets(tuple(receipt_targets), manifest)
        return manifest

    @staticmethod
    def _find_snapshot(table: Table, manifest_id: str) -> Snapshot | None:
        for snapshot in reversed(table.metadata.snapshots):
            if (
                IcebergOutputAdapter._snapshot_property(snapshot, _MANIFEST_ID_PROPERTY)
                == manifest_id
            ):
                return snapshot
        return None

    def _verify_committed_snapshots(
        self,
        plan: OutputPlan,
        prepared: tuple[_PreparedTable, ...],
    ) -> None:
        for item in prepared:
            table = self._catalog.load_table(item.identifier)
            snapshot = self._find_snapshot(table, self._manifest_id(plan))
            if snapshot is None or snapshot.snapshot_id != item.snapshot_id:
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_VERIFICATION_FAILED",
                    "Iceberg snapshot acceptance could not be verified.",
                )
            if self._snapshot_property(snapshot, _TABLE_HASH_PROPERTY) != self._table_hash(
                item.summary
            ):
                raise OutputAdapterError(
                    "OUTPUT_COMMIT_VERIFICATION_FAILED",
                    "Iceberg snapshot summary does not match staged output.",
                )

    def _write_receipts(
        self,
        prepared: tuple[_PreparedTable, ...],
        manifest: OutputManifest,
    ) -> None:
        self._write_receipt_targets(
            tuple((item.io, item.receipt_location) for item in prepared),
            manifest,
        )

    def _write_receipt_targets(
        self,
        targets: tuple[tuple[FileIO, str], ...],
        manifest: OutputManifest,
    ) -> None:
        payload = json.dumps(
            manifest.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        if len(payload) > _MAX_RECEIPT_BYTES:
            raise OutputAdapterError(
                "OUTPUT_MANIFEST_SIZE_EXCEEDED",
                "Iceberg acceptance receipt exceeds the size limit.",
            )
        for io, receipt_location in targets:
            output = io.new_output(receipt_location)
            if output.exists():
                if self._read_receipt_bytes(io, receipt_location) != payload:
                    raise OutputAdapterError(
                        "OUTPUT_COMMIT_COLLISION",
                        "Iceberg acceptance receipt collides with different content.",
                    )
                continue
            try:
                with output.create(overwrite=False) as stream:
                    stream.write(payload)
            except Exception:
                if self._read_receipt_bytes(io, receipt_location) != payload:
                    raise

    def _read_receipt(self, io: FileIO, location: str) -> OutputManifest | None:
        payload = self._read_receipt_bytes(io, location)
        if payload is None:
            return None
        try:
            return OutputManifest.model_validate_json(payload)
        except ValueError as exc:
            raise OutputAdapterError(
                "OUTPUT_METADATA_CORRUPT",
                "Iceberg acceptance receipt is corrupt.",
            ) from exc

    @staticmethod
    def _read_receipt_bytes(io: FileIO, location: str) -> bytes | None:
        input_file = io.new_input(location)
        if not input_file.exists():
            return None
        with input_file.open() as stream:
            payload = stream.read(_MAX_RECEIPT_BYTES + 1)
        if len(payload) > _MAX_RECEIPT_BYTES:
            raise OutputAdapterError(
                "OUTPUT_MANIFEST_SIZE_EXCEEDED",
                "Iceberg acceptance receipt exceeds the size limit.",
            )
        return payload

    def _read_validation(self, plan: OutputPlan) -> OutputValidation:
        path = self._root / ".staging" / plan.stage_id / "validation.json"
        try:
            validation = OutputValidation.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OutputAdapterError(
                "OUTPUT_STAGE_NOT_VALIDATED",
                "Output must be finalized and accepted before publication.",
            ) from exc
        if validation.stage_id != plan.stage_id or validation.execution_id != plan.execution_id:
            raise OutputAdapterError(
                "OUTPUT_COMMIT_COLLISION",
                "Staged validation does not match the immutable output plan.",
            )
        return validation

    def _staged_schema(self, plan: OutputPlan, summary: OutputTableSummary) -> pa.Schema:
        path = self._staged_part_path(plan, summary.parts[0].object_name)
        return pq.read_schema(path).remove_metadata()

    def _staged_part_path(self, plan: OutputPlan, object_name: str) -> Path:
        if Path(object_name).name != object_name:
            raise OutputAdapterError(
                "OUTPUT_PART_IDENTIFIER_INVALID",
                "Staged output metadata contains an invalid object identifier.",
            )
        return self._root / ".staging" / plan.stage_id / object_name

    @staticmethod
    def _partition_spec(schema: Schema, columns: tuple[str, ...]) -> PartitionSpec:
        return PartitionSpec(
            *(
                PartitionField(
                    source_id=schema.find_field(column).field_id,
                    field_id=1000 + index,
                    transform=IdentityTransform(),
                    name=column,
                )
                for index, column in enumerate(columns)
            )
        )

    @staticmethod
    def _iceberg_schema(schema: pa.Schema) -> Schema:
        # Catalog's converter is the PyIceberg 0.11 path for Arrow schemas
        # without embedded field IDs; the dependency is pinned and tested.
        without_ids = Catalog._convert_schema_if_needed(schema)
        return assign_fresh_schema_ids(without_ids)

    @staticmethod
    def _verify_existing_schema(table: Table, staged_schema: pa.Schema) -> None:
        actual = tuple(
            (field.name, str(field.type))
            for field in schema_to_pyarrow(
                table.schema(),
                include_field_ids=False,
            ).remove_metadata()
        )
        normalized_staged = schema_to_pyarrow(
            IcebergOutputAdapter._iceberg_schema(staged_schema),
            include_field_ids=False,
        ).remove_metadata()
        expected = tuple((field.name, str(field.type)) for field in normalized_staged)
        if actual != expected:
            raise OutputAdapterError(
                "OUTPUT_SCHEMA_INCOMPATIBLE",
                "Existing Iceberg schema is not exactly compatible with staged output.",
            )

    @staticmethod
    def _verify_existing_partition(table: Table, table_plan: OutputTablePlan) -> None:
        fields = table.spec().fields
        if any(not isinstance(field.transform, IdentityTransform) for field in fields):
            raise OutputAdapterError(
                "OUTPUT_PARTITION_INCOMPATIBLE",
                "Existing Iceberg partition transforms are unsupported.",
            )
        actual = tuple(table.schema().find_field(field.source_id).name for field in fields)
        if actual != table_plan.partition_columns:
            raise OutputAdapterError(
                "OUTPUT_PARTITION_INCOMPATIBLE",
                "Existing Iceberg partition policy differs from the immutable output plan.",
            )

    @staticmethod
    def _snapshot_property(snapshot: Snapshot, key: str) -> str | None:
        if snapshot.summary is None:
            return None
        summary = cast(Mapping[str, str], snapshot.summary)
        return summary.get(key)

    @staticmethod
    def _transaction_table(transaction: Transaction) -> Table:
        return cast(Table, transaction._table)

    @staticmethod
    def _delete_orphans(prepared: tuple[_PreparedTable, ...]) -> None:
        for item in reversed(prepared):
            IcebergOutputAdapter._delete_locations(item.io, item.orphan_locations)

    @staticmethod
    def _delete_locations(io: FileIO, locations: tuple[str, ...]) -> None:
        for location in reversed(locations):
            with suppress(Exception):
                io.delete(location)

    @staticmethod
    def _table_hash(summary: OutputTableSummary) -> str:
        normalized = summary.model_copy(update={"snapshot_id": None, "destination_parts": None})
        payload = json.dumps(
            normalized.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _manifest_id(plan: OutputPlan) -> str:
        return hashlib.sha256(
            f"manifest|{plan.execution_id}|{plan.output_id}|{plan.spec_hash}".encode()
        ).hexdigest()

    @staticmethod
    def _verify_manifest_identity(manifest: OutputManifest, plan: OutputPlan) -> None:
        if (
            manifest.adapter_type != "iceberg"
            or manifest.execution_id != plan.execution_id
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
                "Accepted Iceberg output identity collides with a different plan.",
            )

    @staticmethod
    def _local_plan(plan: OutputPlan) -> OutputPlan:
        return plan.model_copy(
            update={
                "adapter_type": "parquet",
                "destination_id": "download",
                "namespace": "artifacts",
                "write_policy": WritePolicy.CREATE,
                "tables": tuple(
                    table.model_copy(
                        update={
                            "partition_columns": (),
                            "schema_action": "create",
                            "collision_policy": "fail_if_exists",
                        }
                    )
                    for table in plan.tables
                ),
            }
        )

    def _assert_plan(self, plan: OutputPlan) -> None:
        if (
            plan.adapter_type != self.adapter_type
            or plan.destination_id != self._destination.destination_id
            or not self._destination.allows_namespace(plan.namespace)
        ):
            raise OutputAdapterError(
                "OUTPUT_ADAPTER_MISMATCH",
                "Output adapter does not match plan.",
            )
