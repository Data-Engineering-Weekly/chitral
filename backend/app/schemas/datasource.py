"""Pydantic schemas for saved data sources.

Secrecy contract: DataSourceResponse never carries the raw config —
config_summary is the only connection detail exposed, and it excludes
passwords by construction.

Persistence: credential blobs are Fernet-encrypted at rest (see
``app.core.secrets``). Legacy plaintext rows remain readable.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class DataSourceCreate(BaseModel):
    """Data Source Create. Extends BaseModel."""

    name: str = Field(..., min_length=1, max_length=100)
    connector_type: Literal["snowflake", "sqlite", "postgres", "mysql", "mongodb"]
    config: dict
    database: str = "main"
    schema_name: str = "main"
    # source = real data (profiled); sink = destination for synthetic data
    role: Literal["source", "sink"] = "source"

    @model_validator(mode="after")
    def _validate_config(self):
        """Parse config through the matching credentials schema so a
        malformed source fails at save time, not at job time."""
        from app.schemas.connector import (
            MongoDBCredentials,
            MySQLCredentials,
            PostgresCredentials,
            SnowflakeCredentials,
            SQLiteCredentials,
        )

        cfg = dict(self.config)
        cfg.setdefault("connector_type", self.connector_type)
        parsers = {
            "sqlite": SQLiteCredentials,
            "postgres": PostgresCredentials,
            "mysql": MySQLCredentials,
            "mongodb": MongoDBCredentials,
            "snowflake": SnowflakeCredentials,
        }
        parsed = parsers[self.connector_type](**cfg)
        self.config = parsed.model_dump()
        return self


class DataSourceResponse(BaseModel):
    """Data Source Response. Extends BaseModel."""

    id: str
    name: str
    connector_type: str
    database: str
    schema_name: str
    config_summary: str
    role: str
    created_at: datetime


class DataSourceTestResponse(BaseModel):
    """Data Source Test Response. Extends BaseModel."""

    success: bool
    message: str
    databases: list[str] | None = None  # snowflake
    tables: list[str] | None = None  # sqlite


class DataSourceImportRequest(BaseModel):
    """Data Source Import Request. Extends BaseModel."""

    tables: list[str] = Field(..., min_length=1)
    infer_relationships: bool = True
