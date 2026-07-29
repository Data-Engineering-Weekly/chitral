"""
SQLiteConnector — generic read-only schema introspection for SQLite databases.

Works with any SQLite database. When the database was populated by
import_csv_to_sqlite.py, the optional _synthlayer_column_types metadata table
provides original Snowflake data types; otherwise SQLite type affinities are
mapped to SynthLayer canonical types.

TEXT columns that contain valid JSON are auto-detected and reported as VARIANT.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo

logger = logging.getLogger(__name__)

_META_TABLE = "_synthlayer_column_types"

_SQLITE_TYPE_MAP: dict[str, str] = {
    "INTEGER": "INTEGER",
    "INT": "INTEGER",
    "BIGINT": "INTEGER",
    "SMALLINT": "INTEGER",
    "TINYINT": "INTEGER",
    "REAL": "FLOAT",
    "FLOAT": "FLOAT",
    "DOUBLE": "FLOAT",
    "NUMERIC": "DECIMAL",
    "BOOLEAN": "BOOLEAN",
    "BLOB": "BINARY",
}


def _map_sqlite_type(raw: str) -> str:
    """Map a SQLite type affinity to a SynthLayer canonical type."""
    upper = raw.strip().upper().split("(")[0].strip()
    return _SQLITE_TYPE_MAP.get(upper, "VARCHAR")


@dataclass
class SQLiteConfig:
    """Sqlite Config."""

    db_path: str
    database: str = "main"
    schema: str = "main"


class SQLiteConnector(BaseConnector):
    """
    Read-only SQLite connector implementing BaseConnector.
    Uses PRAGMA and sqlite_master for schema introspection.
    """

    def __init__(self, config: SQLiteConfig) -> None:
        self._config = config

    def _get_connection(self) -> sqlite3.Connection:
        db_path = Path(self._config.db_path)
        if not db_path.exists():
            raise ConnectorError(
                f"SQLite database not found: {self._config.db_path}",
                "File does not exist on disk.",
            )
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            return conn
        except Exception as exc:
            raise ConnectorError(
                "Could not open SQLite database.",
                str(exc),
            ) from exc

    def _has_meta_table(self, conn: sqlite3.Connection) -> bool:
        cursor = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
            (_META_TABLE,),
        )
        return cursor.fetchone()[0] > 0

    def _get_meta_types(
        self,
        conn: sqlite3.Connection,
        table: str,
    ) -> dict[str, dict[str, Any]]:
        """Return {col_name_upper: {data_type, is_pk, ...}} from the metadata table."""
        if not self._has_meta_table(conn):
            return {}
        cursor = conn.execute(
            f"SELECT column_name, data_type, is_nullable, is_primary_key "
            f"FROM {_META_TABLE} WHERE table_name = ?",
            (table,),
        )
        result: dict[str, dict[str, Any]] = {}
        for row in cursor.fetchall():
            result[row[0].upper()] = {
                "data_type": row[1],
                "is_nullable": str(row[2]).upper() == "YES",
                "is_primary_key": str(row[3]).upper() in ("TRUE", "1"),
            }
        return result

    # ------------------------------------------------------------------
    # BaseConnector implementation
    # ------------------------------------------------------------------

    def test_connection(self) -> bool:
        """Test test connection.

        Returns:
            bool.
        """
        conn = self._get_connection()
        try:
            conn.execute("SELECT 1")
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
            rows = conn.execute("PRAGMA database_list").fetchall()
            return [row[1] for row in rows]
        finally:
            conn.close()

    def list_schemas(self, database: str) -> list[str]:
        """List list schemas.

        Args:
            database: str.

        Returns:
            list[str].
        """
        return ["main"]

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """List list tables.

        Args:
            database: str.
            schema: str.

        Returns:
            list[TableInfo].
        """
        conn = self._get_connection()
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE '\\_%' ESCAPE '\\' "
                "ORDER BY name"
            ).fetchall()

            tables: list[TableInfo] = []
            for row in rows:
                table_name = row[0]
                count_row = conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()
                tables.append(
                    TableInfo(
                        name=table_name,
                        schema=schema,
                        database=database,
                        row_count=count_row[0] if count_row else 0,
                    )
                )
            return tables
        finally:
            conn.close()

    def describe_table(self, database: str, schema: str, table: str) -> list[FieldInfo]:
        """Handle describe table.

        Args:
            database: str.
            schema: str.
            table: str.

        Returns:
            list[FieldInfo].
        """
        conn = self._get_connection()
        try:
            pragma_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            if not pragma_rows:
                raise ConnectorError(
                    f"Table '{table}' not found in SQLite database.",
                    "PRAGMA table_info returned no rows.",
                )

            meta_types = self._get_meta_types(conn, table)
            unique_cols = _get_unique_columns(conn, table)

            text_cols: list[str] = []
            fields: list[FieldInfo] = []
            for row in pragma_rows:
                col_name = row[1]
                raw_type = row[2]
                not_null = bool(row[3])
                is_pk_pragma = bool(row[5])

                meta = meta_types.get(col_name.upper())
                if meta:
                    data_type = meta["data_type"]
                    is_pk = meta["is_primary_key"] or is_pk_pragma
                    is_nullable = meta["is_nullable"] and not not_null
                else:
                    data_type = _map_sqlite_type(raw_type)
                    is_pk = is_pk_pragma
                    is_nullable = not not_null
                    if data_type == "VARCHAR":
                        text_cols.append(col_name)

                fields.append(
                    FieldInfo(
                        name=col_name,
                        data_type=data_type,
                        is_nullable=is_nullable,
                        is_primary_key=is_pk,
                        is_unique=col_name in unique_cols,
                    )
                )

            if text_cols and not meta_types:
                json_cols = detect_json_columns(conn, table, text_cols)
                for f in fields:
                    if f.name in json_cols:
                        f.data_type = "VARIANT"

            return fields
        finally:
            conn.close()


def _get_unique_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Columns covered by a single-column UNIQUE index (declared uniqueness)."""
    unique: set[str] = set()
    try:
        for idx in conn.execute(f'PRAGMA index_list("{table}")').fetchall():
            # index_list columns: seq, name, unique, origin, partial
            if not idx[2]:
                continue
            cols = conn.execute(f'PRAGMA index_info("{idx[1]}")').fetchall()
            if len(cols) == 1:
                unique.add(cols[0][2])
    except Exception:
        pass
    return unique


def detect_json_columns(
    conn: sqlite3.Connection,
    table: str,
    text_columns: list[str],
    sample_size: int = 20,
    threshold: float = 0.8,
) -> set[str]:
    """Sample rows from TEXT columns and return names that contain valid JSON."""
    detected: set[str] = set()
    for col_name in text_columns:
        safe = f'"{col_name}"'
        try:
            rows = conn.execute(
                f'SELECT {safe} FROM "{table}" '
                f"WHERE {safe} IS NOT NULL AND {safe} != '' "
                f"LIMIT {sample_size}",
            ).fetchall()
        except Exception:
            continue
        if not rows:
            continue
        json_count = 0
        for (val,) in rows:
            s = str(val).strip()
            if s and s[0] in ("{", "["):
                try:
                    json.loads(s)
                    json_count += 1
                except (json.JSONDecodeError, ValueError):
                    pass
        if json_count / len(rows) >= threshold:
            detected.add(col_name)
            logger.info(
                "Auto-detected JSON column: %s.%s (%d/%d sampled rows are valid JSON)",
                table,
                col_name,
                json_count,
                len(rows),
            )
    return detected
