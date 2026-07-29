"""
MySQLConnector — read-only schema introspection via information_schema.

Credentials exist only in memory during the lifetime of a single request.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo

_MYSQL_TYPE_MAP: dict[str, str] = {
    "TINYINT": "INTEGER",
    "SMALLINT": "INTEGER",
    "MEDIUMINT": "INTEGER",
    "INT": "INTEGER",
    "INTEGER": "INTEGER",
    "BIGINT": "INTEGER",
    "FLOAT": "FLOAT",
    "DOUBLE": "FLOAT",
    "REAL": "FLOAT",
    "DECIMAL": "DECIMAL",
    "NUMERIC": "DECIMAL",
    "BIT": "BOOLEAN",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATE",
    "DATETIME": "TIMESTAMP",
    "TIMESTAMP": "TIMESTAMP",
    "TIME": "TIMESTAMP",
    "YEAR": "INTEGER",
    "JSON": "JSON",
    "CHAR": "VARCHAR",
    "VARCHAR": "VARCHAR",
    "TINYTEXT": "VARCHAR",
    "TEXT": "VARCHAR",
    "MEDIUMTEXT": "VARCHAR",
    "LONGTEXT": "VARCHAR",
    "BINARY": "BINARY",
    "VARBINARY": "BINARY",
    "BLOB": "BINARY",
    "TINYBLOB": "BINARY",
    "MEDIUMBLOB": "BINARY",
    "LONGBLOB": "BINARY",
    "ENUM": "VARCHAR",
    "SET": "VARCHAR",
}


def resolve_mysql_schema(schema_name: str, database: str) -> str:
    """MySQL schema defaults to the database name when unset."""
    return schema_name or database


def map_mysql_type(data_type: str, column_type: str | None = None) -> str:
    """Map MySQL information_schema types to SynthLayer canonical types."""
    col_type = (column_type or "").lower()
    if col_type == "tinyint(1)" or col_type.startswith("tinyint(1)"):
        return "BOOLEAN"
    upper = (data_type or "").strip().upper()
    if upper in _MYSQL_TYPE_MAP:
        return _MYSQL_TYPE_MAP[upper]
    if upper.startswith("DECIMAL") or upper.startswith("NUMERIC"):
        return "DECIMAL"
    return "VARCHAR"


@dataclass
class MySQLConfig:
    """My Sqlconfig."""

    host: str
    user: str
    password: str
    database: str
    port: int = 3306
    ssl: bool = False

    def connect(self, *, connect_timeout: int = 10) -> Any:
        """Open a PyMySQL connection. All MySQL classes use this."""
        try:
            import pymysql  # optional dependency
        except ImportError as exc:
            raise ConnectorError(
                "MySQL driver is not installed. Run: uv sync --extra connectors",
                str(exc),
            ) from exc

        kwargs: dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "password": self.password,
            "database": self.database,
            "connect_timeout": connect_timeout,
            "charset": "utf8mb4",
        }
        if self.ssl:
            kwargs["ssl"] = {"ssl": True}

        try:
            return pymysql.connect(**kwargs)
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to MySQL.",
                str(exc),
            ) from exc


class MySQLConnector(BaseConnector):
    """Read-only MySQL connector using information_schema."""

    def __init__(self, config: MySQLConfig) -> None:
        self._config = config

    def _get_connection(self, database: str | None = None) -> Any:
        if database and database != self._config.database:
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
                "Query failed while introspecting MySQL schema.",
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
                """
                SELECT SCHEMA_NAME
                FROM information_schema.SCHEMATA
                WHERE SCHEMA_NAME NOT IN (
                    'information_schema', 'mysql', 'performance_schema', 'sys'
                )
                ORDER BY SCHEMA_NAME
                """,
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
        # In MySQL a database is a schema namespace.
        return [resolve_mysql_schema("", database)]

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """List list tables.

        Args:
            database: str.
            schema: str.

        Returns:
            list[TableInfo].
        """
        schema = resolve_mysql_schema(schema, database)
        conn = self._get_connection(database)
        try:
            rows = self._execute(
                conn,
                """
                SELECT
                    TABLE_NAME,
                    TABLE_SCHEMA,
                    TABLE_SCHEMA,
                    TABLE_ROWS,
                    TABLE_COMMENT
                FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = %s
                  AND TABLE_TYPE = 'BASE TABLE'
                ORDER BY TABLE_NAME
                """,
                (schema,),
            )
            return [
                TableInfo(
                    name=row[0],
                    schema=row[1],
                    database=row[2],
                    row_count=int(row[3] or 0) if row[3] is not None else None,
                    comment=row[4] or None,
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
        schema = resolve_mysql_schema(schema, database)
        conn = self._get_connection(database)
        try:
            rows = self._execute(
                conn,
                """
                SELECT
                    COLUMN_NAME,
                    DATA_TYPE,
                    COLUMN_TYPE,
                    IS_NULLABLE,
                    COLUMN_COMMENT
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s
                  AND TABLE_NAME = %s
                ORDER BY ORDINAL_POSITION
                """,
                (schema, table),
            )
            if not rows:
                raise ConnectorError(
                    f"Table '{table}' not found in {database}.{schema}.",
                    "information_schema.COLUMNS returned no rows.",
                )

            pk_cols = self._primary_key_columns(conn, schema, table)
            unique_cols = self._unique_columns(conn, schema, table)

            return [
                FieldInfo(
                    name=row[0],
                    data_type=map_mysql_type(row[1], row[2]),
                    is_nullable=(row[3] == "YES"),
                    is_primary_key=row[0] in pk_cols,
                    is_unique=row[0] in unique_cols,
                    comment=row[4] or None,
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
            SELECT COLUMN_NAME
            FROM information_schema.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = %s
              AND TABLE_NAME = %s
              AND CONSTRAINT_NAME = 'PRIMARY'
            ORDER BY ORDINAL_POSITION
            """,
            (schema, table),
        )
        return {row[0] for row in rows}

    def _unique_columns(self, conn: Any, schema: str, table: str) -> set[str]:
        """Single-column UNIQUE constraints only (matches SQLite connector)."""
        rows = self._execute(
            conn,
            """
            SELECT kcu.COLUMN_NAME
            FROM information_schema.TABLE_CONSTRAINTS tc
            JOIN information_schema.KEY_COLUMN_USAGE kcu
              ON tc.CONSTRAINT_SCHEMA = kcu.CONSTRAINT_SCHEMA
             AND tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
             AND tc.TABLE_SCHEMA = kcu.TABLE_SCHEMA
             AND tc.TABLE_NAME = kcu.TABLE_NAME
            WHERE tc.CONSTRAINT_TYPE = 'UNIQUE'
              AND tc.TABLE_SCHEMA = %s
              AND tc.TABLE_NAME = %s
              AND tc.CONSTRAINT_NAME IN (
                  SELECT CONSTRAINT_NAME
                  FROM information_schema.KEY_COLUMN_USAGE
                  WHERE TABLE_SCHEMA = %s
                    AND TABLE_NAME = %s
                  GROUP BY CONSTRAINT_NAME
                  HAVING COUNT(*) = 1
              )
            """,
            (schema, table, schema, table),
        )
        return {row[0] for row in rows}
