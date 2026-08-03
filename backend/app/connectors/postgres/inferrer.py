"""
PostgresRelationshipInferrer — discovers FK relationships from information_schema.

Unlike Snowflake (query-log JOIN mining), Postgres uses declared FOREIGN KEY
constraints. Confidence is always 1.0 for schema-declared FKs.
"""

from __future__ import annotations

from typing import Any

from app.connectors.fk_inferrer import InformationSchemaFkInferrer
from app.connectors.postgres.client import PostgresConfig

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


class PostgresRelationshipInferrer(InformationSchemaFkInferrer):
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

    def _resolve_schema(self, schema: str, database: str) -> str:
        del database
        return schema

    def _fetch_fk_rows(
        self,
        database: str,
        schema: str,
        lookup_names: list[str],
    ) -> list[tuple[str, str, str, str, int]]:
        conn = self._get_connection(database)
        try:
            with conn.cursor() as cursor:
                cursor.execute(_FK_QUERY, (schema, lookup_names))
                return cursor.fetchall()
        finally:
            conn.close()
