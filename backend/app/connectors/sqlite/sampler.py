"""
SQLiteSampler — fetches a representative row sample from SQLite tables.

Mirrors SnowflakeSampler but uses SQLite-compatible SQL. Returns the same
TableSample dataclass so the Synthesizer works unchanged.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

import pandas as pd

from app.connectors.base import ConnectorError
from app.connectors.snowflake.json_flattener import flatten_json_column
from app.connectors.snowflake.sampler import TableSample, _extract_json_samples

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema


class SQLiteSampler:
    """
    Fetches row samples from SQLite tables using ORDER BY RANDOM().
    """

    def __init__(self, config: Any) -> None:
        self._config = config

    def _get_connection(self) -> sqlite3.Connection:
        try:
            return sqlite3.connect(self._config.db_path)
        except Exception as exc:
            raise ConnectorError(
                "Could not open SQLite database for sampling.",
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
        conn = self._get_connection()
        try:
            sql = f'SELECT * FROM "{table}" ORDER BY RANDOM() LIMIT ?'
            try:
                df = pd.read_sql_query(sql, conn, params=(max_rows,))
            except Exception as exc:
                raise ConnectorError(
                    f"Failed to sample table '{table}'.",
                    str(exc),
                ) from exc

            if df.empty:
                raise ConnectorError(
                    f"Table '{table}' has no rows to sample. "
                    "Synthetic data generation requires at least 1 row.",
                    "DataFrame is empty after sampling.",
                )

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
