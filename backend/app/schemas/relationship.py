from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ColumnPairSchema(BaseModel):
    """A single column mapping between source and target tables."""

    source_column: str
    target_column: str
    role: str = Field(
        default="join_key",
        pattern="^(join_key|constraint)$",
        description='"join_key" → foreign key sampling; "constraint" → co-match from the sampled parent row',
    )


class RelationshipCreate(BaseModel):
    """Schema for creating a new relationship (manual or connector-inferred)."""

    id: str | None = None
    source_id: str = Field(..., alias="sourceId")
    target_id: str = Field(..., alias="targetId")
    source_handle: str | None = Field(None, alias="sourceHandle")
    target_handle: str | None = Field(None, alias="targetHandle")
    relationship_type: str | None = Field(
        None,
        alias="relationshipType",
        pattern="^(one_to_one|one_to_many|many_to_many)?$",
    )

    # Structured column pairs (preferred over legacy source_column/target_column)
    column_pairs: list[ColumnPairSchema] = Field(
        default_factory=list,
        alias="columnPairs",
    )

    # Connector-inferred fields (optional — NULL for manually drawn edges)
    confidence: float | None = None
    is_inferred: bool = False
    connector_source: str | None = None  # 'snowflake', 'bigquery', etc.
    source_column: str | None = None  # legacy: column on source table
    target_column: str | None = None  # legacy: column on target table

    # Profile engine: share fan-out hotness with sibling relationships
    correlated_fanout: bool = Field(default=False, alias="correlatedFanout")

    # Profile engine: PARENT column conditioning child distributions
    conditioning_column: str | None = Field(None, alias="conditioningColumn")

    model_config = ConfigDict(populate_by_name=True)


class RelationshipUpdate(BaseModel):
    """Schema for PATCH /relationships/{id} (partial update)."""

    relationship_type: str | None = Field(
        None,
        alias="relationshipType",
        pattern="^(one_to_one|one_to_many|many_to_many)?$",
    )
    column_pairs: list[ColumnPairSchema] | None = Field(
        None,
        alias="columnPairs",
    )
    correlated_fanout: bool | None = Field(None, alias="correlatedFanout")
    conditioning_column: str | None = Field(None, alias="conditioningColumn")

    model_config = ConfigDict(populate_by_name=True)


class RelationshipResponse(BaseModel):
    """Schema for relationship API responses."""

    id: str
    source_id: str
    target_id: str
    source_handle: str | None
    target_handle: str | None
    relationship_type: str | None
    column_pairs: list[ColumnPairSchema] = Field(default_factory=list)
    confidence: float | None
    is_inferred: bool
    connector_source: str | None
    source_column: str | None
    target_column: str | None
    correlated_fanout: bool = False
    conditioning_column: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ErrorResponse(BaseModel):
    """Schema for error responses"""

    detail: str
    status_code: int


class SuccessResponse(BaseModel):
    """Schema for success responses"""

    message: str
    data: dict | None = None
