"""
PostgresConnector — read-only schema introspection via INFORMATION_SCHEMA.

Credentials are never persisted: they exist only in memory during the
lifetime of a single request.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo


@dataclass
class PostgresConfig:
    host: str           # e.g. "localhost" or "db.mycompany.com"
    port: int           # usually 5432
    user: str
    password: str
    database: str       # the default database to connect to
    schema: str = "public"

    def connect(self, *, connect_timeout: int = 10) -> Any:
        """Open a psycopg2 connection."""
        try:
            import psycopg2
        except ImportError as e:
            raise ConnectorError(
                "psycopg2 is not installed. Run: uv add psycopg2-binary",
                str(e),
            )

        try:
            return psycopg2.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                dbname=self.database,
                connect_timeout=connect_timeout,
            )
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to Postgres.",
                str(exc),
            ) from exc


class PostgresConnector(BaseConnector):
    """
    Read-only Postgres connector.
    Uses information_schema views.
    Connection is always closed in a finally block.
    """

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def _get_connection(self) -> Any:
        return self._config.connect(connect_timeout=10)

    def _execute(self, conn: Any, sql: str, params: tuple | None = None) -> list[tuple]:
        """Execute a query and return all rows."""
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params or ())
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError(
                "Query failed while introspecting Postgres schema.",
                str(exc),
            ) from exc

    def test_connection(self) -> bool:
        """Open a connection, run SELECT 1, return True."""
        conn = self._get_connection()
        try:
            self._execute(conn, "SELECT 1")
            return True
        finally:
            conn.close()

    def list_databases(self) -> list[str]:
        """Return accessible database names."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname"
            )
            return [row[0] for row in rows]
        finally:
            conn.close()

    def list_schemas(self, database: str) -> list[str]:
        """Return schema names (excluding system schemas)."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                """
                SELECT schema_name
                FROM information_schema.schemata
                WHERE schema_name NOT IN ('information_schema', 'pg_catalog', 'pg_toast')
                ORDER BY schema_name
                """
            )
            return [row[0] for row in rows]
        finally:
            conn.close()

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """Return all base tables in the given schema."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                """
                SELECT table_name, table_schema, table_catalog
                FROM information_schema.tables
                WHERE table_schema = %s
                  AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """,
                (schema,)
            )
            return [
                TableInfo(
                    name=row[0],
                    schema=row[1],
                    database=row[2],
                    row_count=None,
                    comment=None,
                )
                for row in rows
            ]
        finally:
            conn.close()

    def describe_table(self, database: str, schema: str, table: str) -> list[FieldInfo]:
        """Return column metadata including PK detection."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                """
                SELECT
                    c.column_name,
                    c.data_type,
                    c.is_nullable,
                    c.character_maximum_length,
                    c.numeric_precision,
                    c.numeric_scale,
                    CASE WHEN tc.constraint_type = 'PRIMARY KEY' THEN TRUE ELSE FALSE END AS is_primary_key
                FROM information_schema.columns c
                LEFT JOIN information_schema.constraint_column_usage ccu
                    ON c.table_name = ccu.table_name
                    AND c.column_name = ccu.column_name
                    AND c.table_schema = ccu.table_schema
                LEFT JOIN information_schema.table_constraints tc
                    ON ccu.constraint_name = tc.constraint_name
                    AND tc.constraint_type = 'PRIMARY KEY'
                WHERE c.table_catalog = %s
                  AND c.table_schema = %s
                  AND c.table_name = %s
                ORDER BY c.ordinal_position
                """,
                (database, schema, table)
            )
            return [
                FieldInfo(
                    name=row[0],
                    data_type=row[1],
                    is_nullable=(row[2] == "YES"),
                    is_primary_key=bool(row[6]),
                    comment=None,
                )
                for row in rows
            ]
        finally:
            conn.close()