from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core import database
from app.core.config import settings
from app.models import AuditLog
from app.models.generation_spec import (
    GenerationSpecRecord,
    GenerationSpecVersion,
    PublishedVersionImmutableError,
)
from app.schemas.synthetic import SynthesisJobResponse
from app.services.generation_specs import GenerationSpecService


@pytest.fixture()
def client(isolated_client, monkeypatch):
    monkeypatch.setattr(settings, "generation_specs_enabled", True)
    return isolated_client


def _create_canvas(client) -> tuple[str, str, str]:
    customers_response = client.post(
        "/api/datasets",
        json={
            "name": "customers",
            "type": "dimension",
            "fields": [
                {
                    "name": "customer_id",
                    "dataType": "INTEGER",
                    "isPrimaryKey": True,
                    "position": 0,
                }
            ],
        },
    )
    orders_response = client.post(
        "/api/datasets",
        json={
            "name": "orders",
            "type": "fact",
            "fields": [
                {
                    "name": "order_id",
                    "dataType": "INTEGER",
                    "isPrimaryKey": True,
                    "position": 0,
                },
                {
                    "name": "customer_id",
                    "dataType": "INTEGER",
                    "position": 1,
                },
            ],
        },
    )
    assert customers_response.status_code == 201
    assert orders_response.status_code == 201
    customers_id = customers_response.json()["id"]
    orders_id = orders_response.json()["id"]
    relationship_response = client.post(
        "/api/relationships",
        json={
            "id": "customers-orders",
            "sourceId": customers_id,
            "targetId": orders_id,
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
    assert relationship_response.status_code == 201
    return customers_id, orders_id, relationship_response.json()["id"]


def _specification(customers_id: str, orders_id: str, relationship_id: str) -> dict:
    return {
        "schema_version": 1,
        "name": "customer-orders",
        "mode": "relational_snapshot",
        "profile_ref": {"id": "canvas", "version": "current"},
        "datasets": [
            {"dataset_id": customers_id, "table_name": "customers", "output_rows": 10},
            {"dataset_id": orders_id, "table_name": "orders", "output_rows": 20},
        ],
        "relationship_policy": {"preserve": True, "cycle_strategy": "reject"},
        "relationships": [
            {
                "id": relationship_id,
                "source_dataset_id": customers_id,
                "target_dataset_id": orders_id,
            }
        ],
        "outputs": [{"output_type": "parquet", "id": "download"}],
        "seed_policy": {"explicit_seed": 42},
        "privacy_policy_ref": "local-development",
    }


def _create_draft(client) -> tuple[dict, dict]:
    identifiers = _create_canvas(client)
    specification = _specification(*identifiers)
    response = client.post("/api/generation-specs", json={"specification": specification})
    assert response.status_code == 201
    return response.json(), specification


def test_routes_are_hidden_while_feature_is_disabled(isolated_client) -> None:
    response = isolated_client.get("/api/generation-specs")

    assert response.status_code == 404
    assert response.json() == {
        "code": "NOT_FOUND",
        "message": "Resource not found.",
        "path": "",
        "details": {},
    }


def test_complete_draft_validate_publish_read_clone_lifecycle(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]

    assert draft["draft_revision"] == 1
    assert draft["etag"].endswith('-1"')
    assert draft["created_at"].endswith("Z")
    listed = client.get("/api/generation-specs").json()
    assert listed["total"] == 1
    assert listed["items"][0]["spec_id"] == spec_id

    validation = client.post(f"/api/generation-specs/{spec_id}/validate")
    assert validation.status_code == 200
    assert validation.json()["compilation"]["valid"] is True

    publish = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )
    assert publish.status_code == 201
    published = publish.json()
    assert published["version"] == 1
    assert published["state"] == "published"
    assert published["specification"] == draft["specification"]
    assert published["compilation"]["spec_hash"] == published["content_hash"]
    assert published["compilation"]["relational_order"]
    assert published["published_at"].endswith("Z")

    exact = client.get(f"/api/generation-specs/{spec_id}/versions/1")
    assert exact.status_code == 200
    assert exact.json() == published
    assert client.put(f"/api/generation-specs/{spec_id}/versions/1", json={}).status_code == 405
    assert client.delete(f"/api/generation-specs/{spec_id}/versions/1").status_code == 405

    clone = client.post(
        f"/api/generation-specs/{spec_id}/versions/1/clone",
        json={"name": "customer-orders-copy"},
    )
    assert clone.status_code == 201
    assert clone.json()["spec_id"] != spec_id
    assert clone.json()["name"] == "customer-orders-copy"
    assert clone.json()["draft_revision"] == 1

    with database.SessionLocal() as session:
        actions = list(
            session.scalars(
                select(AuditLog.action)
                .where(AuditLog.entity_type == "generation_spec")
                .order_by(AuditLog.timestamp, AuditLog.id)
            )
        )
    assert actions == ["create_draft", "publish", "clone_version"]


def test_execute_uses_exact_published_plan(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    published = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": draft["draft_revision"]},
    )
    assert published.status_code == 201
    submit = AsyncMock(
        return_value=SynthesisJobResponse(job_id="job-1", status="pending", message="queued")
    )

    with patch("app.api.synthetic.submit_synthetic_data", submit):
        response = client.post(
            f"/api/generation-specs/{spec_id}/versions/1/execute",
            json={"datasource_id": "source-1", "output_id": "download"},
        )

    assert response.status_code == 202
    assert response.json()["job_id"] == "job-1"
    call = submit.await_args
    assert call.kwargs["spec_id"] == spec_id
    assert call.kwargs["spec_version"] == 1
    assert call.kwargs["generation_plan"].spec_hash == published.json()["content_hash"]
    assert call.args[0].datasource_id == "source-1"


def test_optimistic_revision_and_etag_conflicts_return_409(client) -> None:
    draft, specification = _create_draft(client)
    spec_id = draft["spec_id"]
    changed = {**specification, "name": "changed"}

    success = client.put(
        f"/api/generation-specs/{spec_id}/draft",
        headers={"If-Match": draft["etag"]},
        json={"expected_revision": 1, "specification": changed},
    )
    assert success.status_code == 200
    assert success.json()["draft_revision"] == 2

    stale_revision = client.put(
        f"/api/generation-specs/{spec_id}/draft",
        json={"expected_revision": 1, "specification": specification},
    )
    assert stale_revision.status_code == 409
    assert stale_revision.json()["code"] == "DRAFT_REVISION_CONFLICT"
    assert stale_revision.json()["details"]["current_revision"] == 2

    stale_etag = client.put(
        f"/api/generation-specs/{spec_id}/draft",
        headers={"If-Match": draft["etag"]},
        json={"expected_revision": 2, "specification": specification},
    )
    assert stale_etag.status_code == 409
    assert stale_etag.json()["code"] == "DRAFT_ETAG_CONFLICT"


def test_create_and_clone_accept_idempotency_keys(client) -> None:
    identifiers = _create_canvas(client)
    specification = _specification(*identifiers)
    headers = {"Idempotency-Key": "create-customer-orders"}

    first = client.post(
        "/api/generation-specs",
        headers=headers,
        json={"specification": specification},
    )
    replay = client.post(
        "/api/generation-specs",
        headers=headers,
        json={"specification": specification},
    )
    conflict = client.post(
        "/api/generation-specs",
        headers=headers,
        json={"specification": {**specification, "name": "different"}},
    )

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.json()["spec_id"] == first.json()["spec_id"]
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    spec_id = first.json()["spec_id"]
    assert (
        client.post(
            f"/api/generation-specs/{spec_id}/publish",
            json={"expected_revision": 1},
        ).status_code
        == 201
    )
    clone_path = f"/api/generation-specs/{spec_id}/versions/1/clone"
    clone_headers = {"Idempotency-Key": "clone-customer-orders"}
    clone = client.post(clone_path, headers=clone_headers, json={"name": "clone"})
    clone_replay = client.post(clone_path, headers=clone_headers, json={"name": "clone"})
    assert clone.status_code == 201
    assert clone_replay.status_code == 201
    assert clone_replay.json()["spec_id"] == clone.json()["spec_id"]

    with database.SessionLocal() as session:
        count = session.scalar(select(func.count()).select_from(GenerationSpecRecord))
    assert count == 2


def test_not_found_validation_and_payload_errors_are_safe(client, monkeypatch) -> None:
    missing = client.get("/api/generation-specs/missing/draft")
    assert missing.status_code == 404
    assert missing.json()["code"] == "GENERATION_SPEC_NOT_FOUND"
    assert "Traceback" not in missing.text

    unknown_spec = {
        "schema_version": 1,
        "name": "missing-dataset",
        "mode": "relational_snapshot",
        "profile_ref": {"id": "canvas", "version": "current"},
        "datasets": [{"dataset_id": "missing", "table_name": "missing"}],
        "privacy_policy_ref": "local-development",
    }
    created = client.post("/api/generation-specs", json={"specification": unknown_spec})
    assert created.status_code == 201
    invalid = client.post(
        f"/api/generation-specs/{created.json()['spec_id']}/publish",
        json={"expected_revision": 1},
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "SPEC_VALIDATION_FAILED"
    assert invalid.json()["details"]["diagnostics"][0]["code"] == "DATASET_NOT_FOUND"

    extra = client.post(
        "/api/generation-specs",
        json={"specification": {**unknown_spec, "unexpected": "rejected"}},
    )
    assert extra.status_code == 422
    assert extra.json()["code"] == "REQUEST_VALIDATION_ERROR"

    monkeypatch.setattr(settings, "generation_spec_max_payload_bytes", 10)
    oversized = client.post("/api/generation-specs", json={"specification": unknown_spec})
    assert oversized.status_code == 413
    assert oversized.json()["code"] == "SPEC_PAYLOAD_TOO_LARGE"


def test_duplicate_publish_is_a_conflict(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    first = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )
    second = client.post(
        f"/api/generation-specs/{spec_id}/publish",
        json={"expected_revision": 1},
    )

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["code"] == "PUBLISHED_VERSION_CONFLICT"


def test_published_version_is_immutable_at_orm_boundary(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    assert (
        client.post(
            f"/api/generation-specs/{spec_id}/publish",
            json={"expected_revision": 1},
        ).status_code
        == 201
    )

    with database.SessionLocal() as session:
        version = session.scalar(
            select(GenerationSpecVersion).where(GenerationSpecVersion.spec_id == spec_id)
        )
        assert version is not None
        version.name = "forbidden"
        with pytest.raises(PublishedVersionImmutableError):
            session.commit()
        session.rollback()

        version = session.scalar(
            select(GenerationSpecVersion).where(GenerationSpecVersion.spec_id == spec_id)
        )
        assert version is not None
        session.delete(version)
        with pytest.raises(PublishedVersionImmutableError):
            session.commit()


def test_database_enforces_unique_version_and_content_hash(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    assert (
        client.post(
            f"/api/generation-specs/{spec_id}/publish",
            json={"expected_revision": 1},
        ).status_code
        == 201
    )

    with database.SessionLocal() as session:
        original = session.scalar(
            select(GenerationSpecVersion).where(GenerationSpecVersion.spec_id == spec_id)
        )
        assert original is not None
        duplicate_version = GenerationSpecVersion(
            spec_id=spec_id,
            version=1,
            state="published",
            name=original.name,
            schema_version=original.schema_version,
            normalized_payload=original.normalized_payload,
            compiled_plan=original.compiled_plan,
            content_hash="0" * 64,
            engine_version=original.engine_version,
            audit_event_id=original.audit_event_id,
        )
        session.add(duplicate_version)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        duplicate_content = GenerationSpecVersion(
            spec_id=spec_id,
            version=2,
            state="published",
            name=original.name,
            schema_version=original.schema_version,
            normalized_payload=original.normalized_payload,
            compiled_plan=original.compiled_plan,
            content_hash=original.content_hash,
            engine_version=original.engine_version,
            audit_event_id=original.audit_event_id,
        )
        session.add(duplicate_content)
        with pytest.raises(IntegrityError):
            session.commit()


def test_clone_audit_failure_rolls_back_the_new_draft(client) -> None:
    draft, _ = _create_draft(client)
    spec_id = draft["spec_id"]
    assert (
        client.post(
            f"/api/generation-specs/{spec_id}/publish",
            json={"expected_revision": 1},
        ).status_code
        == 201
    )

    with database.SessionLocal() as session:
        service = GenerationSpecService(session)
        with (
            patch.object(service, "_audit", side_effect=RuntimeError("audit unavailable")),
            pytest.raises(RuntimeError, match="audit unavailable"),
        ):
            service.clone_version(spec_id, 1, name="rolled-back-clone")
        count = session.scalar(select(func.count()).select_from(GenerationSpecRecord))
        assert count == 1


def test_openapi_contract_is_strict_and_documents_lifecycle(client) -> None:
    schema = client.get("/openapi.json").json()

    for path in (
        "/api/generation-specs",
        "/api/generation-specs/{spec_id}/draft",
        "/api/generation-specs/{spec_id}/validate",
        "/api/generation-specs/{spec_id}/publish",
        "/api/generation-specs/{spec_id}/versions/{version}",
        "/api/generation-specs/{spec_id}/versions/{version}/clone",
    ):
        assert path in schema["paths"]
    for component in ("GenerationSpec-Input", "GenerationSpec-Output"):
        assert schema["components"]["schemas"][component]["additionalProperties"] is False
    assert (
        schema["components"]["schemas"]["GenerationSpecCreateRequest"]["additionalProperties"]
        is False
    )
