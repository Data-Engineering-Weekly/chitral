"""
Pydantic schemas for the synthetic data generation feature.
Re-exported via app/schemas/__init__.py.
"""
from __future__ import annotations

from typing import Annotated, Union

from pydantic import BaseModel, Discriminator, Field, Tag


class TableSynthesisConfig(BaseModel):
    """Per-table configuration for a synthesis job."""
    dataset_id: str                                  # SynthLayer Dataset UUID
    table_name: str                                  # table name
    sample_rows: int = Field(default=10_000, ge=1)   # rows to fetch for training
    output_rows: int | None = Field(default=None, ge=1)  # rows to generate; None = match sample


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
    Union[
        Annotated["SnowflakeCredentials", Tag("snowflake")],
        Annotated["SQLiteCredentials", Tag("sqlite")],
    ],
    Discriminator(_credential_discriminator),
]


class SynthesisRequest(BaseModel):
    """Request body for POST /api/synthetic/generate."""
    credentials: ConnectorCredentials
    database: str
    schema_name: str
    tables: list[TableSynthesisConfig] = Field(..., min_length=1)
    preserve_relationships: bool = True
    scale: float = Field(default=1.0, gt=0, le=10.0)


class SynthesisJobResponse(BaseModel):
    """Returned immediately from POST /api/synthetic/generate (HTTP 202)."""
    job_id: str
    status: str
    message: str


class SynthesisStatusResponse(BaseModel):
    """Returned by GET /api/synthetic/jobs/{job_id}."""
    job_id: str
    status: str                              # pending | running | done | failed
    progress_message: str = ""
    quality_score: float | None = None       # 0–100; available when done
    diagnostic_warnings: list[str] = Field(default_factory=list)
    download_url: str | None = None          # available when done
    error: str | None = None                 # available when failed


# Deferred import: SnowflakeCredentials and SQLiteCredentials are defined in
# connector.py which itself imports from this module.  Importing here (after
# all classes are defined) and calling model_rebuild() lets Pydantic resolve
# the forward references used in ConnectorCredentials without a circular
# import at module load time.
from app.schemas.connector import SnowflakeCredentials, SQLiteCredentials  # noqa: E402, F811
SynthesisRequest.model_rebuild()
