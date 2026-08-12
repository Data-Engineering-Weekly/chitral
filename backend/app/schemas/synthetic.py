"""
Pydantic schemas for the synthetic data generation feature.
Re-exported via app/schemas/__init__.py.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Discriminator, Field, Tag, model_validator


class TableSynthesisConfig(BaseModel):
    """Per-table configuration for a synthesis job."""

    dataset_id: str  # Chitral Dataset UUID
    table_name: str  # table name
    output_rows: int | None = Field(
        default=None, ge=1
    )  # rows to generate; None = profiled rows × scale
    # Opt-in LLM template tier for specific JSON columns. Unlisted JSON
    # columns use the structural generator (no API cost).
    llm_json_columns: list[str] = Field(default_factory=list)


def _credential_discriminator(v: dict | BaseModel) -> str:
    """Return the discriminator tag for a polymorphic credentials payload.

    Pydantic calls this with either a raw dict (during deserialization) or a
    model instance (during validation) to decide which concrete credential
    type to instantiate.  Defaults to ``"snowflake"`` when the key is absent.
    """
    if isinstance(v, dict):
        return v.get("connector_type", "snowflake")
    return getattr(v, "connector_type", "snowflake")


ConnectorCredentials = Annotated[
    Annotated["SnowflakeCredentials", Tag("snowflake")]
    | Annotated["SQLiteCredentials", Tag("sqlite")]
    | Annotated["PostgresCredentials", Tag("postgres")]
    | Annotated["MySQLCredentials", Tag("mysql")]
    | Annotated["MongoDBCredentials", Tag("mongodb")],
    Discriminator(_credential_discriminator),
]


class SynthesisRequest(BaseModel):
    """Request body for POST /api/synthetic/generate.

    Authentication: exactly one of ``datasource_id`` (a saved data source —
    credentials and database/schema resolved server-side) or inline
    ``credentials`` (with explicit database/schema).
    """

    credentials: ConnectorCredentials | None = None
    datasource_id: str | None = None
    # Optional sink: a saved connection with role='sink' — generated tables
    # are materialized into it (same-named tables replaced) in addition to
    # the downloadable artifacts.
    sink_id: str | None = None
    database: str = ""  # required only with inline credentials
    schema_name: str = ""
    # Endpoint-specific admission is enforced after compilation and profiling.
    tables: list[TableSynthesisConfig] = Field(..., min_length=1, max_length=50)
    preserve_relationships: bool = True
    # scale multiplies FULL TABLE row counts (output_rows per table overrides)
    scale: float = Field(default=1.0, gt=0, le=10.0)
    # Single engine today; the field is the seam for future engines.
    engine: Literal["profile"] = "profile"
    seed: int | None = None  # reproducible runs; None = random, echoed in status

    @model_validator(mode="after")
    def _exactly_one_auth(self):
        if (self.credentials is None) == (self.datasource_id is None):
            raise ValueError(
                "Provide exactly one of 'credentials' or 'datasource_id'.",
            )
        if self.credentials is not None and (not self.database or not self.schema_name):
            raise ValueError(
                "'database' and 'schema_name' are required with inline credentials.",
            )
        return self


class SynthesisJobResponse(BaseModel):
    """Returned immediately from POST /api/synthetic/generate (HTTP 202)."""

    job_id: str
    status: str
    message: str


class SynthesisStatusResponse(BaseModel):
    """Returned by GET /api/synthetic/jobs/{job_id}."""

    job_id: str
    status: str  # pending | running | done | failed
    progress_message: str = ""
    # Stage id for UI step indicators:
    # profiling | fanout | generating | scoring | writing.
    progress_step: str | None = None
    quality_score: float | None = None  # 0–100; available when done
    diagnostic_warnings: list[str] = Field(default_factory=list)
    download_url: str | None = None  # available when done
    error: str | None = None  # available when failed
    engine: str | None = None  # "profile"
    engine_version: str | None = None  # sanitized engine compatibility version
    seed: int | None = None  # effective seed (reproducibility)
    sink_name: str | None = None  # set when the job writes to a sink
    spec_id: str | None = None
    spec_version: int | None = None
    publication_status: str = "unpublished"
    quality_results: list[dict[str, object]] = Field(default_factory=list)
    revision: int = 1
    stage_attempt: int = 0
    deadline_at: datetime | None = None
    updated_at: datetime | None = None


class SynthesisCancelResponse(BaseModel):
    """Cancellation acknowledgement for a pending or running job."""

    job_id: str
    status: str
    cancellation_requested: bool


class ExecutionEventResponse(BaseModel):
    """One privacy-safe state/stage transition in a durable execution trace."""

    sequence: int
    event_type: str
    from_status: str | None
    to_status: str
    stage: str | None
    stage_attempt: int
    occurred_at: datetime
    elapsed_since_prior_ms: int | None = None


class ExecutionMetricsResponse(BaseModel):
    """Aggregate operational counters with bounded dimensions."""

    statuses: dict[str, int]
    active_stages: dict[str, int]
    events: int


# Deferred import: SnowflakeCredentials and SQLiteCredentials are defined in
# connector.py which itself imports from this module.  Importing here (after
# all classes are defined) and calling model_rebuild() lets Pydantic resolve
# the forward references used in ConnectorCredentials without a circular
# import at module load time.
from app.schemas.connector import (  # noqa: E402
    MongoDBCredentials,
    MySQLCredentials,
    PostgresCredentials,
    SnowflakeCredentials,
    SQLiteCredentials,
)

SynthesisRequest.model_rebuild()
