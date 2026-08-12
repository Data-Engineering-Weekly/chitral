"""Pure, destination-neutral table planning shared by output adapters."""

from __future__ import annotations

import math
import re

from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical
from app.generation.output.types import OutputAdapterError, OutputTablePlan
from app.generation.specs.compiler import CompiledOutput, GenerationPlan
from app.generation.specs.domain import GenerationMode

OUTPUT_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
DESTINATION_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")
NAMESPACE_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

_DIRECT_PARTITION_TOKENS = (
    "email",
    "phone",
    "address",
    "customer_id",
    "user_id",
    "session_id",
    "token",
    "secret",
)


def build_table_plans(
    generation_plan: GenerationPlan,
    output: CompiledOutput,
    *,
    target_part_bytes: int,
    maximum_parts_per_table: int,
    allow_partitions: bool,
) -> tuple[OutputTablePlan, ...]:
    """Validate complete mappings and calculate deterministic capacity estimates."""

    if not OUTPUT_IDENTIFIER.fullmatch(output.output_id):
        raise OutputAdapterError("OUTPUT_IDENTIFIER_INVALID", "Output ID is invalid.")
    datasets = {item.dataset_id: item for item in generation_plan.datasets}
    seen_datasets: set[str] = set()
    seen_names: set[str] = set()
    table_plans: list[OutputTablePlan] = []
    journey_dataset_ids = {event.dataset_id for event in generation_plan.events}
    for mapping in output.tables:
        dataset = datasets.get(mapping.dataset_id)
        if dataset is None:
            raise OutputAdapterError(
                "OUTPUT_DATASET_UNAVAILABLE",
                "Output mapping references an unavailable dataset.",
            )
        normalized_name = mapping.table_name.casefold()
        if not OUTPUT_IDENTIFIER.fullmatch(mapping.table_name):
            raise OutputAdapterError(
                "OUTPUT_TABLE_IDENTIFIER_INVALID",
                "Output table identifier is invalid.",
            )
        if mapping.dataset_id in seen_datasets or normalized_name in seen_names:
            raise OutputAdapterError(
                "OUTPUT_MAPPING_COLLISION",
                "Output mappings contain a dataset or table collision.",
            )
        if len(mapping.partition_columns) > 3:
            raise OutputAdapterError(
                "OUTPUT_PARTITION_LIMIT_EXCEEDED",
                "Output partition count exceeds the accepted limit.",
            )
        fields = set(dataset.field_names)
        for column in mapping.partition_columns:
            if column not in fields:
                raise OutputAdapterError(
                    "OUTPUT_PARTITION_COLUMN_UNAVAILABLE",
                    "Output partition column is unavailable.",
                )
            normalized_column = column.casefold()
            if column in dataset.primary_key_fields or any(
                token in normalized_column for token in _DIRECT_PARTITION_TOKENS
            ):
                raise OutputAdapterError(
                    "OUTPUT_PARTITION_HIGH_CARDINALITY",
                    "Output partition policy rejects a high-cardinality column.",
                )
        if mapping.partition_columns and not allow_partitions:
            raise OutputAdapterError(
                "OUTPUT_PARTITION_UNSUPPORTED_REFERENCE",
                "Downloadable Parquet bundles do not expose partitioned table layout.",
            )
        seen_datasets.add(mapping.dataset_id)
        seen_names.add(normalized_name)
        expected_rows = (
            None
            if generation_plan.mode is GenerationMode.JOURNEY_SCENARIO
            and dataset.dataset_id in journey_dataset_ids
            else dataset.output_rows
        )
        estimated_bytes = (
            expected_rows * estimated_row_width(dataset.field_types)
            if expected_rows is not None
            else None
        )
        estimated_parts = (
            max(1, math.ceil(estimated_bytes / target_part_bytes))
            if estimated_bytes is not None
            else None
        )
        if estimated_parts is not None and estimated_parts > maximum_parts_per_table:
            raise OutputAdapterError(
                "OUTPUT_ESTIMATED_PART_LIMIT_EXCEEDED",
                "Estimated output exceeds the accepted part budget.",
            )
        table_plans.append(
            OutputTablePlan(
                dataset_id=dataset.dataset_id,
                logical_table_name=dataset.table_name,
                physical_table_name=mapping.table_name,
                fields=dataset.field_types,
                expected_rows=expected_rows,
                estimated_bytes=estimated_bytes,
                estimated_parts=estimated_parts,
                partition_columns=tuple(mapping.partition_columns),
                target_part_bytes=target_part_bytes,
                maximum_parts=maximum_parts_per_table,
            )
        )
    if set(datasets) != seen_datasets:
        raise OutputAdapterError(
            "OUTPUT_TABLE_SET_INCOMPLETE",
            "Output must map every selected physical table exactly once.",
        )
    return tuple(sorted(table_plans, key=lambda item: item.dataset_id))


def validate_namespace(namespace: str) -> tuple[str, ...]:
    """Return a safe multipart Iceberg namespace without composing SQL or paths."""

    parts = tuple(namespace.split("."))
    if not parts or any(not NAMESPACE_SEGMENT.fullmatch(part) for part in parts):
        raise OutputAdapterError("OUTPUT_NAMESPACE_INVALID", "Output namespace is invalid.")
    return parts


def estimated_row_width(fields: tuple[tuple[str, str], ...]) -> int:
    width = 0
    for _name, data_type in fields:
        if is_boolean(data_type):
            width += 1
        elif is_numerical(data_type) or is_datetime(data_type):
            width += 8
        elif is_json(data_type):
            width += 256
        else:
            width += 64
    return max(width, 1)
