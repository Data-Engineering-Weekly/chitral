"""
PostgresConnector — read-only schema introspection via information_schema.

Credentials exist only in memory during the lifetime of a single request.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo

_PG_TYPE_MAP: dict[str, str] = {
    "INT2": "INTEGER",
    "INT4": "INTEGER",
    "INT8": "INTEGER",
    "INTEGER": "INTEGER",
    "BIGINT": "INTEGER",
    "SMALLINT": "INTEGER",
    "SERIAL": "INTEGER",
    "BIGSERIAL": "INTEGER",
    "SMALLSERIAL": "INTEGER",
    "REAL": "FLOAT",
    "FLOAT4": "FLOAT",
    "FLOAT8": "FLOAT",
    "DOUBLE PRECISION": "FLOAT",
    "NUMERIC": "DECIMAL",
    "DECIMAL": "DECIMAL",
    "BOOLEAN": "BOOLEAN",
    "BOOL": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMP": "TIMESTAMP",
    "TIMESTAMPTZ": "TIMESTAMP",
    "TIMESTAMP WITHOUT TIME ZONE": "TIMESTAMP",
    "TIMESTAMP WITH TIME ZONE": "TIMESTAMP",
    "TIME": "TIMESTAMP",
    "TIMETZ": "TIMESTAMP",
    "JSON": "JSON",
    "JSONB": "JSON",
    "UUID": "VARCHAR",
    "BYTEA": "BINARY",
    "TEXT": "VARCHAR",
    "VARCHAR": "VARCHAR",
    "CHARACTER VARYING": "VARCHAR",
    "CHARACTER": "VARCHAR",
    "BPCHAR": "VARCHAR",
    "NAME": "VARCHAR",
}


def map_postgres_type(data_type: str, udt_name: str | None = None) -> str:
    """Map PostgreSQL information_schema types to SynthLayer canonical types."""
    raw = (data_type or "").strip()
    upper = raw.upper()
    if upper == "USER-DEFINED" and udt_name:
        upper = udt_name.upper()
    if upper in _PG_TYPE_MAP:
        return _PG_TYPE_MAP[upper]
    if upper == "ARRAY":
        return "JSON"
    if upper == "NUMBER" or upper.startswith("NUMERIC") or upper.startswith("DECIMAL"):
        return "DECIMAL"
    return "VARCHAR"


@dataclass
class PostgresConfig:
    """Postgres Config."""

    host: str
    user: str
    password: str
    database: str
    port: int = 5432
    sslmode: str = "prefer"

    def connect(self, *, connect_timeout: int = 10) -> Any:
        """Open a psycopg2 connection. All Postgres classes use this."""
        try:
            import psycopg2  # optional dependency
        except ImportError as exc:
            raise ConnectorError(
                "PostgreSQL driver is not installed. Run: uv sync --extra connectors",
                str(exc),
            ) from exc

        try:
            return psycopg2.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                dbname=self.database,
                sslmode=self.sslmode,
                connect_timeout=connect_timeout,
            )
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to PostgreSQL.",
                str(exc),
            ) from exc


class PostgresConnector(BaseConnector):
    """Read-only PostgreSQL connector using information_schema + pg_catalog."""

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def _get_connection(self, database: str | None = None) -> Any:
        if database and database != self._config.database:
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

    def _execute(
        self,
        conn: Any,
        sql: str,
        params: tuple | dict | None = None,
    ) -> list[tuple]:
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, params or ())
                if cursor.description is None:
                    return []
                return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError(
                "Query failed while introspecting PostgreSQL schema.",
                str(exc),
            ) from exc

    def test_connection(self) -> bool:
        """Test test connection.

        Returns:
            bool.
        """
        conn = self._get_connection()
        try:
            self._execute(conn, "SELECT 1")
            return True
        finally:
            conn.close()

    def list_databases(self) -> list[str]:
        """List list databases.

        Returns:
            list[str].
        """
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                "SELECT datname FROM pg_database "
                "WHERE datistemplate = false AND datallowconn = true "
                "ORDER BY datname",
            )
            return [row[0] for row in rows]
        finally:
            conn.close()

    def list_schemas(self, database: str) -> list[str]:
        """List list schemas.

        Args:
            database: str.

        Returns:
            list[str].
        """
        conn = self._get_connection(database)
        try:
            rows = self._execute(
                conn,
                """
                SELECT schema_name
                FROM information_schema.schemata
                WHERE catalog_name = %s
                  AND schema_name NOT IN ('information_schema', 'pg_catalog')
                  AND schema_name NOT LIKE 'pg\\_%%' ESCAPE '\\'
                ORDER BY schema_name
                """,
                (database,),
            )
            return [row[0] for row in rows]
        finally:
            conn.close()

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """List list tables.

        Args:
            database: str.
            schema: str.

        Returns:
            list[TableInfo].
        """
        conn = self._get_connection(database)
        try:
            rows = self._execute(
                conn,
                """
                SELECT
                    t.table_name,
                    t.table_schema,
                    t.table_catalog,
                    COALESCE(c.reltuples::bigint, 0) AS row_estimate,
                    obj_description(c.oid) AS comment
                FROM information_schema.tables t
                JOIN pg_class c ON c.relname = t.table_name
                JOIN pg_namespace n ON n.oid = c.relnamespace
                                   AND n.nspname = t.table_schema
                WHERE t.table_catalog = %s
                  AND t.table_schema = %s
                  AND t.table_type = 'BASE TABLE'
                ORDER BY t.table_name
                """,
                (database, schema),
            )
            return [
                TableInfo(
                    name=row[0],
                    schema=row[1],
                    database=row[2],
                    row_count=int(row[3] or 0),
                    comment=row[4],
                )
                for row in rows
            ]
        finally:
            conn.close()

    def describe_table(
        self,
        database: str,
        schema: str,
        table: str,
    ) -> list[FieldInfo]:
        """Handle describe table.

        Args:
            database: str.
            schema: str.
            table: str.

        Returns:
            list[FieldInfo].
        """
        conn = self._get_connection(database)
        try:
            rows = self._execute(
                conn,
                """
                SELECT
                    c.column_name,
                    c.data_type,
                    c.udt_name,
                    c.is_nullable,
                    pgd.description
                FROM information_schema.columns c
                LEFT JOIN pg_catalog.pg_statio_all_tables st
                    ON st.schemaname = c.table_schema
                   AND st.relname = c.table_name
                LEFT JOIN pg_catalog.pg_description pgd
                    ON pgd.objoid = st.relid
                   AND pgd.objsubid = c.ordinal_position
                WHERE c.table_catalog = %s
                  AND c.table_schema = %s
                  AND c.table_name = %s
                ORDER BY c.ordinal_position
                """,
                (database, schema, table),
            )
            if not rows:
                raise ConnectorError(
                    f"Table '{table}' not found in {database}.{schema}.",
                    "information_schema.columns returned no rows.",
                )

            pk_cols = self._primary_key_columns(conn, schema, table)
            unique_cols = self._unique_columns(conn, schema, table)

            return [
                FieldInfo(
                    name=row[0],
                    data_type=map_postgres_type(row[1], row[2]),
                    is_nullable=(row[3] == "YES"),
                    is_primary_key=row[0] in pk_cols,
                    is_unique=row[0] in unique_cols,
                    comment=row[4],
                )
                for row in rows
            ]
        finally:
            conn.close()

    def _primary_key_columns(
        self,
        conn: Any,
        schema: str,
        table: str,
    ) -> set[str]:
        rows = self._execute(
            conn,
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
             AND tc.table_catalog = kcu.table_catalog
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_schema = %s
              AND tc.table_name = %s
            """,
            (schema, table),
        )
        return {row[0] for row in rows}

    def _unique_columns(self, conn: Any, schema: str, table: str) -> set[str]:
        """Single-column UNIQUE constraints only (matches SQLite connector)."""
        rows = self._execute(
            conn,
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
             AND tc.table_catalog = kcu.table_catalog
            WHERE tc.constraint_type = 'UNIQUE'
              AND tc.table_schema = %s
              AND tc.table_name = %s
              AND tc.constraint_name IN (
                  SELECT constraint_name
                  FROM information_schema.key_column_usage
                  WHERE table_schema = %s
                    AND table_name = %s
                  GROUP BY constraint_name
                  HAVING COUNT(*) = 1
              )
            """,
            (schema, table, schema, table),
        )
        return {row[0] for row in rows}

