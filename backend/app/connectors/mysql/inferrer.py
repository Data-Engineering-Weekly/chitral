"""
MySQLRelationshipInferrer — discovers FK relationships from information_schema.

Unlike Snowflake (query-log JOIN mining), MySQL uses declared FOREIGN KEY
constraints. Confidence is always 1.0 for schema-declared FKs.
"""

from __future__ import annotations

from typing import Any

from app.connectors.fk_inferrer import InformationSchemaFkInferrer
from app.connectors.mysql.client import MySQLConfig, resolve_mysql_schema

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


class MySQLRelationshipInferrer(InformationSchemaFkInferrer):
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

    def _resolve_schema(self, schema: str, database: str) -> str:
        return resolve_mysql_schema(schema, database)

    def _fetch_fk_rows(
        self,
        database: str,
        schema: str,
        lookup_names: list[str],
    ) -> list[tuple[str, str, str, str, int]]:
        placeholders = ", ".join(["%s"] * len(lookup_names))
        query = _FK_QUERY.format(table_placeholders=placeholders)
        conn = self._get_connection(database)
        try:
            with conn.cursor() as cursor:
                cursor.execute(query, (schema, *lookup_names))
                return cursor.fetchall()
        finally:
            conn.close()
