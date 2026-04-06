"""
SnowflakeConnector — read-only schema introspection via INFORMATION_SCHEMA.

Credentials are never persisted: they exist only in memory during the
lifetime of a single request.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo


@dataclass
class SnowflakeConfig:
    account: str        # e.g. "myorg-myaccount"
    user: str
    password: str
    warehouse: str
    role: str | None = None
    database: str | None = None

    def connect(self, *, network_timeout: int = 30) -> Any:
        """Open a snowflake-connector-python connection.

        All Snowflake classes should use this instead of building
        connection params independently.
        """
        try:
            import snowflake.connector  # optional dependency
        except ImportError as e:
            raise ConnectorError(
                "Snowflake connector is not installed. "
                "Run: uv sync --extra connectors",
                str(e),
            )

        params: dict[str, Any] = {
            "account": self.account,
            "user": self.user,
            "password": self.password,
            "warehouse": self.warehouse,
            "login_timeout": 10,
            "network_timeout": network_timeout,
        }
        if self.role:
            params["role"] = self.role
        if self.database:
            params["database"] = self.database

        try:
            return snowflake.connector.connect(**params)
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to Snowflake.",
                str(exc),
            ) from exc


class SnowflakeConnector(BaseConnector):
    """
    Read-only Snowflake connector.
    Uses INFORMATION_SCHEMA views — never SHOW commands (less portable).
    Connection is always closed in a finally block.
    """

    def __init__(self, config: SnowflakeConfig) -> None:
        self._config = config

    # ------------------------------------------------------------------
    # Internal helper
    # ------------------------------------------------------------------

    def _get_connection(self) -> Any:
        """Open and return a snowflake-connector-python connection."""
        return self._config.connect(network_timeout=30)

    def _execute(self, conn: Any, sql: str, params: dict | None = None) -> list[tuple]:
        """Execute a query and return all rows."""
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params or {})
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError(
                "Query failed while introspecting Snowflake schema.",
                str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # BaseConnector implementation
    # ------------------------------------------------------------------

    def test_connection(self) -> bool:
        """Open a connection, run SELECT 1, return True. Raise ConnectorError on failure."""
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
            rows = self._execute(conn, "SHOW DATABASES")
            # SHOW DATABASES returns (created_on, name, is_default, is_current, origin, owner, comment, options, retention_time)
            return [row[1] for row in rows]
        finally:
            conn.close()

    def list_schemas(self, database: str) -> list[str]:
        """Return schema names within the given database."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                f"SELECT SCHEMA_NAME FROM {database}.INFORMATION_SCHEMA.SCHEMATA "  # noqa: S608
                "WHERE SCHEMA_NAME NOT IN ('INFORMATION_SCHEMA') "
                "ORDER BY SCHEMA_NAME",
            )
            return [row[0] for row in rows]
        finally:
            conn.close()

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """Return all base tables in the given database.schema."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                f"""
                SELECT TABLE_NAME, TABLE_SCHEMA, TABLE_CATALOG, ROW_COUNT, COMMENT
                FROM {database}.INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = %(schema)s
                  AND TABLE_TYPE = 'BASE TABLE'
                ORDER BY TABLE_NAME
                """,
                {"schema": schema.upper()},
            )
            return [
                TableInfo(
                    name=row[0],
                    schema=row[1],
                    database=row[2],
                    row_count=row[3],
                    comment=row[4],
                )
                for row in rows
            ]
        finally:
            conn.close()

    def describe_table(self, database: str, schema: str, table: str) -> list[FieldInfo]:
        """Return column metadata for the given table, including PK detection."""
        conn = self._get_connection()
        try:
            rows = self._execute(
                conn,
                f"""
                SELECT
                    c.COLUMN_NAME,
                    c.DATA_TYPE,
                    c.IS_NULLABLE,
                    c.CHARACTER_MAXIMUM_LENGTH,
                    c.NUMERIC_PRECISION,
                    c.NUMERIC_SCALE,
                    c.COMMENT,
                    CASE WHEN tc.CONSTRAINT_TYPE = 'PRIMARY KEY' THEN TRUE ELSE FALSE END AS IS_PRIMARY_KEY
                FROM {database}.INFORMATION_SCHEMA.COLUMNS c
                LEFT JOIN {database}.INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
                    ON c.TABLE_NAME = ccu.TABLE_NAME AND c.COLUMN_NAME = ccu.COLUMN_NAME
                LEFT JOIN {database}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                    ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                    AND tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
                WHERE c.TABLE_CATALOG = %(database)s
                  AND c.TABLE_SCHEMA = %(schema)s
                  AND c.TABLE_NAME = %(table)s
                ORDER BY c.ORDINAL_POSITION
                """,
                {
                    "database": database.upper(),
                    "schema": schema.upper(),
                    "table": table.upper(),
                },
            )
            return [
                FieldInfo(
                    name=row[0],
                    data_type=row[1],
                    is_nullable=(row[2] == "YES"),
                    is_primary_key=bool(row[7]),
                    comment=row[6],
                )
                for row in rows
            ]
        finally:
            conn.close()
