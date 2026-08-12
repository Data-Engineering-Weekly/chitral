"""API request and response contracts for versioned generation specs."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.generation.quality_gates import QualityAttestation
from app.generation.specs.compiler import CompilationResult, GenerationPlan
from app.generation.specs.domain import GenerationSpec


class StrictApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerationSpecCreateRequest(StrictApiModel):
    specification: GenerationSpec

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "specification": {
                    "schema_version": 1,
                    "name": "customer-snapshot",
                    "mode": "relational_snapshot",
                    "profile_ref": {"id": "canvas", "version": "current"},
                    "datasets": [{"dataset_id": "dataset-id", "table_name": "customers"}],
                    "relationship_policy": {"preserve": True},
                    "privacy_policy_ref": "local-development",
                }
            }
        },
    )


class GenerationSpecUpdateRequest(StrictApiModel):
    expected_revision: int = Field(ge=1)
    specification: GenerationSpec


class GenerationSpecPublishRequest(StrictApiModel):
    expected_revision: int = Field(ge=1)


class GenerationSpecCloneRequest(StrictApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class GenerationSpecDraftResponse(StrictApiModel):
    spec_id: str
    name: str
    state: str
    draft_revision: int
    etag: str
    schema_version: int
    specification: GenerationSpec
    content_hash: str
    engine_version: str
    last_published_version: int | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class GenerationSpecSummaryResponse(StrictApiModel):
    spec_id: str
    name: str
    state: str
    draft_revision: int
    content_hash: str
    last_published_version: int | None = None
    updated_at: datetime

    @field_validator("updated_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class PaginatedGenerationSpecsResponse(StrictApiModel):
    items: list[GenerationSpecSummaryResponse]
    total: int
    offset: int
    limit: int


class GenerationSpecVersionResponse(StrictApiModel):
    spec_id: str
    version: int
    state: str
    name: str
    schema_version: int
    specification: GenerationSpec
    compilation: GenerationPlan
    content_hash: str
    engine_version: str
    audit_event_id: str
    created_at: datetime
    published_at: datetime

    @field_validator("created_at", "published_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class GenerationSpecValidationResponse(StrictApiModel):
    spec_id: str
    draft_revision: int
    content_hash: str
    compilation: CompilationResult


class GenerationSpecErrorResponse(StrictApiModel):
    code: str
    message: str
    path: str = ""
    details: dict[str, object] = Field(default_factory=dict)


class GenerationPreviewRequest(StrictApiModel):
    rows_per_table: int | None = Field(default=None, ge=1, le=500)


class GenerationExecutionRequest(StrictApiModel):
    """Execute one immutable published version against a saved source."""

    datasource_id: str = Field(min_length=1, max_length=255)
    output_id: str = Field(default="download", min_length=1, max_length=128)
    scale: float = Field(default=1.0, gt=0, le=10.0)
    seed: int | None = None


class PreviewProjection(StrictApiModel):
    estimated_rows: int | None
    estimated_anchor_rows: int | None
    estimated_anchor_bytes: int | None
    estimated_journey_rows: int | None
    physical_table_count: int


class PreviewHistogramBin(StrictApiModel):
    start_utc: datetime
    end_utc: datetime
    count: int = Field(ge=0)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def normalize_histogram_timestamp(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class PreviewTimestampHistogram(StrictApiModel):
    dataset_id: str
    timestamp_column: str
    bins: tuple[PreviewHistogramBin, ...]


class PreviewTable(StrictApiModel):
    dataset_id: str
    table_name: str
    projected_rows: int | None
    sample_rows: tuple[dict[str, str | int | float | bool | None], ...]


class PreviewTransitionSummary(StrictApiModel):
    transition_id: str
    eligible: int
    selected_predecessors: int
    emitted_successors: int
    selection_rate: float
    delay_quantiles_ms: dict[str, int] | None


class GenerationPreviewResponse(StrictApiModel):
    schema_version: int = 1
    spec_id: str
    version: int
    content_hash: str
    execution_id: str
    effective_seed: int
    rows_per_table_cap: int
    serialized_bytes: int
    projection: PreviewProjection
    tables: tuple[PreviewTable, ...]
    timestamp_histograms: tuple[PreviewTimestampHistogram, ...]
    transitions: tuple[PreviewTransitionSummary, ...]
    diagnostics: tuple[dict[str, str | int | float | bool | None], ...]
    quality: QualityAttestation
