"""Unit tests for the server-owned Iceberg REST destination and atomic endpoint."""

from __future__ import annotations

from typing import cast

import pytest
import requests
from pyiceberg.catalog.rest import CommitTableRequest, RestCatalog, TableIdentifier

from app.generation.output.iceberg_rest import (
    IcebergCatalogCommitError,
    IcebergRestDestination,
    PyIcebergRestCatalogClient,
)


def _destination(**updates: object) -> IcebergRestDestination:
    values: dict[str, object] = {
        "destination_id": "test_iceberg",
        "catalog_name": "test_rest",
        "catalog_uri": "https://catalog.example.test/iceberg",
        "warehouse": "s3://synthetic-test/warehouse",
        "allowed_namespaces": ("synthetic_test",),
        "aws_region": "us-east-1",
    }
    values.update(updates)
    return IcebergRestDestination.model_validate(values)


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _Session:
    def __init__(self, status_code: int = 204, failure: Exception | None = None) -> None:
        self.headers = {"X-Existing": "value"}
        self.status_code = status_code
        self.failure = failure
        self.calls: list[tuple[str, dict[str, object]]] = []

    def post(self, url: str, **kwargs: object) -> _Response:
        self.calls.append((url, kwargs))
        if self.failure is not None:
            raise self.failure
        return _Response(self.status_code)


class _Catalog:
    def __init__(self, session: _Session) -> None:
        self._session = session

    @staticmethod
    def url(endpoint: str) -> str:
        return f"https://catalog.example.test/iceberg/v1/prefix/{endpoint}"


def _client(session: _Session) -> PyIcebergRestCatalogClient:
    return PyIcebergRestCatalogClient(
        _destination(),
        catalog=cast(RestCatalog, _Catalog(session)),
    )


def _request() -> CommitTableRequest:
    return CommitTableRequest(
        identifier=TableIdentifier(namespace=("synthetic_test",), name="events"),
    )


def test_destination_is_allowlisted_non_secret_and_uses_default_aws_identity() -> None:
    destination = _destination()
    properties = destination.catalog_properties()

    assert destination.allows_namespace("synthetic_test") is True
    assert destination.allows_namespace("other") is False
    assert properties["rest.sigv4-enabled"] == "true"
    assert properties["s3.region"] == "us-east-1"
    assert not any("access-key" in key or "secret" in key or "token" in key for key in properties)
    assert "s3://synthetic-test/warehouse" not in destination.model_dump_json(exclude={"warehouse"})


@pytest.mark.parametrize(
    "updates",
    [
        {"catalog_uri": "http://catalog.example.test"},
        {"catalog_uri": "https://user:password@catalog.example.test"},
        {"catalog_uri": "https://catalog.example.test?token=secret"},
        {"s3_endpoint": "http://minio.example.test"},
        {"allowed_namespaces": ("invalid-name",)},
    ],
)
def test_destination_rejects_unsafe_endpoints_and_namespaces(updates: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _destination(**updates)


def test_local_insecure_endpoints_require_explicit_test_only_opt_in() -> None:
    destination = _destination(
        catalog_uri="http://127.0.0.1:8181",
        s3_endpoint="http://localhost:9000",
        allow_insecure_localhost=True,
        auth_mode="none",
    )
    assert destination.catalog_properties()["s3.endpoint"] == "http://localhost:9000"
    assert "rest.sigv4-enabled" not in destination.catalog_properties()


def test_atomic_create_is_disabled_unless_capability_evidence_is_registered() -> None:
    destination = _destination()
    assert destination.atomic_create_enabled is False
    assert destination.atomic_create_capability_ref is None

    with pytest.raises(ValueError, match="requires a non-secret"):
        _destination(atomic_create_enabled=True)
    with pytest.raises(ValueError, match="requires atomic create to be enabled"):
        _destination(atomic_create_capability_ref="catalog/version/evidence")

    enabled = _destination(
        atomic_create_enabled=True,
        atomic_create_capability_ref="catalog/version/evidence",
    )
    assert enabled.atomic_create_enabled is True


def test_atomic_commit_uses_one_rest_call_and_deterministic_idempotency_header() -> None:
    session = _Session()
    client = _client(session)

    client.commit_bundle((_request(),), idempotency_key="manifest-123")

    assert len(session.calls) == 1
    url, kwargs = session.calls[0]
    assert url.endswith("/transactions/commit")
    assert kwargs["headers"] == {
        "X-Existing": "value",
        "Idempotency-Key": "manifest-123",
    }
    assert kwargs["json"] == {
        "table-changes": [
            {
                "identifier": {"namespace": ["synthetic_test"], "name": "events"},
                "requirements": [],
                "updates": [],
            }
        ]
    }


@pytest.mark.parametrize(
    ("status_code", "kind"),
    [
        (409, "conflict"),
        (401, "permission"),
        (403, "permission"),
        (404, "unsupported"),
        (406, "unsupported"),
        (400, "invalid"),
        (500, "unknown"),
        (503, "unknown"),
    ],
)
def test_atomic_commit_classifies_catalog_failures_without_response_body(
    status_code: int,
    kind: str,
) -> None:
    with pytest.raises(IcebergCatalogCommitError) as error:
        _client(_Session(status_code)).commit_bundle(
            (_request(),),
            idempotency_key="manifest-123",
        )
    assert error.value.kind == kind
    assert "catalog.example.test" not in str(error.value)


def test_transport_failure_is_ambiguous_and_requires_reconciliation() -> None:
    with pytest.raises(IcebergCatalogCommitError) as error:
        _client(_Session(failure=requests.ConnectionError("credential-canary"))).commit_bundle(
            (_request(),),
            idempotency_key="manifest-123",
        )
    assert error.value.kind == "unknown"
    assert "credential-canary" not in str(error.value)
