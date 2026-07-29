"""
Connector-specific Pydantic schemas.
Re-exported via app/schemas/__init__.py — consumers use:
  from app.schemas import SnowflakeCredentials, ImportRequest, ...
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SnowflakeCredentials(BaseModel):
    """Snowflake connection credentials — never persisted to disk or DB."""

    connector_type: Literal["snowflake"] = "snowflake"
    account: str = Field(..., description="Snowflake account identifier, e.g. 'myorg-myaccount'")
    user: str
    password: str
    warehouse: str
    role: str | None = None
    database: str | None = None


class SQLiteCredentials(BaseModel):
    """SQLite connection credentials — path to a local .db file."""

    connector_type: Literal["sqlite"] = "sqlite"
    db_path: str = Field(..., description="Absolute or relative path to the SQLite .db file")
    database: str = Field(default="main", description="Logical database name (default: main)")
    schema_name: str = Field(default="main", description="Logical schema name (default: main)")


class PostgresCredentials(BaseModel):
    """PostgreSQL connection credentials — never persisted to disk or DB."""

    connector_type: Literal["postgres"] = "postgres"
    host: str
    port: int = Field(default=5432, ge=1, le=65535)
    user: str
    password: str
    database: str
    sslmode: str = Field(
        default="prefer",
        description="PostgreSQL sslmode: disable, allow, prefer, require",
    )


class MySQLCredentials(BaseModel):
    """MySQL connection credentials — never persisted to disk or DB."""

    connector_type: Literal["mysql"] = "mysql"
    host: str
    port: int = Field(default=3306, ge=1, le=65535)
    user: str
    password: str
    database: str
    ssl: bool = False


class TableSelector(BaseModel):
    """Selects a set of tables from one database.schema for import."""

    database: str
    schema_name: str  # "schema" is a reserved name in Pydantic v2
    tables: list[str]


class SnowflakeTestResponse(BaseModel):
    """Snowflake Test Response. Extends BaseModel."""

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
    """Introspect Request. Extends BaseModel."""

    credentials: SnowflakeCredentials
    database: str
    schema_name: str


class InferRelationshipsRequest(BaseModel):
    """Infer Relationships Request. Extends BaseModel."""

    credentials: SnowflakeCredentials
    database: str
    schema_name: str
    table_names: list[str]
    lookback_days: int = Field(default=30, ge=1, le=99)
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


class InferredRelationshipSchema(BaseModel):
    """Inferred Relationship Schema. Extends BaseModel."""

    source_table: str
    source_column: str
    target_table: str
    target_column: str
    confidence: float
    sample_query_count: int


class InferRelationshipsResponse(BaseModel):
    """Infer Relationships Response. Extends BaseModel."""

    relationships: list[InferredRelationshipSchema]
    queries_analysed: int
    lookback_days: int


class ImportRequest(BaseModel):
    """Import Request. Extends BaseModel."""

    credentials: SnowflakeCredentials
    selections: list[TableSelector]
    infer_relationships: bool = True
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)
    lookback_days: int = Field(default=30, ge=1, le=99)


class ImportResponse(BaseModel):
    """Import Response. Extends BaseModel."""

    datasets_created: int
    relationships_created: int
    dataset_ids: list[str]
    warnings: list[str]  # e.g. "Query log access denied, relationships skipped"


# ---------------------------------------------------------------------------
# SQLite-specific request schemas
# ---------------------------------------------------------------------------


class SQLiteTestResponse(BaseModel):
    """Sqlite Test Response. Extends BaseModel."""

    success: bool
    message: str
    tables: list[str] | None = None


class SQLiteIntrospectRequest(BaseModel):
    """Sqlite Introspect Request. Extends BaseModel."""

    credentials: SQLiteCredentials
    database: str = "main"
    schema_name: str = "main"


class SQLiteImportRequest(BaseModel):
    """Sqlite Import Request. Extends BaseModel."""

    credentials: SQLiteCredentials
    database: str = "main"
    schema_name: str = "main"
    tables: list[str]


# ---------------------------------------------------------------------------
# PostgreSQL-specific request schemas
# ---------------------------------------------------------------------------


class PostgresTestResponse(BaseModel):
    """Postgres Test Response. Extends BaseModel."""

    success: bool
    message: str
    databases: list[str] | None = None


class PostgresIntrospectRequest(BaseModel):
    """Postgres Introspect Request. Extends BaseModel."""

    credentials: PostgresCredentials
    database: str
    schema_name: str = Field(default="public")


class PostgresInferRelationshipsRequest(BaseModel):
    """Postgres Infer Relationships Request. Extends BaseModel."""

    credentials: PostgresCredentials
    database: str
    schema_name: str = Field(default="public")
    table_names: list[str]
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


class PostgresImportRequest(BaseModel):
    """Postgres Import Request. Extends BaseModel."""

    credentials: PostgresCredentials
    database: str
    schema_name: str = Field(default="public")
    tables: list[str]
    infer_relationships: bool = True
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# MySQL-specific request schemas
# ---------------------------------------------------------------------------


class MySQLTestResponse(BaseModel):
    """My Sqltest Response. Extends BaseModel."""

    success: bool
    message: str
    databases: list[str] | None = None


class MySQLIntrospectRequest(BaseModel):
    """My Sqlintrospect Request. Extends BaseModel."""

    credentials: MySQLCredentials
    database: str
    schema_name: str = Field(
        default="",
        description="MySQL schema name; defaults to database when empty",
    )


class MySQLInferRelationshipsRequest(BaseModel):
    """My Sqlinfer Relationships Request. Extends BaseModel."""

    credentials: MySQLCredentials
    database: str
    schema_name: str = Field(default="")
    table_names: list[str]
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


class MySQLImportRequest(BaseModel):
    """My Sqlimport Request. Extends BaseModel."""

    credentials: MySQLCredentials
    database: str
    schema_name: str = Field(default="")
    tables: list[str]
    infer_relationships: bool = True
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# MongoDB-specific request schemas
# ---------------------------------------------------------------------------


class MongoDBCredentials(BaseModel):
    """MongoDB connection credentials — never persisted to disk or DB."""

    connector_type: Literal["mongodb"] = "mongodb"
    uri: str = Field(
        ...,
        description="MongoDB connection URI, e.g. mongodb+srv://user:pass@host/",
    )


class MongoDBTestResponse(BaseModel):
    """Mongo Dbtest Response. Extends BaseModel."""

    success: bool
    message: str
    databases: list[str] | None = None


class MongoDBIntrospectRequest(BaseModel):
    """Mongo Dbintrospect Request. Extends BaseModel."""

    credentials: MongoDBCredentials
    database: str
    schema_name: str = Field(
        default="default",
        description="Fixed sentinel — MongoDB has no schema namespace",
    )


class MongoDBInferRelationshipsRequest(BaseModel):
    """Mongo Dbinfer Relationships Request. Extends BaseModel."""

    credentials: MongoDBCredentials
    database: str
    schema_name: str = Field(default="default")
    table_names: list[str]
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)


class MongoDBImportRequest(BaseModel):
    """Mongo Dbimport Request. Extends BaseModel."""

    credentials: MongoDBCredentials
    database: str
    schema_name: str = Field(default="default")
    tables: list[str]
    # Kept for request-shape parity with SQL connectors; ignored on import
    # because MongoDB has no foreign keys.
    infer_relationships: bool = True
    min_confidence: float = Field(default=0.1, ge=0.0, le=1.0)
