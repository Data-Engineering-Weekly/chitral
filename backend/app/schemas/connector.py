"""
Connector-specific Pydantic schemas.
Re-exported via app/schemas/__init__.py — consumers use:
  from app.schemas import SnowflakeCredentials, ImportRequest, ...
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SnowflakeCredentials(BaseModel):
    """Snowflake connection credentials — never persisted to disk or DB."""
    account: str = Field(..., description="Snowflake account identifier, e.g. 'myorg-myaccount'")
    user: str
    password: str
    warehouse: str
    role: str | None = None
    database: str | None = None


class TableSelector(BaseModel):
    """Selects a set of tables from one database.schema for import."""
    database: str
    schema_name: str          # "schema" is a reserved name in Pydantic v2
    tables: list[str]


class SnowflakeTestResponse(BaseModel):
    success: bool
    message: str
    databases: list[str] | None = None


class TableInfoSchema(BaseModel):
    """API-visible representation of a warehouse table."""
    model_config = ConfigDict(populate_by_name=True)

    name: str
    schema_name: str = Field(alias="schema")  # alias keeps JSON output as "schema"
    database: str
    row_count: int | None = None
    comment: str | None = None


class IntrospectRequest(BaseModel):
    credentials: SnowflakeCredentials
    database: str
    schema_name: str


class InferRelationshipsRequest(BaseModel):
    credentials: SnowflakeCredentials
    database: str
    schema_name: str
    table_names: list[str]
    lookback_days: int = Field(default=30, ge=1, le=99)
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


class InferredRelationshipSchema(BaseModel):
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    confidence: float
    sample_query_count: int


class InferRelationshipsResponse(BaseModel):
    relationships: list[InferredRelationshipSchema]
    queries_analysed: int
    lookback_days: int


class ImportRequest(BaseModel):
    credentials: SnowflakeCredentials
    selections: list[TableSelector]
    infer_relationships: bool = True
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)
    lookback_days: int = Field(default=30, ge=1, le=99)


class ImportResponse(BaseModel):
    datasets_created: int
    relationships_created: int
    dataset_ids: list[str]
    warnings: list[str]       # e.g. "Query log access denied, relationships skipped"
