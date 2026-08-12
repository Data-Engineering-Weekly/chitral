from __future__ import annotations

import pytest

from app.core.config import settings


@pytest.fixture()
def client(isolated_client, monkeypatch):
    monkeypatch.setattr(settings, "generation_specs_enabled", True)
    return isolated_client


def _dataset(client, name: str, fields: list[dict[str, object]]) -> str:
    response = client.post(
        "/api/datasets",
        json={"name": name, "type": "fact", "fields": fields},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _phase2_canvas(client, *, timestamp_type: str = "TIMESTAMP") -> tuple[str, str, str]:
    customers_id = _dataset(
        client,
        "customers",
        [
            {
                "name": "customer_id",
                "dataType": "INTEGER",
                "isPrimaryKey": True,
                "position": 0,
            }
        ],
    )
    events_id = _dataset(
        client,
        "events",
        [
            {
                "name": "event_id",
                "dataType": "INTEGER",
                "isPrimaryKey": True,
                "position": 0,
            },
            {"name": "customer_id", "dataType": "INTEGER", "position": 1},
            {"name": "occurred_at", "dataType": timestamp_type, "position": 2},
            {"name": "event_type", "dataType": "VARCHAR", "position": 3},
            {"name": "session_id", "dataType": "VARCHAR", "position": 4},
        ],
    )
    relationship_id = "customers-events"
    response = client.post(
        "/api/relationships",
        json={
            "id": relationship_id,
            "sourceId": customers_id,
            "targetId": events_id,
            "relationshipType": "one_to_many",
            "columnPairs": [
                {
                    "source_column": "customer_id",
                    "target_column": "customer_id",
                    "role": "join_key",
                }
            ],
        },
    )
    assert response.status_code == 201
    return customers_id, events_id, relationship_id


def _event(event_id: str, events_id: str, customers_id: str) -> dict[str, object]:
    return {
        "id": event_id,
        "dataset_id": events_id,
        "name": event_id,
        "representation": "discriminator",
        "timestamp_column": "occurred_at",
        "actor": {
            "entity_dataset_id": customers_id,
            "entity_key_columns": ["customer_id"],
            "event_key_columns": ["customer_id"],
        },
        "correlation_columns": ["session_id"],
        "discriminator": {"column": "event_type", "value": event_id},
        "occurrence": {"min_occurrences": 0, "max_occurrences": 3},
    }


def _specification(
    customers_id: str,
    events_id: str,
    relationship_id: str,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "name": "engagement-temporal-map",
        "mode": "temporal_dataset",
        "profile_ref": {"id": "canvas", "version": "current"},
        "datasets": [
            {"dataset_id": customers_id, "table_name": "customers"},
            {"dataset_id": events_id, "table_name": "events"},
        ],
        "relationships": [
            {
                "id": relationship_id,
                "source_dataset_id": customers_id,
                "target_dataset_id": events_id,
            }
        ],
        "event_definitions": [
            _event("impression", events_id, customers_id),
            _event("click", events_id, customers_id),
        ],
        "temporal_constraints": [
            {
                "id": "impression-before-click",
                "rule_type": "within",
                "anchor": {"kind": "event", "event_id": "impression"},
                "target": {"kind": "event", "event_id": "click"},
                "min_delay_ms": 0,
                "max_delay_ms": 86_400_000,
                "null_behavior": "reject",
            }
        ],
        "privacy_policy_ref": "local-development",
    }


def test_phase2_mapping_validates_publishes_and_leaves_relationship_unchanged(client) -> None:
    identifiers = _phase2_canvas(client)
    specification = _specification(*identifiers)
    before_relationships = client.get("/api/relationships").json()

    created = client.post("/api/generation-specs", json={"specification": specification})
    assert created.status_code == 201
    spec_id = created.json()["spec_id"]
    validation = client.post(f"/api/generation-specs/{spec_id}/validate")

    assert validation.status_code == 200
    compilation = validation.json()["compilation"]
    assert compilation["valid"] is True
    assert {
        item["edge_type"] for item in compilation["plan"]["dependency_view"]["relational_edges"]
    } == {"relational"}
    assert {
        item["edge_type"] for item in compilation["plan"]["dependency_view"]["temporal_edges"]
    } == {"temporal"}
    assert compilation["plan"]["events"][0]["actor_relationship_path"] == ["customers-events"]
    assert {item["code"] for item in compilation["diagnostics"]} == {
        "TIMESTAMP_PROFILE_FALLBACK_REQUIRED"
    }

    published = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )
    assert published.status_code == 201
    exact = client.get(f"/api/generation-specs/{spec_id}/versions/1")
    assert exact.status_code == 200
    assert exact.json()["compilation"] == published.json()["compilation"]
    assert client.get("/api/relationships").json() == before_relationships

    execution = client.post(
        f"/api/generation-specs/{spec_id}/versions/1/executions",
        json={},
    )
    assert execution.status_code == 404
    assert settings.temporal_generation_enabled is False


def test_invalid_timestamp_mapping_cannot_be_published(client) -> None:
    identifiers = _phase2_canvas(client, timestamp_type="VARCHAR")
    specification = _specification(*identifiers)
    created = client.post("/api/generation-specs", json={"specification": specification})
    assert created.status_code == 201

    published = client.post(
        f"/api/generation-specs/{created.json()['spec_id']}/publish",
        json={"expected_revision": 1},
    )

    assert published.status_code == 422
    assert published.json()["code"] == "SPEC_VALIDATION_FAILED"
    assert "INVALID_TIMESTAMP_TYPE" in {
        item["code"] for item in published.json()["details"]["diagnostics"]
    }


def test_openapi_exposes_read_only_phase2_dependency_contract(client) -> None:
    schemas = client.get("/openapi.json").json()["components"]["schemas"]

    assert {
        "relational_nodes",
        "relational_edges",
        "temporal_nodes",
        "temporal_edges",
        "temporal_order",
    } <= set(schemas["DependencyView"]["properties"])
    assert schemas["RelationalDependencyEdge"]["additionalProperties"] is False
    assert schemas["TemporalDependencyEdge"]["additionalProperties"] is False
    assert schemas["CompiledEventDefinition"]["additionalProperties"] is False
    assert schemas["CompiledTemporalConstraint"]["additionalProperties"] is False
