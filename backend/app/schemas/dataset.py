from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FieldSchema(BaseModel):
    """Schema for dataset field validation"""

    name: str = Field(..., min_length=1, max_length=100, description="Field name")
    data_type: str = Field(..., alias="dataType", description="SQL data type")
    is_primary_key: bool = Field(default=False, alias="isPrimaryKey")
    ai_synonyms: list[str] = Field(default_factory=list, alias="aiSynonyms")
    position: int = Field(default=0, ge=0)

    @field_validator("ai_synonyms", mode="before")
    @classmethod
    def ensure_list(cls, v):
        """Convert None to empty list"""
        return v if v is not None else []

    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True,
        json_schema_extra={
            "example": {
                "name": "user_id",
                "dataType": "UUID",
                "isPrimaryKey": True,
                "aiSynonyms": ["customer_id", "uid"],
            }
        },
    )


class OrderingRule(BaseModel):
    """Intra-table ordering constraint: lower <= higher on every row."""

    lower: str = Field(..., min_length=1)
    higher: str = Field(..., min_length=1)

    @field_validator("higher")
    @classmethod
    def distinct_columns(cls, v, info):
        """Handle distinct columns.

        Args:
            v: Any.
            info: Any.
        """
        if info.data.get("lower") == v:
            raise ValueError("ordering rule columns must differ")
        return v


class SynthesisConfigSchema(BaseModel):
    """Per-dataset fidelity configuration for the profile engine.

    Columns are referenced by name and re-validated against the dataset's
    current fields when a synthesis job runs (field renames can leave
    dangling references — those are dropped with a job warning).
    """

    discriminator_column: str | None = None
    ordering_rules: list[OrderingRule] = Field(default_factory=list)
    composite_unique_keys: list[list[str]] = Field(default_factory=list)

    @field_validator("composite_unique_keys")
    @classmethod
    def groups_need_two_distinct_columns(cls, v):
        """Handle groups need two distinct columns.

        Args:
            v: Any.
        """
        for group in v:
            distinct = {c for c in group if c.strip()}
            if len(distinct) < 2:
                raise ValueError(
                    "each composite unique key needs at least 2 distinct columns",
                )
        return v


class DatasetCreate(BaseModel):
    """Schema for creating a new dataset"""

    name: str = Field(..., min_length=1, max_length=200, description="Dataset name")
    type: str = Field(..., pattern="^(dimension|fact|view)$", description="Dataset type")
    description: str | None = Field(None, max_length=1000)
    owner: str | None = Field(None, max_length=100)
    ai_instructions: str | None = Field(None, alias="aiInstructions", max_length=2000)
    ai_synonyms: list[str] = Field(default_factory=list, alias="aiSynonyms")
    fields: list[FieldSchema] = Field(default_factory=list)
    position_x: float = Field(default=0, alias="positionX")
    position_y: float = Field(default=0, alias="positionY")
    synthesis_config: SynthesisConfigSchema | None = Field(
        None,
        alias="synthesisConfig",
    )
    # Set by saved-source import paths; leave unset/null for ad-hoc creates.
    datasource_id: str | None = Field(None, alias="datasourceId")

    @field_validator("ai_synonyms")
    @classmethod
    def validate_synonyms(cls, v):
        """Ensure synonyms are unique and non-empty"""
        if v:
            return list(set(s.strip() for s in v if s.strip()))
        return []

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "name": "dim_users",
                "type": "dimension",
                "description": "User dimension table",
                "owner": "data-team",
                "aiInstructions": "Use for user-level analysis",
                "aiSynonyms": ["customers", "users"],
                "fields": [{"name": "user_id", "dataType": "UUID", "isPrimaryKey": True}],
            }
        },
    )


class DatasetUpdate(BaseModel):
    """Schema for updating an existing dataset"""

    name: str | None = Field(None, min_length=1, max_length=200)
    type: str | None = Field(None, pattern="^(dimension|fact|view)$")
    description: str | None = Field(None, max_length=1000)
    owner: str | None = Field(None, max_length=100)
    ai_instructions: str | None = Field(None, alias="aiInstructions", max_length=2000)
    ai_synonyms: list[str] | None = Field(None, alias="aiSynonyms")
    fields: list[FieldSchema] | None = None
    position_x: float | None = Field(None, alias="positionX")
    position_y: float | None = Field(None, alias="positionY")
    synthesis_config: SynthesisConfigSchema | None = Field(
        None,
        alias="synthesisConfig",
    )

    model_config = ConfigDict(populate_by_name=True)


class DatasetResponse(BaseModel):
    """Schema for dataset API responses"""

    id: str
    name: str
    type: str
    description: str | None
    owner: str | None
    ai_instructions: str | None
    ai_synonyms: list[str]
    fields: list[FieldSchema]
    position_x: float
    position_y: float
    synthesis_config: SynthesisConfigSchema | None = None
    datasource_id: str | None = None
    datasource_name: str | None = None
    datasource_connector_type: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("ai_synonyms", mode="before")
    @classmethod
    def ensure_list(cls, v):
        """Convert None to empty list"""
        return v if v is not None else []

    model_config = ConfigDict(from_attributes=True)


class LineageStats(BaseModel):
    """Statistics for lineage graph"""

    upstream_count: int
    downstream_count: int
    total_nodes: int


class LineageResponse(BaseModel):
    """Response for dataset lineage"""

    focus_node: DatasetResponse
    nodes: list[dict]  # Mix of datasets and metrics
    edges: list[dict]
    stats: LineageStats


class PaginatedDatasetsResponse(BaseModel):
    """Paginated response for datasets"""

    items: list[DatasetResponse]
    total: int
    skip: int
    limit: int
