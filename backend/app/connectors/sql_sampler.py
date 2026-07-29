"""Shared row-sampling logic for SQL-backed connectors (Postgres, MySQL, SQLite)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING, Any

import pandas as pd

from app.connectors.base import ConnectorError
from app.connectors.snowflake.sampler import TableSample, _extract_json_samples

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema


class SqlTableSampler(ABC):
    """Fetch random row samples from a SQL table for LLM few-shot JSON prompting."""

    @abstractmethod
    def _connect(self, database: str) -> Any:
        """Open a read connection for ``database``."""

    @abstractmethod
    def _quote_fqn(self, schema: str, table: str) -> str:
        """Return a fully qualified, quoted table identifier."""

    @abstractmethod
    def _random_order(self) -> str:
        """Return the dialect-specific random ordering expression (e.g. ``RANDOM()``)."""

    @abstractmethod
    def _limit_placeholder(self) -> str:
        """Return the parameter placeholder for LIMIT (``%s`` or ``?``)."""

    def _resolve_schema(self, schema: str, database: str) -> str:
        """Normalize schema name before quoting (override when needed)."""
        return schema

    def sample_table(
        self,
        database: str,
        schema: str,
        table: str,
        max_rows: int = 10_000,
        estimated_row_count: int | None = None,
        json_schemas: dict[str, JsonColumnSchema] | None = None,
    ) -> TableSample:
        """Fetch up to ``max_rows`` random rows from a single table.

        Args:
            database: Catalog/database name passed through to ``TableSample``.
            schema: Schema/namespace for the table.
            table: Table name.
            max_rows: Maximum rows to fetch.
            estimated_row_count: Optional hint (unused; kept for API parity).
            json_schemas: Optional JSON column schemas for few-shot extraction.

        Returns:
            A ``TableSample`` with the sampled DataFrame and any JSON sidecars.

        Raises:
            ConnectorError: When sampling fails or the table is empty.
        """
        del estimated_row_count  # reserved for future stratified sampling
        schema = self._resolve_schema(schema, database)
        fqn = self._quote_fqn(schema, table)
        conn = self._connect(database)
        try:
            sql = (
                f"SELECT * FROM {fqn} ORDER BY {self._random_order()} "
                f"LIMIT {self._limit_placeholder()}"
            )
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

            applied_schemas: dict[str, JsonColumnSchema] = {}
            raw_json_samples: dict[str, list[dict]] = {}
            if json_schemas:
                for col_name, js in json_schemas.items():
                    if col_name in df.columns and js.fields:
                        raw_json_samples[col_name] = _extract_json_samples(df, col_name)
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
        json_schemas_map: dict[str, dict[str, JsonColumnSchema]] | None = None,
    ) -> list[TableSample]:
        """Sample multiple tables, preserving request order.

        Args:
            database: Catalog/database name.
            schema: Schema/namespace shared by all tables.
            table_names: Tables to sample.
            max_rows: Per-table row cap.
            row_counts: Optional estimated counts keyed by table name.
            json_schemas_map: Per-table JSON schema maps.

        Returns:
            One ``TableSample`` per requested table, in the same order.
        """
        row_counts = row_counts or {}
        json_schemas_map = json_schemas_map or {}
        if len(table_names) <= 1:
            return [
                self.sample_table(
                    database=database,
                    schema=schema,
                    table=table,
                    max_rows=max_rows,
                    estimated_row_count=row_counts.get(table),
                    json_schemas=json_schemas_map.get(table),
                )
                for table in table_names
            ]

        max_workers = min(len(table_names), 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_table = {
                pool.submit(
                    self.sample_table,
                    database=database,
                    schema=schema,
                    table=table,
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
