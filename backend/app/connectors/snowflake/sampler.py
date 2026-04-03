"""
SnowflakeSampler — fetches a representative row sample for SDV training.

The sample is held in-memory for the duration of the synthesis job and
discarded (del'd) immediately after HMASynthesizer.fit() completes.
No row data is ever persisted to disk or the database.
"""
from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pandas as pd

from app.connectors.base import ConnectorError
from app.connectors.snowflake.json_flattener import flatten_json_column

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema


@dataclass
class TableSample:
    """In-memory row sample for a single table. Never persisted."""
    table_name: str
    schema_name: str
    database: str
    data: pd.DataFrame   # real rows — in-memory only
    json_schemas: dict[str, "JsonColumnSchema"] = field(default_factory=dict)
    json_samples: dict[str, list[dict]] = field(default_factory=dict)


class SnowflakeSampler:
    """
    Fetches representative row samples from Snowflake tables using
    TABLESAMPLE SYSTEM for efficiency on large tables, with a random-order
    fallback when TABLESAMPLE yields too few rows.
    """

    # If TABLESAMPLE returns < this fraction of the requested rows, fall back
    _TABLESAMPLE_FALLBACK_THRESHOLD = 0.8

    def __init__(self, config: Any) -> None:
        self._config = config

    # ------------------------------------------------------------------
    # Internal helpers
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
            "network_timeout": 120,
        }
        if self._config.role:
            params["role"] = self._config.role
        if self._config.database:
            params["database"] = self._config.database

        try:
            return snowflake.connector.connect(**params)
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to Snowflake for sampling.",
                str(exc),
            ) from exc

    def _execute_df(self, conn: Any, sql: str, params: dict | None = None) -> pd.DataFrame:
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params or {})
            cols = [desc[0] for desc in cursor.description]
            rows = cursor.fetchall()
            return pd.DataFrame(rows, columns=cols)
        except Exception as exc:
            raise ConnectorError(
                "Sample query failed.",
                str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def sample_table(
        self,
        database: str,
        schema: str,
        table: str,
        max_rows: int = 10_000,
        estimated_row_count: int | None = None,
        json_schemas: dict[str, "JsonColumnSchema"] | None = None,
    ) -> TableSample:
        """
        Fetch up to max_rows rows from the given table.

        Strategy:
          1. Use TABLESAMPLE SYSTEM({pct}) for large tables (fast block sampling).
          2. If result has fewer than 80% of requested rows, fall back to
             SELECT … ORDER BY RANDOM() LIMIT {max_rows}.

        Args:
            estimated_row_count: If provided, used to compute the TABLESAMPLE
                                 percentage. If None, falls back directly to
                                 ORDER BY RANDOM().
        """
        fqn = f'"{database}"."{schema}"."{table}"'

        conn = self._get_connection()
        try:
            df: pd.DataFrame | None = None

            # ---- Try TABLESAMPLE when we have an estimated count ----
            if estimated_row_count and estimated_row_count > max_rows:
                pct = min((max_rows / estimated_row_count) * 100 * 1.2, 100.0)  # 20% buffer
                ts_sql = f"SELECT * FROM {fqn} TABLESAMPLE SYSTEM ({pct:.4f}) LIMIT %(limit)s"  # noqa: S608
                try:
                    df = self._execute_df(conn, ts_sql, {"limit": max_rows})
                except ConnectorError:
                    df = None  # TABLESAMPLE failed; fall through to ORDER BY RANDOM()

            # ---- Fall back to ORDER BY RANDOM() ----
            need_fallback = (
                df is None
                or len(df) < int(max_rows * self._TABLESAMPLE_FALLBACK_THRESHOLD)
            )
            if need_fallback:
                rand_sql = f"SELECT * FROM {fqn} ORDER BY RANDOM() LIMIT %(limit)s"  # noqa: S608
                df = self._execute_df(conn, rand_sql, {"limit": max_rows})

            if df is None or df.empty:
                raise ConnectorError(
                    f"Table '{table}' has no rows to sample. "
                    "Synthetic data generation requires at least 1 row.",
                    "DataFrame is empty after sampling.",
                )

            # Preserve raw JSON samples for LLM few-shot prompting,
            # then flatten for SDV.
            applied_schemas: dict[str, "JsonColumnSchema"] = {}
            raw_json_samples: dict[str, list[dict]] = {}
            if json_schemas:
                for col_name, js in json_schemas.items():
                    if col_name in df.columns and js.fields:
                        raw_json_samples[col_name] = _extract_json_samples(df, col_name)
                        df = flatten_json_column(df, js)
                        applied_schemas[col_name] = js

            return TableSample(
                table_name=table,
                schema_name=schema,
                database=database,
                data=df,
                json_schemas=applied_schemas,
                json_samples=raw_json_samples,
            )
        finally:
            conn.close()

    def sample_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        max_rows: int = 10_000,
        row_counts: dict[str, int] | None = None,
        json_schemas_map: dict[str, dict[str, "JsonColumnSchema"]] | None = None,
    ) -> list[TableSample]:
        """
        Sample listed tables concurrently (up to 4 at a time).

        Args:
            row_counts: Optional dict of table_name -> estimated_row_count
                        used to tune the TABLESAMPLE percentage per table.
            json_schemas_map: Optional dict of table_name -> {col_name -> JsonColumnSchema}.
                              JSON columns are flattened into virtual columns post-sample.
        """
        row_counts = row_counts or {}
        json_schemas_map = json_schemas_map or {}
        if len(table_names) <= 1:
            return [
                self.sample_table(
                    database=database, schema=schema, table=table,
                    max_rows=max_rows,
                    estimated_row_count=row_counts.get(table),
                    json_schemas=json_schemas_map.get(table),
                )
                for table in table_names
            ]

        from concurrent.futures import ThreadPoolExecutor, as_completed

        max_workers = min(len(table_names), 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_table = {
                pool.submit(
                    self.sample_table,
                    database=database, schema=schema, table=table,
                    max_rows=max_rows,
                    estimated_row_count=row_counts.get(table),
                    json_schemas=json_schemas_map.get(table),
                ): table
                for table in table_names
            }
            results: dict[str, TableSample] = {}
            for future in as_completed(future_to_table):
                table = future_to_table[future]
                results[table] = future.result()

        return [results[t] for t in table_names]


def _extract_json_samples(
    df: pd.DataFrame, col_name: str, max_samples: int = 5,
) -> list[dict]:
    """Extract a few raw JSON dicts from a column before flattening."""
    samples: list[dict] = []
    for val in df[col_name].dropna().head(max_samples):
        try:
            parsed = _json.loads(val) if isinstance(val, str) else val
            if isinstance(parsed, dict):
                samples.append(parsed)
        except (ValueError, TypeError):
            continue
    return samples
