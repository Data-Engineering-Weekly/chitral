"""
MongoDBSampler — fetches a small document sample from MongoDB collections.

Mirrors SnowflakeSampler / PostgresSampler and returns the same TableSample
dataclass. Documents are flattened to top-level columns; nested values are
JSON-serialized for DataFrame compatibility.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from app.connectors.base import ConnectorError
from app.connectors.mongodb.client import MongoDBConfig, resolve_mongodb_schema
from app.connectors.snowflake.sampler import TableSample, _extract_json_samples

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema


def _serialize_value(value: Any) -> Any:
    """Convert BSON values into pandas-friendly Python scalars."""
    if value is None:
        return None
    type_name = type(value).__name__
    if type_name == "ObjectId":
        return str(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    if type_name == "Decimal128":
        return float(str(value))
    if type_name == "Binary" or isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return str(value)


def _docs_to_dataframe(docs: list[dict]) -> pd.DataFrame:
    if not docs:
        return pd.DataFrame()
    rows = [{k: _serialize_value(v) for k, v in doc.items()} for doc in docs]
    return pd.DataFrame(rows)


class MongoDBSampler:
    """Fetches document samples from MongoDB collections using $sample."""

    def __init__(self, config: MongoDBConfig) -> None:
        self._config = config

    def _get_client(self) -> Any:
        return self._config.connect()

    def sample_table(
        self,
        database: str,
        schema: str,
        table: str,
        max_rows: int = 10_000,
        estimated_row_count: int | None = None,
        json_schemas: dict[str, JsonColumnSchema] | None = None,
    ) -> TableSample:
        """Sample sample table.

        Args:
            database: str.
            schema: str.
            table: str.
            max_rows: int.
            estimated_row_count: int | None.
            json_schemas: dict[str, 'JsonColumnSchema'] | None.

        Returns:
            TableSample.
        """
        schema = resolve_mongodb_schema(schema)
        client = self._get_client()
        try:
            db = client[database]
            if table not in db.list_collection_names():
                raise ConnectorError(
                    f"Collection '{table}' was not found in {database}.{schema}.",
                    "list_collection_names did not include the collection.",
                )
            coll = db[table]
            try:
                docs = list(coll.aggregate([{"$sample": {"size": max_rows}}]))
            except Exception:
                try:
                    docs = list(coll.find().limit(max_rows))
                except Exception as exc:
                    raise ConnectorError(
                        f"Failed to sample collection '{table}'.",
                        str(exc),
                    ) from exc

            df = _docs_to_dataframe([d for d in docs if isinstance(d, dict)])
            if df.empty:
                raise ConnectorError(
                    f"Collection '{table}' has no documents to sample. "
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
            client.close()

    def sample_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        max_rows: int = 10_000,
        row_counts: dict[str, int] | None = None,
        json_schemas_map: dict[str, dict[str, JsonColumnSchema]] | None = None,
    ) -> list[TableSample]:
        """Sample sample tables.

        Args:
            database: str.
            schema: str.
            table_names: list[str].
            max_rows: int.
            row_counts: dict[str, int] | None.
            json_schemas_map: dict[str, dict[str, 'JsonColumnSchema']] | None.

        Returns:
            list[TableSample].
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

        from concurrent.futures import ThreadPoolExecutor, as_completed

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
