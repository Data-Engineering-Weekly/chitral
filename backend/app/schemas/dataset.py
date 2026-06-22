from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional
from datetime import datetime


class FieldSchema(BaseModel):
    """Schema for dataset field validation"""
    name: str = Field(..., min_length=1, max_length=100, description="Field name")
    data_type: str = Field(..., alias="dataType", description="SQL data type")
    is_primary_key: bool = Field(default=False, alias="isPrimaryKey")
    ai_synonyms: List[str] = Field(default_factory=list, alias="aiSynonyms")
    position: int = Field(default=0, ge=0)

    @field_validator('ai_synonyms', mode='before')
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

    @field_validator('higher')
    @classmethod
    def distinct_columns(cls, v, info):
        if info.data.get('lower') == v:
            raise ValueError("ordering rule columns must differ")
        return v


class SynthesisConfigSchema(BaseModel):
    """Per-dataset fidelity configuration for the profile engine.

    Columns are referenced by name and re-validated against the dataset's
    current fields when a synthesis job runs (field renames can leave
    dangling references — those are dropped with a job warning).
    """
    discriminator_column: Optional[str] = None
    ordering_rules: List[OrderingRule] = Field(default_factory=list)
    composite_unique_keys: List[List[str]] = Field(default_factory=list)

    @field_validator('composite_unique_keys')
    @classmethod
    def groups_need_two_distinct_columns(cls, v):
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
    description: Optional[str] = Field(None, max_length=1000)
    owner: Optional[str] = Field(None, max_length=100)
    ai_instructions: Optional[str] = Field(None, alias="aiInstructions", max_length=2000)
    ai_synonyms: List[str] = Field(default_factory=list, alias="aiSynonyms")
    fields: List[FieldSchema] = Field(default_factory=list)
    position_x: float = Field(default=0, alias="positionX")
    position_y: float = Field(default=0, alias="positionY")
    synthesis_config: Optional[SynthesisConfigSchema] = Field(
        None, alias="synthesisConfig",
    )

    @field_validator('ai_synonyms')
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
                "fields": [
                    {"name": "user_id", "dataType": "UUID", "isPrimaryKey": True}
                ],
            }
        },
    )


class DatasetUpdate(BaseModel):
    """Schema for updating an existing dataset"""
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    type: Optional[str] = Field(None, pattern="^(dimension|fact|view)$")
    description: Optional[str] = Field(None, max_length=1000)
    owner: Optional[str] = Field(None, max_length=100)
    ai_instructions: Optional[str] = Field(None, alias="aiInstructions", max_length=2000)
    ai_synonyms: Optional[List[str]] = Field(None, alias="aiSynonyms")
    fields: Optional[List[FieldSchema]] = None
    position_x: Optional[float] = Field(None, alias="positionX")
    position_y: Optional[float] = Field(None, alias="positionY")
    synthesis_config: Optional[SynthesisConfigSchema] = Field(
        None, alias="synthesisConfig",
    )

    model_config = ConfigDict(populate_by_name=True)


class DatasetResponse(BaseModel):
    """Schema for dataset API responses"""
    id: str
    name: str
    type: str
    description: Optional[str]
    owner: Optional[str]
    ai_instructions: Optional[str]
    ai_synonyms: List[str]
    fields: List[FieldSchema]
    position_x: float
    position_y: float
    synthesis_config: Optional[SynthesisConfigSchema] = None
    created_at: datetime
    updated_at: datetime

    @field_validator('ai_synonyms', mode='before')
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
    nodes: List[dict]  # Mix of datasets and metrics
    edges: List[dict]
    stats: LineageStats


class PaginatedDatasetsResponse(BaseModel):
    """Paginated response for datasets"""
    items: List[DatasetResponse]
    total: int
    skip: int
    limit: int
