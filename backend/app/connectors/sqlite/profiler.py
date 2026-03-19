"""
SQLiteProfiler — aggregate statistics over SQLite tables.

Mirrors SnowflakeProfiler but uses SQLite-compatible SQL. Returns the same
TableProfile / ColumnProfile dataclasses so the Synthesizer works unchanged.

When a _synthlayer_column_types metadata table exists (created by
import_csv_to_sqlite.py), original Snowflake types are used for type-aware
profiling. Otherwise SQLite type affinities are mapped.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
from typing import Any

from app.connectors.base import ConnectorError
from app.connectors.snowflake.profiler import ColumnProfile, TableProfile
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo

logger = logging.getLogger(__name__)

_META_TABLE = "_synthlayer_column_types"

_NUMERICAL_TYPES = {"INTEGER", "BIGINT", "FLOAT", "DECIMAL", "NUMBER", "INT", "DOUBLE", "REAL"}
_DATETIME_TYPES = {"DATE", "TIMESTAMP", "DATETIME", "TIMESTAMP_NTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ"}
_JSON_TYPES = {"JSON", "VARIANT", "OBJECT", "ARRAY"}

_CATEGORICAL_MAX_DISTINCT = 500
_JSON_CATEGORICAL_THRESHOLD = 50
_TOP_VALUES_LIMIT = 20
_DEFAULT_MAX_DEPTH = 3
_DEFAULT_MIN_PRESENCE_RATE = 0.01
_DEFAULT_MAX_VIRTUAL_COLS = 50
_LOW_CARDINALITY_THRESHOLD = 500


def _is_numerical(data_type: str) -> bool:
    return data_type.upper().split("(")[0].strip() in _NUMERICAL_TYPES


def _is_datetime(data_type: str) -> bool:
    return data_type.upper().split("(")[0].strip() in _DATETIME_TYPES


def _is_json(data_type: str) -> bool:
    return data_type.upper().split("(")[0].strip() in _JSON_TYPES


class SQLiteProfiler:
    """
    Runs aggregate SQL queries against a SQLite database to produce
    ColumnProfile / TableProfile objects identical to SnowflakeProfiler output.
    """

    def __init__(self, config: Any) -> None:
        self._config = config

    def _get_connection(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self._config.db_path)
            conn.row_factory = sqlite3.Row
            return conn
        except Exception as exc:
            raise ConnectorError(
                "Could not open SQLite database for profiling.",
                str(exc),
            ) from exc

    def _execute(self, conn: sqlite3.Connection, sql: str) -> list[tuple]:
        try:
            cursor = conn.execute(sql)
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError("Profile query failed.", str(exc)) from exc

    def _has_meta_table(self, conn: sqlite3.Connection) -> bool:
        cursor = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
            (_META_TABLE,),
        )
        return cursor.fetchone()[0] > 0

    def _get_column_types(
        self, conn: sqlite3.Connection, table: str,
    ) -> dict[str, str]:
        """Return {col_name: data_type} from metadata or PRAGMA.

        When no metadata table exists and a TEXT column appears to contain JSON
        (sampled from the first few non-null rows), it is reported as VARIANT so
        the profiler and synthesizer treat it as semi-structured data.
        """
        col_types: dict[str, str] = {}

        if self._has_meta_table(conn):
            rows = conn.execute(
                f"SELECT column_name, data_type FROM {_META_TABLE} WHERE table_name = ?",
                (table,),
            ).fetchall()
            for row in rows:
                col_types[row[0]] = row[1]
            if col_types:
                return col_types

        pragma_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        sqlite_type_map = {
            "INTEGER": "INTEGER", "INT": "INTEGER", "REAL": "FLOAT",
            "FLOAT": "FLOAT", "DOUBLE": "FLOAT", "NUMERIC": "DECIMAL",
            "BOOLEAN": "BOOLEAN", "BLOB": "BINARY",
        }
        text_cols: list[str] = []
        for row in pragma_rows:
            raw = row[2].upper().split("(")[0].strip() if row[2] else "TEXT"
            mapped = sqlite_type_map.get(raw, "VARCHAR")
            col_types[row[1]] = mapped
            if mapped == "VARCHAR":
                text_cols.append(row[1])

        if text_cols:
            json_cols = self._detect_json_columns(conn, table, text_cols)
            for col_name in json_cols:
                col_types[col_name] = "VARIANT"

        return col_types

    def _detect_json_columns(
        self,
        conn: sqlite3.Connection,
        table: str,
        text_columns: list[str],
        sample_size: int = 20,
        threshold: float = 0.8,
    ) -> list[str]:
        """Sample a few non-null rows per TEXT column and check for valid JSON.

        A column is classified as JSON if >= *threshold* of sampled non-null
        values are valid JSON objects or arrays.
        """
        detected: list[str] = []
        for col_name in text_columns:
            safe = f'"{col_name}"'
            try:
                rows = conn.execute(
                    f"SELECT {safe} FROM \"{table}\" "
                    f"WHERE {safe} IS NOT NULL AND {safe} != '' "
                    f"LIMIT {sample_size}",
                ).fetchall()
            except Exception:  # noqa: BLE001
                continue

            if not rows:
                continue

            json_count = 0
            for (val,) in rows:
                s = str(val).strip()
                if s and s[0] in ('{', '['):
                    try:
                        json.loads(s)
                        json_count += 1
                    except (json.JSONDecodeError, ValueError):
                        pass

            if json_count / len(rows) >= threshold:
                detected.append(col_name)
                logger.info(
                    "Auto-detected JSON column: %s.%s (%d/%d sampled rows are valid JSON)",
                    table, col_name, json_count, len(rows),
                )

        return detected

    def _has_json_support(self, conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("SELECT json('{}')").fetchone()
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def profile_table(
        self,
        database: str,
        schema: str,
        table: str,
        column_types: dict[str, str] | None = None,
    ) -> TableProfile:
        column_types = column_types or {}
        conn = self._get_connection()
        try:
            row_count_rows = self._execute(conn, f'SELECT COUNT(*) FROM "{table}"')
            total_rows: int = row_count_rows[0][0] if row_count_rows else 0

            db_col_types = self._get_column_types(conn, table)
            for k, v in db_col_types.items():
                if k not in column_types:
                    column_types[k] = v

            pragma_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()

            columns: list[ColumnProfile] = []
            json_schemas: dict[str, JsonColumnSchema] = {}
            has_json = self._has_json_support(conn)

            for prow in pragma_rows:
                col_name = prow[1]
                lb_type = column_types.get(col_name, column_types.get(col_name.upper(), "VARCHAR"))

                col_profile = self._profile_column(
                    conn=conn,
                    table=table,
                    col_name=col_name,
                    lb_type=lb_type,
                    total_rows=total_rows,
                )
                columns.append(col_profile)

                base_type = lb_type.upper().split("(")[0].strip()
                if (
                    has_json
                    and base_type in _JSON_TYPES
                    and col_profile.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - col_profile.null_count
                    if total_json_rows > 0:
                        try:
                            js = self._discover_json_schema(
                                conn, table, col_name, total_json_rows,
                            )
                            if js.fields:
                                json_schemas[col_name] = js
                        except ConnectorError:
                            logger.warning(
                                "JSON schema discovery failed for %s.%s; "
                                "falling back to categorical.",
                                table, col_name,
                            )

            return TableProfile(
                table_name=table,
                schema_name=schema,
                database=database,
                total_rows=total_rows,
                columns=columns,
                json_schemas=json_schemas,
            )
        finally:
            conn.close()

    def profile_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        column_types_map: dict[str, dict[str, str]] | None = None,
    ) -> list[TableProfile]:
        column_types_map = column_types_map or {}
        return [
            self.profile_table(
                database=database,
                schema=schema,
                table=table,
                column_types=column_types_map.get(table),
            )
            for table in table_names
        ]

    # ------------------------------------------------------------------
    # Per-column profiling
    # ------------------------------------------------------------------

    def _profile_column(
        self,
        conn: sqlite3.Connection,
        table: str,
        col_name: str,
        lb_type: str,
        total_rows: int,
    ) -> ColumnProfile:
        safe_col = f'"{col_name}"'

        null_count = 0
        distinct_count = 0
        if total_rows > 0:
            univ_rows = self._execute(
                conn,
                f'SELECT '
                f'  SUM(CASE WHEN {safe_col} IS NULL THEN 1 ELSE 0 END), '
                f'  COUNT(DISTINCT {safe_col}) '
                f'FROM "{table}"',
            )
            if univ_rows:
                null_count = int(univ_rows[0][0] or 0)
                distinct_count = int(univ_rows[0][1] or 0)

        null_rate = null_count / total_rows if total_rows > 0 else 0.0
        cardinality_ratio = distinct_count / total_rows if total_rows > 0 else 0.0

        profile = ColumnProfile(
            column_name=col_name,
            data_type=lb_type,
            total_rows=total_rows,
            null_count=null_count,
            null_rate=null_rate,
            distinct_count=distinct_count,
            cardinality_ratio=cardinality_ratio,
        )

        if total_rows == 0:
            return profile

        profiled_numeric = False
        if _is_numerical(lb_type):
            num_rows = self._execute(
                conn,
                f'SELECT '
                f'  MIN({safe_col}), MAX({safe_col}), AVG({safe_col}), '
                f'  AVG({safe_col} * {safe_col}) '
                f'FROM "{table}" '
                f'WHERE {safe_col} IS NOT NULL',
            )
            if num_rows and num_rows[0][0] is not None:
                try:
                    profile.min_value = float(num_rows[0][0])
                    profile.max_value = float(num_rows[0][1])
                    profile.mean_value = float(num_rows[0][2])
                    avg_val = float(num_rows[0][2])
                    avg_sq = float(num_rows[0][3])
                    variance = avg_sq - avg_val * avg_val
                    profile.stddev_value = math.sqrt(max(variance, 0.0))
                    profiled_numeric = True
                except (ValueError, TypeError):
                    logger.warning(
                        "Column %s.%s is typed %s but contains non-numeric data; "
                        "falling back to categorical profiling.",
                        table, col_name, lb_type,
                    )
                    profile.data_type = "VARCHAR"
                    lb_type = "VARCHAR"

        if not profiled_numeric and _is_datetime(lb_type):
            dt_rows = self._execute(
                conn,
                f'SELECT MIN({safe_col}), MAX({safe_col}) FROM "{table}"',
            )
            if dt_rows and dt_rows[0][0] is not None:
                profile.min_datetime = str(dt_rows[0][0])
                profile.max_datetime = str(dt_rows[0][1])

        elif not profiled_numeric and not _is_datetime(lb_type):
            if distinct_count <= _CATEGORICAL_MAX_DISTINCT and distinct_count > 0:
                freq_rows = self._execute(
                    conn,
                    f'SELECT CAST({safe_col} AS TEXT), COUNT(*) AS freq '
                    f'FROM "{table}" '
                    f'WHERE {safe_col} IS NOT NULL '
                    f'GROUP BY {safe_col} '
                    f'ORDER BY freq DESC '
                    f'LIMIT 20',
                )
                if freq_rows:
                    total_non_null = total_rows - null_count
                    profile.top_categories = [str(r[0]) for r in freq_rows]
                    profile.top_category_freqs = [
                        int(r[1]) / total_non_null if total_non_null > 0 else 0.0
                        for r in freq_rows
                    ]

        return profile

    # ------------------------------------------------------------------
    # JSON schema discovery (SQLite json_each/json_tree)
    # ------------------------------------------------------------------

    def _discover_json_schema(
        self,
        conn: sqlite3.Connection,
        table: str,
        json_col: str,
        total_json_rows: int,
    ) -> JsonColumnSchema:
        """Discover JSON key paths using SQLite's json_tree function."""
        safe_col = f'"{json_col}"'

        discovery_sql = (
            f'SELECT '
            f'  jt.fullkey, jt.type, COUNT(*) AS occ, COUNT(DISTINCT jt.value) AS dist '
            f'FROM "{table}", json_tree({safe_col}) jt '
            f'WHERE jt.type NOT IN ("object", "array") '
            f'  AND {safe_col} IS NOT NULL '
            f'GROUP BY jt.fullkey, jt.type '
            f'ORDER BY occ DESC '
            f'LIMIT 200'
        )

        try:
            rows = conn.execute(discovery_sql).fetchall()
        except Exception as exc:
            raise ConnectorError(
                f"JSON schema discovery failed for column '{json_col}'.",
                str(exc),
            ) from exc

        if not rows:
            return JsonColumnSchema(
                column_name=json_col, total_json_rows=total_json_rows, fields=[],
            )

        sqlite_type_map = {
            "text": "string", "integer": "number", "real": "number",
            "true": "boolean", "false": "boolean", "null": "string",
        }

        path_info: dict[str, dict[str, Any]] = {}
        for fullkey, jtype, occ, dist in rows:
            key_path = str(fullkey).lstrip("$.").replace("[", "").replace("]", "")
            if not key_path or key_path.count(".") + 1 > _DEFAULT_MAX_DEPTH:
                continue

            vtype = sqlite_type_map.get(str(jtype).lower(), "string")
            if key_path in path_info:
                existing = path_info[key_path]
                existing["occ"] += int(occ)
                existing["dist"] = max(existing["dist"], int(dist))
                if existing["vtype"] != vtype:
                    existing["vtype"] = "mixed"
            else:
                path_info[key_path] = {"vtype": vtype, "occ": int(occ), "dist": int(dist)}

        qualified: list[tuple[str, dict[str, Any]]] = []
        for kp, info in path_info.items():
            pr = info["occ"] / total_json_rows
            if pr >= _DEFAULT_MIN_PRESENCE_RATE:
                info["presence_rate"] = pr
                qualified.append((kp, info))

        qualified.sort(key=lambda x: x[1]["presence_rate"], reverse=True)
        qualified = qualified[:_DEFAULT_MAX_VIRTUAL_COLS]

        fields: list[JsonFieldInfo] = []
        for kp, info in qualified:
            top_values: list[str] = []
            top_freqs: list[float] = []

            if info["dist"] <= _LOW_CARDINALITY_THRESHOLD:
                top_values, top_freqs = self._fetch_top_json_values(
                    conn, table, json_col, kp, info["occ"],
                )

            fields.append(JsonFieldInfo(
                key_path=kp,
                value_type=info["vtype"],
                presence_rate=info["presence_rate"],
                distinct_count=info["dist"],
                top_values=top_values,
                top_freqs=top_freqs,
            ))

        return JsonColumnSchema(
            column_name=json_col,
            total_json_rows=total_json_rows,
            fields=fields,
        )

    def _fetch_top_json_values(
        self,
        conn: sqlite3.Connection,
        table: str,
        json_col: str,
        key_path: str,
        total_occurrences: int,
    ) -> tuple[list[str], list[float]]:
        safe_col = f'"{json_col}"'
        json_path = "$." + key_path

        sql = (
            f"SELECT json_extract({safe_col}, '{json_path}') AS val, COUNT(*) AS freq "
            f'FROM "{table}" '
            f"WHERE json_extract({safe_col}, '{json_path}') IS NOT NULL "
            f"GROUP BY val ORDER BY freq DESC LIMIT {_TOP_VALUES_LIMIT}"
        )
        try:
            rows = conn.execute(sql).fetchall()
        except Exception:  # noqa: BLE001
            logger.warning("Failed to fetch top values for %s.%s", json_col, key_path)
            return [], []

        if not rows or total_occurrences <= 0:
            return [], []

        top_values = [str(r[0]) for r in rows]
        top_freqs = [int(r[1]) / total_occurrences for r in rows]
        return top_values, top_freqs
