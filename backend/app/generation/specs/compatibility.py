"""Pure adapter from the existing synthesis request to an ephemeral plan."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompilationResult,
    CompilerContext,
    CompilerLimits,
    DatasetSnapshot,
    FieldSnapshot,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec
from app.models import Dataset, Relationship
from app.schemas.synthetic import SynthesisRequest


def legacy_request_to_spec(
    request: SynthesisRequest,
    datasets: Sequence[Dataset],
    relationships: Sequence[Relationship],
) -> GenerationSpec:
    """Translate legacy semantics without copying connection or sink secrets."""
    table_by_id = {table.dataset_id: table for table in request.tables}
    selected_ids = set(table_by_id)
    selected_relationships = (
        [
            relationship
            for relationship in relationships
            if relationship.source_id in selected_ids and relationship.target_id in selected_ids
        ]
        if request.preserve_relationships
        else []
    )
    return GenerationSpec.model_validate(
        {
            "schema_version": 1,
            "name": "legacy-relational-request",
            "mode": "relational_snapshot",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": [
                {
                    "dataset_id": dataset_id,
                    "table_name": table_by_id[dataset_id].table_name,
                    "output_rows": table_by_id[dataset_id].output_rows,
                    "ordinal": ordinal,
                }
                for ordinal, dataset in enumerate(datasets)
                if (dataset_id := cast(str, dataset.id))
            ],
            "relationship_policy": {
                "preserve": request.preserve_relationships,
                "cycle_strategy": "legacy_input_order",
            },
            "relationships": [
                {
                    "id": relationship.id,
                    "source_dataset_id": relationship.source_id,
                    "target_dataset_id": relationship.target_id,
                }
                for relationship in selected_relationships
            ],
            "outputs": [{"output_type": "parquet", "id": "download"}],
            "seed_policy": {"explicit_seed": request.seed},
            "privacy_policy_ref": "legacy-aggregate-profile",
        }
    )


def _column_pairs(relationship: Relationship) -> tuple[ColumnPairSnapshot, ...]:
    raw_pairs = cast(list[dict[str, object]], relationship.column_pairs or [])
    if not raw_pairs and relationship.source_column and relationship.target_column:
        raw_pairs = [
            {
                "source_column": relationship.source_column,
                "target_column": relationship.target_column,
                "role": "join_key",
            }
        ]
    return tuple(
        ColumnPairSnapshot(
            source_column=str(pair.get("source_column", "")),
            target_column=str(pair.get("target_column", "")),
            role=str(pair.get("role", "join_key")),
        )
        for pair in raw_pairs
    )


def legacy_compiler_context(
    datasets: Sequence[Dataset],
    relationships: Sequence[Relationship],
) -> CompilerContext:
    """Freeze just the canvas metadata needed by the pure compiler."""
    return CompilerContext(
        datasets=tuple(
            DatasetSnapshot(
                id=cast(str, dataset.id),
                name=cast(str, dataset.name),
                fields=tuple(
                    FieldSnapshot(
                        name=field.name,
                        data_type=field.data_type,
                        is_primary_key=bool(field.is_primary_key),
                    )
                    for field in sorted(dataset.fields, key=lambda item: (item.position, item.name))
                ),
            )
            for dataset in datasets
        ),
        relationships=tuple(
            RelationshipSnapshot(
                id=cast(str, relationship.id),
                source_dataset_id=cast(str, relationship.source_id),
                target_dataset_id=cast(str, relationship.target_id),
                column_pairs=_column_pairs(relationship),
            )
            for relationship in relationships
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )


def compile_legacy_request(
    request: SynthesisRequest,
    datasets: Sequence[Dataset],
    relationships: Sequence[Relationship],
    limits: CompilerLimits | None = None,
) -> CompilationResult:
    """Compile a legacy request without persistence or execution side effects."""
    specification = legacy_request_to_spec(request, datasets, relationships)
    return compile_spec(
        specification,
        legacy_compiler_context(datasets, relationships),
        limits,
    )
