"""
PostgresRelationshipInferrer — discovers FK relationships from information_schema.

Unlike Snowflake (query-log JOIN mining), Postgres uses declared FOREIGN KEY
constraints. Confidence is always 1.0 for schema-declared FKs.
"""
from __future__ import annotations

from typing import Any

from app.connectors.base import BaseRelationshipInferrer, InferredRelationship
from app.connectors.postgres.client import PostgresConfig

# Declared FK metadata is authoritative.
_FK_CONFIDENCE = 1.0
_FK_SAMPLE_COUNT = 1

_FK_QUERY = """
SELECT
    fk_kcu.table_name AS child_table,
    fk_kcu.column_name AS child_column,
    pk_kcu.table_name AS parent_table,
    pk_kcu.column_name AS parent_column,
    fk_kcu.ordinal_position
FROM information_schema.referential_constraints rc
JOIN information_schema.key_column_usage fk_kcu
  ON fk_kcu.constraint_name = rc.constraint_name
 AND fk_kcu.constraint_schema = rc.constraint_schema
 AND fk_kcu.constraint_catalog = rc.constraint_catalog
JOIN information_schema.key_column_usage pk_kcu
  ON pk_kcu.constraint_name = rc.unique_constraint_name
 AND pk_kcu.constraint_schema = rc.unique_constraint_schema
 AND pk_kcu.constraint_catalog = rc.unique_constraint_catalog
 AND pk_kcu.ordinal_position = fk_kcu.ordinal_position
WHERE rc.constraint_schema = %s
  AND fk_kcu.table_name = ANY(%s)
ORDER BY child_table, ordinal_position
"""


class PostgresRelationshipInferrer(BaseRelationshipInferrer):
    """Infers relationships from PostgreSQL FOREIGN KEY constraints."""

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def _get_connection(self, database: str) -> Any:
        if database != self._config.database:
            cfg = PostgresConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=database,
                port=self._config.port,
                sslmode=self._config.sslmode,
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
        """Not used — Postgres inference reads FK metadata directly."""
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

        table_set = {name.lower() for name in table_names}
        lookup_names = list(table_set)
        conn = self._get_connection(database)
        try:
            with conn.cursor() as cursor:
                cursor.execute(_FK_QUERY, (schema, lookup_names))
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
