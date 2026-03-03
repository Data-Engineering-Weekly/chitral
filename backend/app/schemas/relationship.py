from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime


class RelationshipCreate(BaseModel):
    """Schema for creating a new relationship (manual or connector-inferred)."""
    id: Optional[str] = None
    source_id: str = Field(..., alias="sourceId")
    target_id: str = Field(..., alias="targetId")
    source_handle: Optional[str] = Field(None, alias="sourceHandle")
    target_handle: Optional[str] = Field(None, alias="targetHandle")
    relationship_type: Optional[str] = Field(
        None,
        alias="relationshipType",
        pattern="^(one_to_one|one_to_many|many_to_many)?$",
    )

    # Connector-inferred fields (optional — NULL for manually drawn edges)
    confidence: Optional[float] = None
    is_inferred: bool = False
    connector_source: Optional[str] = None   # 'snowflake', 'bigquery', etc.
    source_column: Optional[str] = None      # column on source table used in the JOIN
    target_column: Optional[str] = None      # column on target table used in the JOIN

    model_config = ConfigDict(populate_by_name=True)


class RelationshipResponse(BaseModel):
    """Schema for relationship API responses."""
    id: str
    source_id: str
    target_id: str
    source_handle: Optional[str]
    target_handle: Optional[str]
    relationship_type: Optional[str]
    confidence: Optional[float]
    is_inferred: bool
    connector_source: Optional[str]
    source_column: Optional[str]
    target_column: Optional[str]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ErrorResponse(BaseModel):
    """Schema for error responses"""
    detail: str
    status_code: int


class SuccessResponse(BaseModel):
    """Schema for success responses"""
    message: str
    data: Optional[dict] = None
