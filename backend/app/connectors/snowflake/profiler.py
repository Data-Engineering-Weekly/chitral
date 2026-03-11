"""
SnowflakeProfiler — aggregate statistics over full Snowflake tables.

Runs lightweight COUNT / MIN / MAX / AVG / STDDEV SQL queries against the
complete table (no rows are transferred). The resulting ColumnProfile objects
feed into SnowflakeSynthesizer to configure SDV MultiTableMetadata and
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
        Run aggregate queries against the full table.

        Args:
            database: Snowflake database name.
            schema:   Snowflake schema name.
            table:    Table name.
            column_types: Optional dict mapping column_name -> SynthLayer data_type.
                          If not provided, all columns are treated as VARCHAR.

        Returns:
            TableProfile with one ColumnProfile per column.
        """
        column_types = column_types or {}
        fqn = f'"{database}"."{schema}"."{table}"'

        conn = self._get_connection()
        try:
            # ---- 1. Total row count ----
            row_count_rows = self._execute(conn, f"SELECT COUNT(*) FROM {fqn}")  # noqa: S608
            total_rows: int = row_count_rows[0][0] if row_count_rows else 0

            # ---- 2. Per-column universal aggregates ----
            # Fetch column list from INFORMATION_SCHEMA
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

            columns: list[ColumnProfile] = []
            json_schemas: dict[str, JsonColumnSchema] = {}

            for (col_name, raw_sf_type) in col_rows:
                lb_type = column_types.get(col_name, column_types.get(col_name.upper(), raw_sf_type))

                col_profile = self._profile_column(
                    conn=conn,
                    fqn=fqn,
                    col_name=col_name,
                    lb_type=lb_type,
                    total_rows=total_rows,
                )
                columns.append(col_profile)

                # JSON schema discovery for semi-structured columns
                base_type = lb_type.upper().split("(")[0].strip()
                if (
                    base_type in _JSON_TYPES
                    and col_profile.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - col_profile.null_count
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
        Profile all listed tables sequentially.

        Args:
            column_types_map: Optional dict of table_name -> {col_name -> SynthLayer type}.
        """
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
    # Internal per-column profiling
    # ------------------------------------------------------------------

    def _profile_column(
        self,
        conn: Any,
        fqn: str,
        col_name: str,
        lb_type: str,
        total_rows: int,
    ) -> ColumnProfile:
        safe_col = f'"{col_name}"'

        # Universal aggregates
        null_count = 0
        distinct_count = 0
        if total_rows > 0:
            univ_rows = self._execute(
                conn,
                f"""
                SELECT
                    COUNT_IF({safe_col} IS NULL) AS null_count,
                    COUNT(DISTINCT {safe_col})   AS distinct_count
                FROM {fqn}
                """,  # noqa: S608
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

        # Numerical aggregates
        if _is_numerical(lb_type):
            num_rows = self._execute(
                conn,
                f"""
                SELECT
                    MIN({safe_col})    AS min_val,
                    MAX({safe_col})    AS max_val,
                    AVG({safe_col})    AS mean_val,
                    STDDEV({safe_col}) AS stddev_val
                FROM {fqn}
                """,  # noqa: S608
            )
            if num_rows and num_rows[0][0] is not None:
                profile.min_value = float(num_rows[0][0])
                profile.max_value = float(num_rows[0][1])
                profile.mean_value = float(num_rows[0][2])
                profile.stddev_value = float(num_rows[0][3]) if num_rows[0][3] is not None else None

        # Datetime aggregates
        elif _is_datetime(lb_type):
            dt_rows = self._execute(
                conn,
                f"""
                SELECT
                    MIN({safe_col})::VARCHAR AS min_dt,
                    MAX({safe_col})::VARCHAR AS max_dt
                FROM {fqn}
                """,  # noqa: S608
            )
            if dt_rows and dt_rows[0][0] is not None:
                profile.min_datetime = str(dt_rows[0][0])
                profile.max_datetime = str(dt_rows[0][1])

        # Low-cardinality VARCHAR — fetch top-20 categories
        elif distinct_count <= _CATEGORICAL_MAX_DISTINCT and distinct_count > 0:
            freq_rows = self._execute(
                conn,
                f"""
                SELECT {safe_col}::VARCHAR, COUNT(*) AS freq
                FROM {fqn}
                WHERE {safe_col} IS NOT NULL
                GROUP BY {safe_col}
                ORDER BY freq DESC
                LIMIT 20
                """,  # noqa: S608
            )
            if freq_rows:
                total_non_null = total_rows - null_count
                profile.top_categories = [str(r[0]) for r in freq_rows]
                profile.top_category_freqs = [
                    int(r[1]) / total_non_null if total_non_null > 0 else 0.0
                    for r in freq_rows
                ]

        return profile
