"""Pinned PyIceberg REST integration and atomic multi-table commit client."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol, cast
from urllib.parse import urlsplit

import pyarrow as pa
import requests
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyiceberg.catalog.rest import CommitTableRequest, RestCatalog
from pyiceberg.partitioning import PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import CreateTableTransaction, Table

from app.generation.output.planning import DESTINATION_IDENTIFIER, validate_namespace
from app.generation.output.types import OutputAdapterError

_COMMIT_TRANSACTION_ENDPOINT = "transactions/commit"
_IDEMPOTENCY_HEADER = "Idempotency-Key"


class IcebergRestDestination(BaseModel):
    """Server-owned, non-secret destination policy.

    Credentials are intentionally absent. Production resolves the REST SigV4
    and S3 credentials through the workload's standard AWS provider chain.
    """

    destination_id: str
    catalog_name: str
    catalog_uri: str
    warehouse: str
    allowed_namespaces: tuple[str, ...]
    auth_mode: Literal["sigv4", "none"] = "sigv4"
    aws_region: str = Field(min_length=1, max_length=64)
    rest_signing_name: str = Field(default="execute-api", min_length=1, max_length=64)
    s3_endpoint: str | None = None
    allow_insecure_localhost: bool = False
    atomic_create_enabled: bool = False
    atomic_create_capability_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/#-]{0,255}$",
    )
    request_timeout_seconds: float = Field(default=30.0, gt=0, le=300)

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def validate_policy(self) -> IcebergRestDestination:
        if not DESTINATION_IDENTIFIER.fullmatch(self.destination_id):
            raise ValueError("destination_id is invalid")
        if not DESTINATION_IDENTIFIER.fullmatch(self.catalog_name):
            raise ValueError("catalog_name is invalid")
        if not self.allowed_namespaces:
            raise ValueError("at least one allowed namespace is required")
        for namespace in self.allowed_namespaces:
            try:
                validate_namespace(namespace)
            except OutputAdapterError as exc:
                raise ValueError("allowed namespace is invalid") from exc
        self._validate_endpoint(self.catalog_uri, "catalog_uri")
        if self.s3_endpoint is not None:
            self._validate_endpoint(self.s3_endpoint, "s3_endpoint")
        if not self.warehouse.strip() or any(ord(char) < 32 for char in self.warehouse):
            raise ValueError("warehouse is invalid")
        if self.atomic_create_enabled and self.atomic_create_capability_ref is None:
            raise ValueError(
                "atomic create requires a non-secret catalog capability evidence reference"
            )
        if not self.atomic_create_enabled and self.atomic_create_capability_ref is not None:
            raise ValueError(
                "atomic create capability evidence requires atomic create to be enabled"
            )
        return self

    def allows_namespace(self, namespace: str) -> bool:
        requested = validate_namespace(namespace)
        return any(requested == validate_namespace(allowed) for allowed in self.allowed_namespaces)

    def catalog_properties(self) -> dict[str, str]:
        properties = {
            "uri": self.catalog_uri,
            "warehouse": self.warehouse,
            "py-io-impl": "pyiceberg.io.pyarrow.PyArrowFileIO",
            "s3.region": self.aws_region,
        }
        if self.auth_mode == "sigv4":
            properties.update(
                {
                    "rest.sigv4-enabled": "true",
                    "rest.signing-name": self.rest_signing_name,
                    "rest.signing-region": self.aws_region,
                }
            )
        if self.s3_endpoint is not None:
            properties.update(
                {
                    "s3.endpoint": self.s3_endpoint,
                    "s3.force-virtual-addressing": "false",
                }
            )
        return properties

    def _validate_endpoint(self, value: str, field_name: str) -> None:
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(f"{field_name} cannot contain credentials, query, or fragment")
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme == "https" and parsed.hostname:
            return
        if self.allow_insecure_localhost and local and parsed.scheme == "http" and parsed.hostname:
            return
        raise ValueError(f"{field_name} must use HTTPS")


class IcebergCatalogCommitError(RuntimeError):
    """Sanitized REST/catalog failure classified for adapter recovery."""

    def __init__(
        self,
        kind: Literal["conflict", "permission", "unsupported", "invalid", "unknown"],
    ) -> None:
        super().__init__(f"Iceberg catalog commit failed: {kind}")
        self.kind = kind


class AtomicIcebergCatalog(Protocol):
    """Narrow catalog boundary used by the output adapter and test fixture."""

    def namespace_exists(self, namespace: tuple[str, ...]) -> bool: ...

    def table_exists(self, identifier: tuple[str, ...]) -> bool: ...

    def create_table_transaction(
        self,
        identifier: tuple[str, ...],
        schema: pa.Schema | Schema,
        partition_spec: PartitionSpec,
        properties: Mapping[str, str],
    ) -> CreateTableTransaction: ...

    def load_table(self, identifier: tuple[str, ...]) -> Table: ...

    def commit_bundle(
        self,
        requests_: tuple[CommitTableRequest, ...],
        *,
        idempotency_key: str,
    ) -> None: ...


class PyIcebergRestCatalogClient:
    """PyIceberg 0.11 REST catalog with the spec's multi-table endpoint."""

    def __init__(
        self,
        destination: IcebergRestDestination,
        *,
        catalog: RestCatalog | None = None,
    ) -> None:
        self._destination = destination
        self._catalog = catalog or RestCatalog(
            destination.catalog_name,
            **destination.catalog_properties(),
        )

    def namespace_exists(self, namespace: tuple[str, ...]) -> bool:
        return bool(self._catalog.namespace_exists(namespace))

    def table_exists(self, identifier: tuple[str, ...]) -> bool:
        return bool(self._catalog.table_exists(identifier))

    def create_table_transaction(
        self,
        identifier: tuple[str, ...],
        schema: pa.Schema | Schema,
        partition_spec: PartitionSpec,
        properties: Mapping[str, str],
    ) -> CreateTableTransaction:
        return cast(
            CreateTableTransaction,
            self._catalog.create_table_transaction(
                identifier=identifier,
                schema=schema,
                partition_spec=partition_spec,
                properties=dict(properties),
            ),
        )

    def load_table(self, identifier: tuple[str, ...]) -> Table:
        return cast(Table, self._catalog.load_table(identifier))

    def commit_bundle(
        self,
        requests_: tuple[CommitTableRequest, ...],
        *,
        idempotency_key: str,
    ) -> None:
        if not requests_:
            raise ValueError("at least one table change is required")
        payload = {
            "table-changes": [
                request.model_dump(mode="json", by_alias=True, exclude_none=True)
                for request in requests_
            ]
        }
        # PyIceberg 0.11 has no public multi-table method; this pinned vendor
        # adapter deliberately reuses its configured/authenticated session.
        headers = dict(self._catalog._session.headers)
        headers[_IDEMPOTENCY_HEADER] = idempotency_key
        try:
            response = self._catalog._session.post(
                self._catalog.url(_COMMIT_TRANSACTION_ENDPOINT),
                json=payload,
                headers=headers,
                timeout=self._destination.request_timeout_seconds,
            )
        except requests.RequestException as exc:
            raise IcebergCatalogCommitError("unknown") from exc
        if response.status_code == 204:
            return
        if response.status_code == 409:
            raise IcebergCatalogCommitError("conflict")
        if response.status_code in {401, 403}:
            raise IcebergCatalogCommitError("permission")
        if response.status_code in {404, 405, 406}:
            raise IcebergCatalogCommitError("unsupported")
        if response.status_code == 400:
            raise IcebergCatalogCommitError("invalid")
        raise IcebergCatalogCommitError("unknown")

    def close(self) -> None:
        self._catalog.close()
