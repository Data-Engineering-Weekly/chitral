"""
MySQLRelationshipInferrer — discovers FK relationships from information_schema.

Unlike Snowflake (query-log JOIN mining), MySQL uses declared FOREIGN KEY
constraints. Confidence is always 1.0 for schema-declared FKs.
"""
from __future__ import annotations

from typing import Any

from app.connectors.base import BaseRelationshipInferrer, InferredRelationship
from app.connectors.mysql.client import MySQLConfig, resolve_mysql_schema

_FK_CONFIDENCE = 1.0
_FK_SAMPLE_COUNT = 1

_FK_QUERY = """
SELECT
    kcu.TABLE_NAME AS child_table,
    kcu.COLUMN_NAME AS child_column,
    kcu.REFERENCED_TABLE_NAME AS parent_table,
    kcu.REFERENCED_COLUMN_NAME AS parent_column,
    kcu.ORDINAL_POSITION
FROM information_schema.KEY_COLUMN_USAGE kcu
WHERE kcu.TABLE_SCHEMA = %s
  AND kcu.REFERENCED_TABLE_NAME IS NOT NULL
  AND kcu.TABLE_NAME IN ({table_placeholders})
ORDER BY child_table, kcu.ORDINAL_POSITION
"""


class MySQLRelationshipInferrer(BaseRelationshipInferrer):
    """Infers relationships from MySQL FOREIGN KEY constraints."""

    def __init__(self, config: MySQLConfig) -> None:
        self._config = config

    def _get_connection(self, database: str) -> Any:
        if database != self._config.database:
            cfg = MySQLConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=database,
                port=self._config.port,
                ssl=self._config.ssl,
            )
            return cfg.connect()
        return self._config.connect()

    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """Not used — MySQL inference reads FK metadata directly."""
        return []

    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """Return FK relationships where both child and parent are in table_names.

        SynthLayer convention: source = parent (referenced), target = child (FK).
        lookback_days is ignored (kept for BaseRelationshipInferrer compatibility).
        """
        if not table_names or min_confidence > _FK_CONFIDENCE:
            return []

        schema = resolve_mysql_schema(schema, database)
        table_set = {name.lower() for name in table_names}
        lookup_names = list(table_set)
        placeholders = ", ".join(["%s"] * len(lookup_names))
        query = _FK_QUERY.format(table_placeholders=placeholders)

        conn = self._get_connection(database)
        try:
            with conn.cursor() as cursor:
                cursor.execute(query, (schema, *lookup_names))
                rows = cursor.fetchall()
        finally:
            conn.close()

        relationships: list[InferredRelationship] = []
        seen: set[tuple[str, str, str, str]] = set()

        for child_table, child_col, parent_table, parent_col, _ordinal in rows:
            if parent_table.lower() not in table_set:
                continue
            if child_table.lower() not in table_set:
                continue

            key = (parent_table, parent_col, child_table, child_col)
            if key in seen:
                continue
            seen.add(key)

            relationships.append(
                InferredRelationship(
                    source_table=parent_table,
                    source_column=parent_col,
                    target_table=child_table,
                    target_column=child_col,
                    confidence=_FK_CONFIDENCE,
                    sample_query_count=_FK_SAMPLE_COUNT,
                ),
            )

        return sorted(
            relationships,
            key=lambda r: (r.target_table, r.target_column),
        )
