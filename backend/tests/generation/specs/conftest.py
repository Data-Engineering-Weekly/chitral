from __future__ import annotations

from collections.abc import Callable

import pytest

from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompilerContext,
    DatasetSnapshot,
    FieldSnapshot,
    RelationshipSnapshot,
)
from app.generation.specs.domain import GenerationSpec


@pytest.fixture()
def compiler_context() -> CompilerContext:
    return CompilerContext(
        datasets=(
            DatasetSnapshot(
                id="customers",
                name="customers",
                fields=(
                    FieldSnapshot("customer_id", "INTEGER", True),
                    FieldSnapshot("created_at", "TIMESTAMP"),
                ),
            ),
            DatasetSnapshot(
                id="events",
                name="events",
                fields=(
                    FieldSnapshot("event_id", "INTEGER", True),
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("event_at", "TIMESTAMP"),
                    FieldSnapshot("event_type", "VARCHAR"),
                    FieldSnapshot("session_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=(
            RelationshipSnapshot(
                id="customer-events",
                source_dataset_id="customers",
                target_dataset_id="events",
                column_pairs=(ColumnPairSnapshot("customer_id", "customer_id"),),
            ),
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )


@pytest.fixture()
def relational_spec_factory() -> Callable[..., GenerationSpec]:
    def factory(**updates: object) -> GenerationSpec:
        payload: dict[str, object] = {
            "schema_version": 1,
            "name": "customer-events",
            "mode": "relational_snapshot",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": [
                {
                    "dataset_id": "customers",
                    "table_name": "customers",
                    "output_rows": 100,
                },
                {
                    "dataset_id": "events",
                    "table_name": "events",
                    "output_rows": 300,
                },
            ],
            "relationship_policy": {"preserve": True, "cycle_strategy": "reject"},
            "relationships": [
                {
                    "id": "customer-events",
                    "source_dataset_id": "customers",
                    "target_dataset_id": "events",
                }
            ],
            "outputs": [{"output_type": "parquet", "id": "download"}],
            "seed_policy": {"explicit_seed": 42},
            "privacy_policy_ref": "local-development",
        }
        payload.update(updates)
        return GenerationSpec.model_validate(payload)

    return factory


@pytest.fixture()
def journey_payload() -> dict[str, object]:
    actor = {
        "entity_dataset_id": "customers",
        "entity_key_columns": ["customer_id"],
        "event_key_columns": ["customer_id"],
    }
    return {
        "schema_version": 1,
        "name": "engagement-journey",
        "mode": "journey_scenario",
        "profile_ref": {"id": "canvas", "version": "current"},
        "datasets": [
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        "relationship_policy": {"preserve": True, "cycle_strategy": "reject"},
        "relationships": [
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        "event_definitions": [
            {
                "id": "impression",
                "dataset_id": "events",
                "name": "impression",
                "representation": "discriminator",
                "timestamp_column": "event_at",
                "actor": actor,
                "correlation_columns": ["session_id"],
                "discriminator": {"column": "event_type", "value": "impression"},
            },
            {
                "id": "click",
                "dataset_id": "events",
                "name": "click",
                "representation": "discriminator",
                "timestamp_column": "event_at",
                "actor": actor,
                "correlation_columns": ["session_id"],
                "discriminator": {"column": "event_type", "value": "click"},
            },
        ],
        "temporal_constraints": [
            {
                "id": "impression-before-click",
                "rule_type": "within",
                "anchor": {"kind": "event", "event_id": "impression"},
                "target": {"kind": "event", "event_id": "click"},
                "min_delay_ms": 0,
                "max_delay_ms": 86_400_000,
            }
        ],
        "transitions": [
            {
                "id": "impression-to-click",
                "from_event_id": "impression",
                "to_event_id": "click",
                "probability": "0.25",
                "delay_distribution": {
                    "distribution_type": "uniform",
                    "min_ms": 0,
                    "max_ms": 86_400_000,
                },
            }
        ],
        "outputs": [{"output_type": "parquet", "id": "download"}],
        "seed_policy": {"explicit_seed": 42},
        "privacy_policy_ref": "local-development",
    }
