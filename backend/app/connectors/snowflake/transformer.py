"""
SnowflakeTransformer — converts raw Snowflake schema data into SynthLayer models.

Type mapping (Snowflake → SynthLayer canonical):
  NUMBER / INT / INTEGER / BIGINT  → INTEGER
  FLOAT / DOUBLE / REAL            → FLOAT
  NUMBER(p, s>0)                   → DECIMAL(p,s)
  VARCHAR / TEXT / STRING / CHAR   → VARCHAR
  BOOLEAN                          → BOOLEAN
  DATE                             → DATE
  TIMESTAMP* / DATETIME            → TIMESTAMP
  VARIANT / OBJECT / ARRAY         → JSON
  BINARY / VARBINARY               → BINARY
  (anything else)                  → VARCHAR (safe fallback)
"""

from __future__ import annotations

import re

from app.connectors.base import FieldInfo, InferredRelationship, TableInfo
from app.schemas import DatasetCreate, RelationshipCreate
from app.schemas.dataset import FieldSchema

# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------

_DECIMAL_RE = re.compile(r"NUMBER\((\d+),\s*([1-9]\d*)\)", re.IGNORECASE)
_INTEGER_TYPES = {"NUMBER", "INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "BYTEINT"}
_FLOAT_TYPES = {"FLOAT", "FLOAT4", "FLOAT8", "DOUBLE", "DOUBLE PRECISION", "REAL"}
_VARCHAR_TYPES = {
    "VARCHAR",
    "TEXT",
    "STRING",
    "CHAR",
    "CHARACTER",
    "NCHAR",
    "NVARCHAR",
    "NVARCHAR2",
    "CHAR VARYING",
    "NCHAR VARYING",
}
_TIMESTAMP_TYPES = {"TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ", "DATETIME"}
# "JSON" is the canonical type already produced by MongoDB/MySQL/SQLite
# connectors; Snowflake uses VARIANT/OBJECT/ARRAY.
_JSON_TYPES = {"VARIANT", "OBJECT", "ARRAY", "JSON"}
_BINARY_TYPES = {"BINARY", "VARBINARY"}


def _map_type(raw: str) -> str:
    """Map a raw Snowflake data type string to a SynthLayer canonical type."""
    upper = raw.strip().upper()

    # DECIMAL: NUMBER(p, s) where s > 0
    m = _DECIMAL_RE.match(upper)
    if m:
        return f"DECIMAL({m.group(1)},{m.group(2)})"

    # Strip precision/scale suffix for simple type lookup
    base = re.split(r"[\s(]", upper)[0]

    if base in _INTEGER_TYPES:
        return "INTEGER"
    if base in _FLOAT_TYPES:
        return "FLOAT"
    if base in _VARCHAR_TYPES:
        return "VARCHAR"
    if upper == "BOOLEAN":
        return "BOOLEAN"
    if upper == "DATE":
        return "DATE"
    if base in _TIMESTAMP_TYPES:
        return "TIMESTAMP"
    if base in _JSON_TYPES:
        return "JSON"
    if base in _BINARY_TYPES:
        return "BINARY"

    return "VARCHAR"  # safe fallback


def _infer_dataset_type(table_name: str) -> str:
    """Infer SynthLayer dataset type from common naming conventions."""
    lower = table_name.lower()
    if lower.startswith("fct_"):
        return "fact"
    if lower.startswith("dim_"):
        return "dimension"
    return "view"


def _infer_cardinality(
    rel: InferredRelationship,
    pk_columns: set[tuple[str, str]],
) -> str:
    """
    Infer relationship cardinality from table-qualified primary key hints.

    Rules (conservative — avoids over-claiming one_to_one):
    - If target_column is a PK on target_table → one_to_many (FK → PK)
    - If source_column is a PK on source_table → one_to_many (flipped)
    - If both sides are PKs on their respective tables → one_to_one (rare)
    - Otherwise → many_to_many (safe fallback)

    pk_columns: set of (TABLE_NAME, COLUMN_NAME) tuples (upper-case) marking
                primary keys on specific imported tables.
    """
    src_is_pk = (rel.source_table.upper(), rel.source_column.upper()) in pk_columns
    tgt_is_pk = (rel.target_table.upper(), rel.target_column.upper()) in pk_columns

    if src_is_pk and tgt_is_pk:
        return "one_to_one"
    if tgt_is_pk or src_is_pk:
        return "one_to_many"
    return "many_to_many"


# ---------------------------------------------------------------------------
# Transformer
# ---------------------------------------------------------------------------


class SnowflakeTransformer:
    """
    Stateless transformer: raw Snowflake objects → SynthLayer Pydantic schemas.
    """

    @staticmethod
    def table_to_dataset(
        table: TableInfo,
        fields: list[FieldInfo],
        position_x: float = 0.0,
        position_y: float = 0.0,
    ) -> DatasetCreate:
        """Convert a (TableInfo, [FieldInfo]) pair into a DatasetCreate schema."""
        field_schemas = [
            FieldSchema(
                name=f.name,
                dataType=_map_type(f.data_type),
                isPrimaryKey=f.is_primary_key,
                aiSynonyms=[],
            )
            for f in fields
        ]
        return DatasetCreate(
            name=table.name,
            type=_infer_dataset_type(table.name),
            description=table.comment,
            owner=None,
            aiSynonyms=[],
            fields=field_schemas,
            positionX=position_x,
            positionY=position_y,
        )

    @staticmethod
    def relationship_to_create(
        rel: InferredRelationship,
        pk_columns: set[tuple[str, str]],
    ) -> RelationshipCreate:
        """
        Convert an InferredRelationship into a RelationshipCreate schema.

        Populates all metadata columns:
        - confidence and sample_query_count → stored for quality filtering
        - is_inferred = True so UI can distinguish from manual edges
        - connector_source = 'snowflake'
        - source_column / target_column stored directly (not encoded in handle)
        - relationship_type inferred from PK information
        """
        cardinality = _infer_cardinality(rel, pk_columns)
        return RelationshipCreate(
            sourceId=rel.source_table,  # resolved to UUID in the import endpoint
            targetId=rel.target_table,
            sourceHandle=rel.source_column,
            targetHandle=rel.target_column,
            relationshipType=cardinality,
            confidence=rel.confidence,
            is_inferred=True,
            connector_source="snowflake",
            source_column=rel.source_column,
            target_column=rel.target_column,
        )

    @classmethod
    def transform_import(
        cls,
        tables_with_fields: list[tuple[TableInfo, list[FieldInfo]]],
        inferred_relationships: list[InferredRelationship],
    ) -> tuple[list[DatasetCreate], list[RelationshipCreate]]:
        """
        Convert a full import payload into (DatasetCreate[], RelationshipCreate[]).
        Positions datasets in a simple grid (5 columns, 350×250 px spacing).

        Collects table-qualified primary keys across the import set so that
        relationship_to_create can infer cardinality accurately.
        """
        datasets: list[DatasetCreate] = []

        # (TABLE, COLUMN) upper-case tuples — avoids same-named FK/PK collisions
        pk_columns: set[tuple[str, str]] = set()
        for table, fields in tables_with_fields:
            table_key = table.name.upper()
            for f in fields:
                if f.is_primary_key:
                    pk_columns.add((table_key, f.name.upper()))

        for idx, (table, fields) in enumerate(tables_with_fields):
            col = idx % 5
            row = idx // 5
            datasets.append(
                cls.table_to_dataset(
                    table,
                    fields,
                    position_x=col * 350.0,
                    position_y=row * 250.0,
                )
            )

        relationships: list[RelationshipCreate] = [
            cls.relationship_to_create(r, pk_columns) for r in inferred_relationships
        ]
        return datasets, relationships
