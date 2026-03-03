from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime


class MetricCreate(BaseModel):
    """Schema for creating a new metric"""
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    formula: str = Field(..., min_length=1, max_length=500, description="SQL formula")
    position_x: float = Field(default=0, alias="positionX")
    position_y: float = Field(default=0, alias="positionY")

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            "example": {
                "name": "Daily Active Users",
                "description": "Count of unique users per day",
                "formula": "COUNT(DISTINCT user_id)",
                "positionX": 100,
                "positionY": 200,
            }
        },
    )


class MetricUpdate(BaseModel):
    """Schema for updating an existing metric"""
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    formula: Optional[str] = Field(None, min_length=1, max_length=500)
    position_x: Optional[float] = Field(None, alias="positionX")
    position_y: Optional[float] = Field(None, alias="positionY")

    model_config = ConfigDict(populate_by_name=True)


class MetricResponse(BaseModel):
    """Schema for metric API responses"""
    id: str
    name: str
    description: Optional[str]
    formula: str
    position_x: float
    position_y: float
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
