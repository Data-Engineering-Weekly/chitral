from __future__ import annotations

import pytest

from app.core.config import settings
from tests.test_generation_specs_api import _create_draft
from tests.test_generation_specs_phase2_api import (
    _phase2_canvas,
    _specification,
)


@pytest.fixture()
def client(isolated_client, monkeypatch):
    monkeypatch.setattr(settings, "generation_specs_enabled", True)
    monkeypatch.setattr(settings, "generation_preview_enabled", True)
    return isolated_client


def _published_journey(client) -> str:
    identifiers = _phase2_canvas(client)
    specification = _specification(*identifiers)
    specification["mode"] = "journey_scenario"
    specification["seed_policy"] = {"explicit_seed": 42}
    specification["transitions"] = [
        {
            "id": "impression-to-click",
            "from_event_id": "impression",
            "to_event_id": "click",
            "probability": "0.4",
            "delay_distribution": {
                "distribution_type": "uniform",
                "min_ms": 0,
                "max_ms": 86_400_000,
            },
            "correlation_policy": {
                "actor": "inherit",
                "columns": [{"column": "session_id", "action": "inherit"}],
            },
        }
    ]
    created = client.post(
        "/api/generation-specs",
        json={"specification": specification},
    )
    assert created.status_code == 201
    spec_id = created.json()["spec_id"]
    published = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )
    assert published.status_code == 201, published.json()
    return spec_id


def test_published_journey_preview_contract_is_stable_and_frontend_ready(client) -> None:
    spec_id = _published_journey(client)
    endpoint = f"/api/generation-specs/{spec_id}/versions/1/preview"
    first = client.post(endpoint, json={"rows_per_table": 25})
    second = client.post(endpoint, json={"rows_per_table": 25})

    assert first.status_code == 200
    assert len(first.content) <= 10 * 1024 * 1024
    assert first.json() == second.json()
    payload = first.json()
    assert payload["schema_version"] == 1
    assert payload["rows_per_table_cap"] == 25
    assert payload["effective_seed"] == 42
    assert payload["tables"]
    assert all(len(table["sample_rows"]) <= 25 for table in payload["tables"])
    assert payload["timestamp_histograms"]
    assert payload["transitions"][0]["transition_id"] == "impression-to-click"
    assert payload["quality"]["report"]["schema_version"] == 1
    assert len(payload["quality"]["signature"]) == 64


def test_relational_preview_preserves_sample_foreign_keys_without_using_output(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    published = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )
    assert published.status_code == 201
    response = client.post(
        f"/api/generation-specs/{spec_id}/versions/1/preview",
        json={"rows_per_table": 10},
    )
    assert response.status_code == 200
    tables = {table["table_name"]: table for table in response.json()["tables"]}
    parent_ids = {row["customer_id"] for row in tables["customers"]["sample_rows"]}
    child_ids = {row["customer_id"] for row in tables["orders"]["sample_rows"]}
    assert child_ids <= parent_ids
    assert response.json()["transitions"] == []


def test_preview_request_cannot_select_outputs_and_caps_are_enforced(client, monkeypatch) -> None:
    spec_id = _published_journey(client)
    endpoint = f"/api/generation-specs/{spec_id}/versions/1/preview"

    unknown = client.post(endpoint, json={"rows_per_table": 10, "outputs": ["download"]})
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "REQUEST_VALIDATION_ERROR"

    hard_cap = client.post(endpoint, json={"rows_per_table": 501})
    assert hard_cap.status_code == 422

    monkeypatch.setattr(settings, "preview_maximum_rows_per_table", 20)
    configured_cap = client.post(endpoint, json={"rows_per_table": 21})
    assert configured_cap.status_code == 413
    assert configured_cap.json()["code"] == "PREVIEW_ROW_LIMIT_EXCEEDED"


def test_preview_route_is_hidden_independently(isolated_client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "generation_specs_enabled", True)
    monkeypatch.setattr(settings, "generation_preview_enabled", False)
    response = isolated_client.post(
        "/api/generation-specs/unknown/versions/1/preview",
        json={},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_preview_unknown_version_is_safe(client) -> None:
    response = client.post(
        "/api/generation-specs/unknown/versions/1/preview",
        json={},
    )
    assert response.status_code == 404
    assert response.json() == {
        "code": "GENERATION_SPEC_NOT_FOUND",
        "message": "Specification not found.",
        "path": "",
        "details": {},
    }


def test_openapi_preview_contract_is_closed_and_versioned(client) -> None:
    document = client.get("/openapi.json").json()
    path = "/api/generation-specs/{spec_id}/versions/{version}/preview"
    assert "post" in document["paths"][path]
    schemas = document["components"]["schemas"]
    assert schemas["GenerationPreviewRequest"]["additionalProperties"] is False
    assert schemas["GenerationPreviewResponse"]["additionalProperties"] is False
    assert schemas["QualityReport"]["additionalProperties"] is False
    assert schemas["QualityGateResult"]["additionalProperties"] is False
    assert {
        "tables",
        "timestamp_histograms",
        "transitions",
        "diagnostics",
        "quality",
    } <= set(schemas["GenerationPreviewResponse"]["properties"])
