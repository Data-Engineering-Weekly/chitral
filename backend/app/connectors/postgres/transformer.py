"""
PostgresTransformer — converts raw Postgres schema + inferred relationships
into SynthLayer DatasetCreate and RelationshipCreate models.
"""
from __future__ import annotations

from app.connectors.base import FieldInfo, InferredRelationship, TableInfo
from app.connectors.snowflake.transformer import SnowflakeTransformer


# ---------------------------------------------------------------------------
# Postgres → SynthLayer type mapping
# ---------------------------------------------------------------------------

POSTGRES_TYPE_MAP: dict[str, str] = {
    # Numbers
    "integer": "INTEGER",
    "int": "INTEGER",
    "int2": "INTEGER",
    "int4": "INTEGER",
    "int8": "INTEGER",
    "bigint": "INTEGER",
    "smallint": "INTEGER",
    "serial": "INTEGER",
    "bigserial": "INTEGER",
    "smallserial": "INTEGER",
    # Floats
    "float": "FLOAT",
    "float4": "FLOAT",
    "float8": "FLOAT",
    "real": "FLOAT",
    "double precision": "FLOAT",
    # Decimals
    "numeric": "FLOAT",
    "decimal": "FLOAT",
    # Strings
    "varchar": "VARCHAR",
    "character varying": "VARCHAR",
    "char": "VARCHAR",
    "character": "VARCHAR",
    "text": "VARCHAR",
    "name": "VARCHAR",
    # Booleans
    "boolean": "BOOLEAN",
    "bool": "BOOLEAN",
    # Dates & Times
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "timestamp without time zone": "TIMESTAMP",
    "timestamp with time zone": "TIMESTAMP",
    "timestamptz": "TIMESTAMP",
    # JSON
    "json": "JSON",
    "jsonb": "JSON",
    # Binary
    "bytea": "BINARY",
    # Fallback — anything else becomes VARCHAR
}


class PostgresTransformer(SnowflakeTransformer):
    """
    Reuses SnowflakeTransformer logic but overrides the type mapping
    to use Postgres-specific types.
    """

    def map_type(self, raw_type: str) -> str:
        """Convert a Postgres type string to a SynthLayer type."""
        cleaned = raw_type.lower().strip()
        # Handle types like "character varying(255)" → strip the size
        base_type = cleaned.split("(")[0].strip()
        return POSTGRES_TYPE_MAP.get(base_type, "VARCHAR")