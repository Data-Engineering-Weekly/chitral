from __future__ import annotations

import json
import resource
import sys
from time import perf_counter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompilerContext,
    CompilerLimits,
    DatasetSnapshot,
    FieldSnapshot,
    GenerationPlan,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec


def _codes(result) -> set[str]:
    return {item.code for item in result.diagnostics}


def _event(
    event_id: str,
    dataset_id: str,
    *,
    timestamp_column: str = "occurred_at",
    actor_dataset_id: str = "customers",
    actor_keys: list[str] | None = None,
    event_keys: list[str] | None = None,
    correlation_columns: list[str] | None = None,
    discriminator: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "id": event_id,
        "dataset_id": dataset_id,
        "name": event_id,
        "representation": "discriminator" if discriminator else "table",
        "timestamp_column": timestamp_column,
        "actor": {
            "entity_dataset_id": actor_dataset_id,
            "entity_key_columns": actor_keys or ["customer_id"],
            "event_key_columns": event_keys or ["customer_id"],
        },
        "correlation_columns": correlation_columns or ["campaign_id"],
        "discriminator": discriminator,
        "occurrence": {"min_occurrences": 0, "max_occurrences": 5},
    }


def _temporal_spec(
    *,
    datasets: list[dict[str, object]],
    relationships: list[dict[str, object]],
    events: list[dict[str, object]],
    rules: list[dict[str, object]],
) -> GenerationSpec:
    return GenerationSpec.model_validate(
        {
            "schema_version": 1,
            "name": "phase-2-temporal-mapping",
            "mode": "temporal_dataset",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": datasets,
            "relationships": relationships,
            "event_definitions": events,
            "temporal_constraints": rules,
            "privacy_policy_ref": "local-development",
        }
    )


@pytest.fixture()
def table_per_event_context() -> CompilerContext:
    timestamp = FieldSnapshot("occurred_at", "TIMESTAMP_TZ", temporal_profile_available=True)
    campaign = FieldSnapshot("campaign_id", "VARCHAR")
    customer_key = FieldSnapshot("customer_id", "INTEGER")
    datasets = [
        DatasetSnapshot("customers", "customers", (customer_key,)),
        DatasetSnapshot(
            "impressions",
            "impressions",
            (FieldSnapshot("impression_id", "INTEGER", True), customer_key, timestamp, campaign),
        ),
        DatasetSnapshot(
            "clicks",
            "clicks",
            (FieldSnapshot("click_id", "INTEGER", True), customer_key, timestamp, campaign),
        ),
        DatasetSnapshot(
            "conversions",
            "conversions",
            (FieldSnapshot("conversion_id", "INTEGER", True), customer_key, timestamp, campaign),
        ),
    ]
    relationships = tuple(
        RelationshipSnapshot(
            id=f"customers-{target}",
            source_dataset_id="customers",
            target_dataset_id=target,
            column_pairs=(ColumnPairSnapshot("customer_id", "customer_id"),),
        )
        for target in ("impressions", "clicks", "conversions")
    )
    return CompilerContext(
        datasets=tuple(datasets),
        relationships=relationships,
        profile_refs=frozenset({("canvas", "current")}),
    )


def test_table_per_event_compiles_separate_dependency_views(table_per_event_context) -> None:
    datasets = [
        {"dataset_id": item.id, "table_name": item.name}
        for item in table_per_event_context.datasets
    ]
    relationships = [
        {
            "id": item.id,
            "source_dataset_id": item.source_dataset_id,
            "target_dataset_id": item.target_dataset_id,
        }
        for item in table_per_event_context.relationships
    ]
    events = [_event(name, name) for name in ("impressions", "clicks", "conversions")]
    rules = [
        {
            "id": "impression-before-click",
            "rule_type": "within",
            "anchor": {"kind": "event", "event_id": "impressions"},
            "target": {"kind": "event", "event_id": "clicks"},
            "min_delay_ms": 0,
            "max_delay_ms": 86_400_000,
            "null_behavior": "reject",
        },
        {
            "id": "click-before-conversion",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "clicks"},
            "target": {"kind": "event", "event_id": "conversions"},
            "min_delay_ms": 1,
            "null_behavior": "skip_when_anchor_null",
        },
    ]

    result = compile_spec(
        _temporal_spec(
            datasets=datasets,
            relationships=relationships,
            events=events,
            rules=rules,
        ),
        table_per_event_context,
    )

    assert result.valid is True
    assert result.plan is not None
    view = result.plan.dependency_view
    assert len(view.relational_edges) == 3
    assert all(item.edge_type == "relational" for item in view.relational_edges)
    assert len(view.temporal_edges) == 2
    assert all(item.edge_type == "temporal" for item in view.temporal_edges)
    assert view.temporal_order.index("event:impressions") < view.temporal_order.index(
        "event:clicks"
    )
    assert result.plan.events[0].actor_relationship_path
    assert result.plan.temporal_constraints[1].null_behavior in {
        "reject",
        "skip_when_anchor_null",
    }


def test_discriminator_events_do_not_duplicate_the_physical_dataset(compiler_context) -> None:
    events = [
        _event(
            name,
            "events",
            timestamp_column="event_at",
            correlation_columns=["session_id"],
            discriminator={"column": "event_type", "value": name},
        )
        for name in ("impression", "click", "conversion")
    ]
    rules = [
        {
            "id": "impression-click",
            "rule_type": "same_or_after",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
        }
    ]
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=events,
        rules=rules,
    )

    result = compile_spec(specification, compiler_context)

    assert result.valid is True
    assert result.plan is not None
    assert len(result.plan.datasets) == 2
    assert len(result.plan.events) == 3
    assert {item.dataset_id for item in result.plan.events} == {"events"}


def test_compound_actor_mapping_must_match_relationship_join_keys() -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "customers",
                "customers",
                (
                    FieldSnapshot("tenant_id", "INTEGER"),
                    FieldSnapshot("customer_id", "INTEGER"),
                ),
            ),
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("tenant_id", "INTEGER"),
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=(
            RelationshipSnapshot(
                "customer-events",
                "customers",
                "events",
                (
                    ColumnPairSnapshot("tenant_id", "tenant_id"),
                    ColumnPairSnapshot("customer_id", "customer_id"),
                ),
            ),
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )
    base_event = _event(
        "event",
        "events",
        actor_keys=["tenant_id", "customer_id"],
        event_keys=["tenant_id", "customer_id"],
    )
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=[base_event],
        rules=[],
    )
    assert compile_spec(specification, context).valid is True

    broken_payload = specification.model_dump(mode="json")
    broken_payload["event_definitions"][0]["actor"]["event_key_columns"].reverse()
    broken = compile_spec(GenerationSpec.model_validate(broken_payload), context)
    assert "ACTOR_KEY_MAPPING_MISMATCH" in _codes(broken)


def test_unique_multi_hop_actor_path_is_resolved() -> None:
    dataset_ids = ["customers", "accounts", "events"]
    context = CompilerContext(
        datasets=tuple(
            DatasetSnapshot(
                item,
                item,
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            )
            for item in dataset_ids
        ),
        relationships=(
            RelationshipSnapshot(
                "customers-accounts",
                "customers",
                "accounts",
                (ColumnPairSnapshot("customer_id", "customer_id"),),
            ),
            RelationshipSnapshot(
                "accounts-events",
                "accounts",
                "events",
                (ColumnPairSnapshot("customer_id", "customer_id"),),
            ),
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": item, "table_name": item} for item in dataset_ids],
        relationships=[
            {
                "id": "customers-accounts",
                "source_dataset_id": "customers",
                "target_dataset_id": "accounts",
            },
            {
                "id": "accounts-events",
                "source_dataset_id": "accounts",
                "target_dataset_id": "events",
            },
        ],
        events=[_event("event", "events")],
        rules=[],
    )

    result = compile_spec(specification, context)

    assert result.valid is True
    assert result.plan is not None
    assert result.plan.events[0].actor_relationship_path == (
        "customers-accounts",
        "accounts-events",
    )


@pytest.mark.parametrize(
    ("relationships", "expected_code"),
    [
        ([], "ACTOR_RELATIONAL_PATH_MISSING"),
        (
            [
                ("customers-a", "customers", "a"),
                ("a-events", "a", "events"),
                ("customers-b", "customers", "b"),
                ("b-events", "b", "events"),
            ],
            "ACTOR_RELATIONAL_PATH_AMBIGUOUS",
        ),
    ],
)
def test_missing_and_ambiguous_actor_paths(relationships, expected_code) -> None:
    dataset_ids = ["customers", "a", "b", "events"]
    context = CompilerContext(
        datasets=tuple(
            DatasetSnapshot(
                item,
                item,
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            )
            for item in dataset_ids
        ),
        relationships=tuple(
            RelationshipSnapshot(
                rel_id,
                source,
                target,
                (ColumnPairSnapshot("customer_id", "customer_id"),),
            )
            for rel_id, source, target in relationships
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": item, "table_name": item} for item in dataset_ids],
        relationships=[
            {"id": rel_id, "source_dataset_id": source, "target_dataset_id": target}
            for rel_id, source, target in relationships
        ],
        events=[_event("event", "events")],
        rules=[],
    )

    assert expected_code in _codes(compile_spec(specification, context))


@pytest.mark.parametrize(
    "timestamp_type",
    ["DATE", "TIMESTAMP", "DATETIME", "TIMESTAMP_NTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ"],
)
def test_normalized_timestamp_types_are_accepted(timestamp_type) -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", timestamp_type, temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[_event("event", "events", actor_dataset_id="events")],
        rules=[],
    )
    result = compile_spec(specification, context)
    assert result.valid is True
    assert result.plan is not None
    expected = "date_midnight_utc" if timestamp_type == "DATE" else "instant_utc"
    assert result.plan.events[0].timestamp_semantics == expected


def test_entity_field_timestamp_anchor_is_resolved_and_typed() -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "customers",
                "customers",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("created_at", "DATE", temporal_profile_available=True),
                ),
            ),
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=(
            RelationshipSnapshot(
                "customer-events",
                "customers",
                "events",
                (ColumnPairSnapshot("customer_id", "customer_id"),),
            ),
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=[_event("event", "events")],
        rules=[
            {
                "id": "customer-before-event",
                "rule_type": "same_or_after",
                "anchor": {
                    "kind": "field",
                    "dataset_id": "customers",
                    "column": "created_at",
                },
                "target": {"kind": "event", "event_id": "event"},
            }
        ],
    )

    result = compile_spec(specification, context)
    assert result.valid is True
    assert result.plan is not None
    assert "field:customers:created_at" in result.plan.dependency_view.temporal_nodes
    compiled_rule = result.plan.temporal_constraints[0]
    assert compiled_rule.anchor_timestamp_semantics == "date_midnight_utc"
    assert compiled_rule.target_timestamp_semantics == "instant_utc"
    assert result.plan.temporal_state.strategy == "sqlite_spill"
    assert result.plan.temporal_state.estimated_anchor_bytes is None

    invalid_payload = specification.model_dump(mode="json")
    invalid_payload["temporal_constraints"][0]["anchor"]["column"] = "customer_id"
    invalid = compile_spec(GenerationSpec.model_validate(invalid_payload), context)
    assert "INVALID_TIMESTAMP_TYPE" in _codes(invalid)

    bounded_payload = specification.model_dump(mode="json")
    bounded_payload["datasets"][0]["output_rows"] = 10
    bounded_payload["datasets"][1]["output_rows"] = 20
    bounded = compile_spec(
        GenerationSpec.model_validate(bounded_payload),
        context,
        CompilerLimits(temporal_anchor_memory_limit_bytes=1),
    )
    assert bounded.plan is not None
    assert bounded.plan.temporal_state.estimated_anchor_rows == 10
    assert bounded.plan.temporal_state.estimated_anchor_bytes == 560
    assert bounded.plan.temporal_state.strategy == "sqlite_spill"


def test_invalid_timestamp_discriminator_and_correlation_types_are_rejected() -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "VARCHAR"),
                    FieldSnapshot("campaign_id", "JSON"),
                    FieldSnapshot("event_type", "INTEGER"),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    event = _event(
        "event",
        "events",
        actor_dataset_id="events",
        discriminator={"column": "event_type", "value": "not-an-integer"},
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[event],
        rules=[],
    )

    codes = _codes(compile_spec(specification, context))

    assert {
        "INVALID_TIMESTAMP_TYPE",
        "DISCRIMINATOR_VALUE_TYPE_MISMATCH",
        "INVALID_CORRELATION_TYPE",
    } <= codes


@pytest.mark.parametrize(
    ("discriminator_type", "value"),
    [
        ("VARCHAR", "click"),
        ("INTEGER", 7),
        ("FLOAT", 7.5),
        ("BOOLEAN", True),
    ],
)
def test_discriminator_values_match_normalized_scalar_types(discriminator_type, value) -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                    FieldSnapshot("event_type", discriminator_type),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[
            _event(
                "event",
                "events",
                actor_dataset_id="events",
                discriminator={"column": "event_type", "value": value},
            )
        ],
        rules=[],
    )

    assert compile_spec(specification, context).valid is True


def test_timestamp_profile_warning_is_non_blocking() -> None:
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP"),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[_event("event", "events", actor_dataset_id="events")],
        rules=[],
    )
    result = compile_spec(specification, context)
    assert result.valid is True
    assert "TIMESTAMP_PROFILE_FALLBACK_REQUIRED" in _codes(result)


def test_phase1_generation_plan_payload_remains_readable(
    relational_spec_factory,
    compiler_context,
) -> None:
    result = compile_spec(relational_spec_factory(), compiler_context)
    assert result.plan is not None
    phase1_payload = result.plan.model_dump(mode="json")
    phase1_payload.pop("events")
    phase1_payload.pop("temporal_constraints")
    phase1_payload.pop("dependency_view")

    restored = GenerationPlan.model_validate(phase1_payload)

    assert restored.events == ()
    assert restored.temporal_constraints == ()
    assert restored.dependency_view.temporal_edges == ()


def test_temporal_cycles_are_rejected_separately_from_relational_edges(compiler_context) -> None:
    events = [
        _event(
            name,
            "events",
            timestamp_column="event_at",
            correlation_columns=["session_id"],
            discriminator={"column": "event_type", "value": name},
        )
        for name in ("a", "b")
    ]
    rules = [
        {
            "id": "a-b",
            "rule_type": "same_or_after",
            "anchor": {"kind": "event", "event_id": "a"},
            "target": {"kind": "event", "event_id": "b"},
        },
        {
            "id": "b-a",
            "rule_type": "same_or_after",
            "anchor": {"kind": "event", "event_id": "b"},
            "target": {"kind": "event", "event_id": "a"},
        },
    ]
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=events,
        rules=rules,
    )

    result = compile_spec(specification, compiler_context)

    assert "TEMPORAL_CYCLE_UNSUPPORTED" in _codes(result)
    assert "RELATIONAL_CYCLE_UNSUPPORTED" not in _codes(result)


def test_propagated_multi_path_constraints_detect_empty_intersection(compiler_context) -> None:
    events = [
        _event(
            name,
            "events",
            timestamp_column="event_at",
            correlation_columns=["session_id"],
            discriminator={"column": "event_type", "value": name},
        )
        for name in ("a", "b", "c")
    ]
    rules = [
        {
            "id": "a-b",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "a"},
            "target": {"kind": "event", "event_id": "b"},
            "min_delay_ms": 10,
        },
        {
            "id": "b-c",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "b"},
            "target": {"kind": "event", "event_id": "c"},
            "min_delay_ms": 10,
        },
        {
            "id": "a-c",
            "rule_type": "not_after",
            "anchor": {"kind": "event", "event_id": "a"},
            "target": {"kind": "event", "event_id": "c"},
            "max_delay_ms": 15,
        },
    ]
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=events,
        rules=rules,
    )

    assert "TEMPORAL_CONSTRAINT_CONTRADICTION" in _codes(
        compile_spec(specification, compiler_context)
    )


def test_long_chain_cannot_exceed_configured_horizon(compiler_context) -> None:
    events = [
        _event(
            name,
            "events",
            timestamp_column="event_at",
            correlation_columns=["session_id"],
            discriminator={"column": "event_type", "value": name},
        )
        for name in ("a", "b", "c")
    ]
    rules = [
        {
            "id": "a-b",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "a"},
            "target": {"kind": "event", "event_id": "b"},
            "min_delay_ms": 10,
        },
        {
            "id": "b-c",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "b"},
            "target": {"kind": "event", "event_id": "c"},
            "min_delay_ms": 10,
        },
    ]
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": "customers", "table_name": "customers"},
            {"dataset_id": "events", "table_name": "events"},
        ],
        relationships=[
            {
                "id": "customer-events",
                "source_dataset_id": "customers",
                "target_dataset_id": "events",
            }
        ],
        events=events,
        rules=rules,
    )

    result = compile_spec(
        specification,
        compiler_context,
        CompilerLimits(max_duration_ms=15),
    )

    assert "TEMPORAL_CONSTRAINT_CONTRADICTION" in _codes(result)


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


@given(st.integers(min_value=2, max_value=15), st.data())
def test_random_temporal_dags_compile_deterministically(node_count, data) -> None:
    event_ids = [f"event-{index:02d}" for index in range(node_count)]
    possible_edges = [
        (source, target) for source in range(node_count) for target in range(source + 1, node_count)
    ]
    edges = sorted(
        data.draw(
            st.sets(
                st.sampled_from(possible_edges),
                max_size=min(len(possible_edges), 40),
            )
        )
    )
    rule_types = data.draw(
        st.lists(
            st.sampled_from(["not_before", "not_after", "within", "same_or_after"]),
            min_size=len(edges),
            max_size=len(edges),
        )
    )
    null_behaviors = data.draw(
        st.lists(
            st.sampled_from(["reject", "propagate_null", "skip_when_anchor_null"]),
            min_size=len(edges),
            max_size=len(edges),
        )
    )
    rules: list[dict[str, object]] = []
    for index, (source, target) in enumerate(edges):
        rule_type = rule_types[index]
        rule: dict[str, object] = {
            "id": f"edge-{source}-{target}",
            "rule_type": rule_type,
            "anchor": {"kind": "event", "event_id": event_ids[source]},
            "target": {"kind": "event", "event_id": event_ids[target]},
            "null_behavior": null_behaviors[index],
        }
        if rule_type == "not_before":
            rule["min_delay_ms"] = 0
        elif rule_type == "not_after":
            rule["max_delay_ms"] = 315_360_000_000
        elif rule_type == "within":
            rule.update({"min_delay_ms": 0, "max_delay_ms": 315_360_000_000})
        rules.append(rule)

    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                    FieldSnapshot("event_type", "VARCHAR"),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[
            _event(
                event_id,
                "events",
                actor_dataset_id="events",
                discriminator={"column": "event_type", "value": event_id},
            )
            for event_id in event_ids
        ],
        rules=rules,
    )

    first = compile_spec(specification, context)
    second = compile_spec(specification, context)

    assert first.valid is True
    assert first == second
    assert first.plan is not None
    positions = {
        node_id: index for index, node_id in enumerate(first.plan.dependency_view.temporal_order)
    }
    assert all(
        positions[f"event:{event_ids[source]}"] < positions[f"event:{event_ids[target]}"]
        for source, target in edges
    )


@pytest.mark.slow
@pytest.mark.benchmark
def test_maximum_temporal_dependency_fixture_records_budget() -> None:
    event_ids = [f"event-{index:02d}" for index in range(50)]
    possible_edges = [
        (source, target)
        for source in range(len(event_ids))
        for target in range(source + 1, len(event_ids))
    ][:200]
    context = CompilerContext(
        datasets=(
            DatasetSnapshot(
                "events",
                "events",
                (
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("occurred_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                    FieldSnapshot("event_type", "VARCHAR"),
                ),
            ),
        ),
        relationships=(),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[{"dataset_id": "events", "table_name": "events"}],
        relationships=[],
        events=[
            _event(
                event_id,
                "events",
                actor_dataset_id="events",
                discriminator={"column": "event_type", "value": event_id},
            )
            for event_id in event_ids
        ],
        rules=[
            {
                "id": f"edge-{source}-{target}",
                "rule_type": "same_or_after",
                "anchor": {"kind": "event", "event_id": event_ids[source]},
                "target": {"kind": "event", "event_id": event_ids[target]},
            }
            for source, target in possible_edges
        ],
    )

    iterations = 20
    started = perf_counter()
    results = [compile_spec(specification, context) for _ in range(iterations)]
    elapsed = perf_counter() - started
    metrics = {
        "elapsed_seconds": round(elapsed, 6),
        "events": len(event_ids),
        "iterations": iterations,
        "peak_rss_bytes": _peak_rss_bytes(),
        "temporal_edges": len(possible_edges),
        "validations_per_second": round(iterations / elapsed, 2),
    }
    print(json.dumps(metrics, sort_keys=True))

    assert all(item.valid for item in results)
    assert elapsed < 5.0
