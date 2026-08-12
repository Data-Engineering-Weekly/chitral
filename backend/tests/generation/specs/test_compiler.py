from __future__ import annotations

from copy import deepcopy

from hypothesis import given
from hypothesis import strategies as st

from app.generation.specs.compiler import (
    CompilerContext,
    CompilerLimits,
    DatasetSnapshot,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec


def _codes(result) -> list[str]:
    return [item.code for item in result.diagnostics]


def test_relational_spec_compiles_to_frozen_plan(
    relational_spec_factory,
    compiler_context,
) -> None:
    result = compile_spec(relational_spec_factory(), compiler_context)
    assert result.valid
    assert result.plan is not None
    assert result.plan.relational_order == ("customers", "events")
    assert result.plan.estimated_rows == 400


def test_missing_profile_dataset_relationship_and_fields_have_stable_errors(
    relational_spec_factory,
    compiler_context,
) -> None:
    broken = relational_spec_factory(
        profile_ref={"id": "missing", "version": "v1"},
        datasets=[
            {"dataset_id": "missing", "table_name": "missing"},
            {"dataset_id": "events", "table_name": "events"},
        ],
    )
    result = compile_spec(broken, compiler_context)
    assert not result.valid
    assert {"PROFILE_NOT_FOUND", "DATASET_NOT_FOUND", "RELATIONSHIP_OUTSIDE_SELECTION"} <= set(
        _codes(result)
    )
    assert list(result.diagnostics) == sorted(
        result.diagnostics,
        key=lambda item: (item.path, item.code, item.severity.value, item.message),
    )


def test_missing_relationship_column_is_reported(relational_spec_factory, compiler_context) -> None:
    bad_context = CompilerContext(
        datasets=compiler_context.datasets,
        relationships=(
            compiler_context.relationships[0].__class__(
                id="customer-events",
                source_dataset_id="customers",
                target_dataset_id="events",
                column_pairs=(
                    compiler_context.relationships[0]
                    .column_pairs[0]
                    .__class__("missing", "customer_id"),
                ),
            ),
        ),
        profile_refs=compiler_context.profile_refs,
    )
    result = compile_spec(relational_spec_factory(), bad_context)
    assert "FIELD_NOT_FOUND" in _codes(result)


def test_temporal_contradiction_is_deterministic(journey_payload, compiler_context) -> None:
    payload = deepcopy(journey_payload)
    payload["temporal_constraints"] = [
        {
            "id": "lower",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
            "min_delay_ms": 10,
        },
        {
            "id": "upper",
            "rule_type": "not_after",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
            "max_delay_ms": 5,
        },
    ]
    result = compile_spec(GenerationSpec.model_validate(payload), compiler_context)
    assert "TEMPORAL_CONSTRAINT_CONTRADICTION" in _codes(result)


def test_journey_cycle_and_exclusive_probability_overflow(
    journey_payload,
    compiler_context,
) -> None:
    payload = deepcopy(journey_payload)
    first = payload["transitions"][0]
    first.update({"selection": "exclusive", "group_id": "branch", "probability": "0.6"})
    second_branch = deepcopy(first)
    second_branch.update({"id": "impression-to-click-alt", "probability": "0.6"})
    reverse = deepcopy(first)
    reverse.update(
        {
            "id": "click-to-impression",
            "from_event_id": "click",
            "to_event_id": "impression",
            "probability": "0.6",
            "selection": "independent",
            "group_id": None,
        }
    )
    payload["transitions"] = [first, second_branch, reverse]
    result = compile_spec(GenerationSpec.model_validate(payload), compiler_context)
    assert {"JOURNEY_CYCLE_UNSUPPORTED", "EXCLUSIVE_PROBABILITY_OVERFLOW"} <= set(_codes(result))


def test_self_transition_requires_explicit_bound(journey_payload, compiler_context) -> None:
    payload = deepcopy(journey_payload)
    payload["transitions"][0].update({"from_event_id": "impression", "to_event_id": "impression"})
    result = compile_spec(GenerationSpec.model_validate(payload), compiler_context)
    assert "UNBOUNDED_SELF_TRANSITION" in _codes(result)


def test_configurable_payload_collection_string_graph_and_duration_limits(
    journey_payload,
    compiler_context,
) -> None:
    specification = GenerationSpec.model_validate(journey_payload)
    limits = CompilerLimits(
        max_payload_bytes=100,
        max_string_length=5,
        max_datasets=1,
        max_relationships=0,
        max_event_definitions=1,
        max_temporal_constraints=0,
        max_transitions=0,
        max_outputs=0,
        max_graph_nodes=1,
        max_graph_edges=0,
        max_duration_ms=1,
        max_occurrences=0,
    )
    codes = set(_codes(compile_spec(specification, compiler_context, limits)))
    assert {
        "SPEC_PAYLOAD_TOO_LARGE",
        "STRING_LIMIT_EXCEEDED",
        "COLLECTION_LIMIT_EXCEEDED",
        "GRAPH_NODE_LIMIT_EXCEEDED",
        "GRAPH_EDGE_LIMIT_EXCEEDED",
        "DURATION_LIMIT_EXCEEDED",
        "OCCURRENCE_LIMIT_EXCEEDED",
    } <= codes


@given(st.integers(min_value=1, max_value=15), st.data())
def test_randomized_dags_compile_in_stable_topological_order(node_count, data) -> None:
    node_ids = [f"node-{index:02d}" for index in range(node_count)]
    possible_edges = [
        (source, target) for source in range(node_count) for target in range(source + 1, node_count)
    ]
    edges = (
        data.draw(
            st.sets(
                st.sampled_from(possible_edges),
                max_size=min(len(possible_edges), 50),
            )
        )
        if possible_edges
        else set()
    )
    relationship_payloads = [
        {
            "id": f"edge-{source}-{target}",
            "source_dataset_id": node_ids[source],
            "target_dataset_id": node_ids[target],
        }
        for source, target in sorted(edges)
    ]
    specification = GenerationSpec.model_validate(
        {
            "schema_version": 1,
            "name": "property-dag",
            "mode": "relational_snapshot",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": [{"dataset_id": node_id, "table_name": node_id} for node_id in node_ids],
            "relationships": relationship_payloads,
            "privacy_policy_ref": "local-development",
        }
    )
    context = CompilerContext(
        datasets=tuple(DatasetSnapshot(node_id, node_id, ()) for node_id in node_ids),
        relationships=tuple(
            RelationshipSnapshot(
                id=f"edge-{source}-{target}",
                source_dataset_id=node_ids[source],
                target_dataset_id=node_ids[target],
                column_pairs=(),
            )
            for source, target in sorted(edges)
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )

    result = compile_spec(specification, context)

    assert result.valid is True
    assert result.plan is not None
    positions = {node_id: index for index, node_id in enumerate(result.plan.relational_order)}
    assert all(
        positions[node_ids[source]] < positions[node_ids[target]] for source, target in edges
    )


@given(st.integers(min_value=2, max_value=20))
def test_randomized_relational_cycles_are_rejected(node_count) -> None:
    node_ids = [f"cycle-{index:02d}" for index in range(node_count)]
    edges = [(index, index + 1) for index in range(node_count - 1)] + [(node_count - 1, 0)]
    specification = GenerationSpec.model_validate(
        {
            "schema_version": 1,
            "name": "property-cycle",
            "mode": "relational_snapshot",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": [{"dataset_id": node_id, "table_name": node_id} for node_id in node_ids],
            "relationships": [
                {
                    "id": f"edge-{source}-{target}",
                    "source_dataset_id": node_ids[source],
                    "target_dataset_id": node_ids[target],
                }
                for source, target in edges
            ],
            "privacy_policy_ref": "local-development",
        }
    )
    context = CompilerContext(
        datasets=tuple(DatasetSnapshot(node_id, node_id, ()) for node_id in node_ids),
        relationships=tuple(
            RelationshipSnapshot(
                id=f"edge-{source}-{target}",
                source_dataset_id=node_ids[source],
                target_dataset_id=node_ids[target],
                column_pairs=(),
            )
            for source, target in edges
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )

    result = compile_spec(specification, context)

    assert "RELATIONAL_CYCLE_UNSUPPORTED" in _codes(result)
