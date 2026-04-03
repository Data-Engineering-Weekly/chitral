"""
SnowflakeProfiler — aggregate statistics over full Snowflake tables.

Runs lightweight COUNT / MIN / MAX / AVG / STDDEV SQL queries against the
complete table (no rows are transferred). The resulting ColumnProfile objects
feed into SDVSynthesizer to configure SDV MultiTableMetadata and
constraints with full-table truth rather than sample-derived estimates.

Privacy guarantee: only aggregate numbers are produced — no row data leaves
Snowflake during profiling.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.connectors.base import ConnectorError
from app.connectors.snowflake.json_flattener import JsonColumnSchema, discover_json_schema


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class ColumnProfile:
    """Full-table statistical profile for a single column."""
    column_name: str
    data_type: str              # SynthLayer field type, e.g. "INTEGER", "VARCHAR"
    total_rows: int
    null_count: int
    null_rate: float            # null_count / total_rows  (0.0 when total_rows == 0)
    distinct_count: int         # COUNT(DISTINCT col) over the full table
    cardinality_ratio: float    # distinct_count / total_rows  (0.0 when total_rows == 0)

    # Numerical columns (INTEGER, FLOAT, DECIMAL)
    min_value: float | None = None
    max_value: float | None = None
    mean_value: float | None = None
    stddev_value: float | None = None

    # Low-cardinality VARCHAR (distinct_count <= 500)
    top_categories: list[str] = field(default_factory=list)
    top_category_freqs: list[float] = field(default_factory=list)

    # Datetime columns (DATE, TIMESTAMP)
    min_datetime: str | None = None   # ISO 8601 string
    max_datetime: str | None = None


@dataclass
class TableProfile:
    """Aggregate-level profile for a full table."""
    table_name: str
    schema_name: str
    database: str
    total_rows: int
    columns: list[ColumnProfile]
    json_schemas: dict[str, JsonColumnSchema] = field(default_factory=dict)

    def get_column(self, name: str) -> ColumnProfile | None:
        for col in self.columns:
            if col.column_name.upper() == name.upper():
                return col
        return None


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Profiler
# ---------------------------------------------------------------------------

# SynthLayer types that are numerical
_NUMERICAL_TYPES = {"INTEGER", "BIGINT", "FLOAT", "DECIMAL", "NUMBER", "INT", "DOUBLE", "REAL"}

# SynthLayer types that are datetime
_DATETIME_TYPES = {"DATE", "TIMESTAMP", "DATETIME", "TIMESTAMP_NTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ"}

# Maximum distinct count to still fetch top-N categories
_CATEGORICAL_MAX_DISTINCT = 500

# SynthLayer types that represent JSON / semi-structured data
_JSON_TYPES = {"JSON", "VARIANT", "OBJECT", "ARRAY"}

# Low-cardinality JSON blobs are kept as categorical — no flattening needed
_JSON_CATEGORICAL_THRESHOLD = 50


def _is_numerical(data_type: str) -> bool:
    base = data_type.upper().split("(")[0].strip()
    return base in _NUMERICAL_TYPES


def _is_datetime(data_type: str) -> bool:
    base = data_type.upper().split("(")[0].strip()
    return base in _DATETIME_TYPES


class SnowflakeProfiler:
    """
    Runs aggregate SQL queries against the full Snowflake table to produce
    ColumnProfile objects used to configure SDV metadata and constraints.

    All queries use INFORMATION_SCHEMA or SELECT aggregates — never SELECT *.
    No credential persistence; close connection in finally block.
    """

    def __init__(self, config: Any) -> None:
        """
        config: SnowflakeConfig dataclass from app.connectors.snowflake.client
        Accepting Any to avoid circular import; duck-typed at runtime.
        """
        self._config = config

    # ------------------------------------------------------------------
    # Internal helpers (mirrors SnowflakeConnector pattern)
    # ------------------------------------------------------------------

    def _get_connection(self) -> Any:
        try:
            import snowflake.connector
        except ImportError as e:
            raise ConnectorError(
                "Snowflake connector is not installed. Run: uv sync --extra connectors",
                str(e),
            )

        params: dict[str, Any] = {
            "account": self._config.account,
            "user": self._config.user,
            "password": self._config.password,
            "warehouse": self._config.warehouse,
            "login_timeout": 10,
            "network_timeout": 60,
        }
        if self._config.role:
            params["role"] = self._config.role
        if self._config.database:
            params["database"] = self._config.database

        try:
            return snowflake.connector.connect(**params)
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to Snowflake for profiling.",
                str(exc),
            ) from exc

    def _execute(self, conn: Any, sql: str, params: dict | None = None) -> list[tuple]:
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params or {})
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError(
                "Profile query failed.",
                str(exc),
            ) from exc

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
        """
        Run aggregate queries against the full table using batched SQL
        to minimize round-trips.

        Args:
            database: Snowflake database name.
            schema:   Snowflake schema name.
            table:    Table name.
            column_types: Optional dict mapping column_name -> SynthLayer data_type.
                          If not provided, Snowflake DATA_TYPE is used.

        Returns:
            TableProfile with one ColumnProfile per column.
        """
        column_types = column_types or {}
        fqn = f'"{database}"."{schema}"."{table}"'

        conn = self._get_connection()
        try:
            row_count_rows = self._execute(conn, f"SELECT COUNT(*) FROM {fqn}")  # noqa: S608
            total_rows: int = row_count_rows[0][0] if row_count_rows else 0

            col_rows = self._execute(
                conn,
                f"""
                SELECT COLUMN_NAME, DATA_TYPE
                FROM "{database}".INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = %(schema)s
                  AND TABLE_NAME   = %(table)s
                ORDER BY ORDINAL_POSITION
                """,  # noqa: S608
                {"schema": schema.upper(), "table": table.upper()},
            )

            col_info: list[tuple[str, str]] = []
            for col_name, raw_sf_type in col_rows:
                lb_type = column_types.get(
                    col_name, column_types.get(col_name.upper(), raw_sf_type),
                )
                col_info.append((col_name, lb_type))

            if total_rows == 0:
                columns = [
                    ColumnProfile(
                        column_name=name, data_type=lb_type, total_rows=0,
                        null_count=0, null_rate=0.0, distinct_count=0,
                        cardinality_ratio=0.0,
                    )
                    for name, lb_type in col_info
                ]
                return TableProfile(
                    table_name=table, schema_name=schema, database=database,
                    total_rows=0, columns=columns,
                )

            # -- Batch 1: null counts + distinct counts for ALL columns --
            univ_parts: list[str] = []
            for col_name, _ in col_info:
                safe = f'"{col_name}"'
                univ_parts.append(f'COUNT_IF({safe} IS NULL)')
                univ_parts.append(f'COUNT(DISTINCT {safe})')

            univ_row = self._execute(
                conn,
                f"SELECT {', '.join(univ_parts)} FROM {fqn}",  # noqa: S608
            )[0]

            profiles: dict[str, ColumnProfile] = {}
            for i, (col_name, lb_type) in enumerate(col_info):
                null_count = int(univ_row[i * 2] or 0)
                distinct_count = int(univ_row[i * 2 + 1] or 0)
                profiles[col_name] = ColumnProfile(
                    column_name=col_name,
                    data_type=lb_type,
                    total_rows=total_rows,
                    null_count=null_count,
                    null_rate=null_count / total_rows,
                    distinct_count=distinct_count,
                    cardinality_ratio=distinct_count / total_rows,
                )

            # -- Batch 2: numeric stats (min/max/avg/stddev) --
            numeric_cols = [
                name for name, lb_type in col_info if _is_numerical(lb_type)
            ]
            if numeric_cols:
                num_parts: list[str] = []
                for col_name in numeric_cols:
                    safe = f'"{col_name}"'
                    num_parts.extend([
                        f'MIN({safe})', f'MAX({safe})',
                        f'AVG({safe})', f'STDDEV({safe})',
                    ])
                num_row = self._execute(
                    conn,
                    f"SELECT {', '.join(num_parts)} FROM {fqn}",  # noqa: S608
                )[0]

                for i, col_name in enumerate(numeric_cols):
                    p = profiles[col_name]
                    offset = i * 4
                    if num_row[offset] is not None:
                        p.min_value = float(num_row[offset])
                        p.max_value = float(num_row[offset + 1])
                        p.mean_value = float(num_row[offset + 2])
                        p.stddev_value = (
                            float(num_row[offset + 3])
                            if num_row[offset + 3] is not None
                            else None
                        )

            # -- Batch 3: datetime stats (min/max) --
            datetime_cols = [
                name for name, lb_type in col_info if _is_datetime(lb_type)
            ]
            if datetime_cols:
                dt_parts: list[str] = []
                for col_name in datetime_cols:
                    safe = f'"{col_name}"'
                    dt_parts.extend([
                        f'MIN({safe})::VARCHAR', f'MAX({safe})::VARCHAR',
                    ])
                dt_row = self._execute(
                    conn,
                    f"SELECT {', '.join(dt_parts)} FROM {fqn}",  # noqa: S608
                )[0]

                for i, col_name in enumerate(datetime_cols):
                    p = profiles[col_name]
                    offset = i * 2
                    if dt_row[offset] is not None:
                        p.min_datetime = str(dt_row[offset])
                        p.max_datetime = str(dt_row[offset + 1])

            # -- Per-column: categorical top-N (requires GROUP BY) --
            for col_name, _ in col_info:
                p = profiles[col_name]
                effective_type = p.data_type
                if (
                    not _is_numerical(effective_type)
                    and not _is_datetime(effective_type)
                    and 0 < p.distinct_count <= _CATEGORICAL_MAX_DISTINCT
                ):
                    safe = f'"{col_name}"'
                    freq_rows = self._execute(
                        conn,
                        f"SELECT {safe}::VARCHAR, COUNT(*) AS freq "
                        f"FROM {fqn} "
                        f"WHERE {safe} IS NOT NULL "
                        f"GROUP BY {safe} "
                        f"ORDER BY freq DESC "
                        f"LIMIT 20",  # noqa: S608
                    )
                    if freq_rows:
                        total_non_null = total_rows - p.null_count
                        p.top_categories = [str(r[0]) for r in freq_rows]
                        p.top_category_freqs = [
                            int(r[1]) / total_non_null if total_non_null > 0 else 0.0
                            for r in freq_rows
                        ]

            # -- JSON schema discovery --
            columns = [profiles[name] for name, _ in col_info]
            json_schemas: dict[str, JsonColumnSchema] = {}

            for col_name, lb_type in col_info:
                p = profiles[col_name]
                base_type = lb_type.upper().split("(")[0].strip()
                if (
                    base_type in _JSON_TYPES
                    and p.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - p.null_count
                    if total_json_rows > 0:
                        try:
                            js = discover_json_schema(
                                conn=conn,
                                fqn=fqn,
                                json_col=col_name,
                                total_json_rows=total_json_rows,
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
        """
        Profile listed tables concurrently (up to 4 at a time).

        Args:
            column_types_map: Optional dict of table_name -> {col_name -> SynthLayer type}.
        """
        column_types_map = column_types_map or {}
        if len(table_names) <= 1:
            return [
                self.profile_table(
                    database=database, schema=schema, table=table,
                    column_types=column_types_map.get(table),
                )
                for table in table_names
            ]

        from concurrent.futures import ThreadPoolExecutor, as_completed

        max_workers = min(len(table_names), 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_table = {
                pool.submit(
                    self.profile_table,
                    database=database, schema=schema, table=table,
                    column_types=column_types_map.get(table),
                ): table
                for table in table_names
            }
            results: dict[str, TableProfile] = {}
            for future in as_completed(future_to_table):
                table = future_to_table[future]
                results[table] = future.result()

        return [results[t] for t in table_names]
