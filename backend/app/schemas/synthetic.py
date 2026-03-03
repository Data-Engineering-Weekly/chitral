"""
Pydantic schemas for the synthetic data generation feature.
Re-exported via app/schemas/__init__.py.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class TableSynthesisConfig(BaseModel):
    """Per-table configuration for a synthesis job."""
    dataset_id: str                                  # SynthLayer Dataset UUID
    table_name: str                                  # Snowflake table name
    sample_rows: int = Field(default=10_000, ge=1)   # rows to fetch for training
    output_rows: int | None = Field(default=None, ge=1)  # rows to generate; None = match sample


class SynthesisRequest(BaseModel):
    """Request body for POST /api/synthetic/generate."""
    # Re-uses SnowflakeCredentials from connector schemas — imported lazily
    # to avoid circular imports; type annotation uses string literal
    credentials: "SnowflakeCredentials"  # type: ignore[name-defined]  # noqa: F821
    database: str
    schema_name: str
    tables: list[TableSynthesisConfig] = Field(..., min_length=1)
    preserve_relationships: bool = True  # use HMASynthesizer; False = per-table GaussianCopulaSynthesizer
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


# Resolve forward reference for SynthesisRequest.credentials
from app.schemas.connector import SnowflakeCredentials  # noqa: E402
SynthesisRequest.model_rebuild()
