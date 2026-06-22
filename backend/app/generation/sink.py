"""Materialize generated Parquet artifacts into a sink database.

Runs AFTER generation completes, reading the job's artifact files batch-wise
(bounded memory — same batches the engine streamed out). Tables already
present in the sink with the same name are REPLACED; the UI states this.

Sink failures never destroy the artifacts: callers keep the download
available and surface the failure as a job warning.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)


def _sqlite_type(field_type: pa.DataType) -> str:
    if pa.types.is_integer(field_type) or pa.types.is_boolean(field_type):
        return "INTEGER"
    if pa.types.is_floating(field_type) or pa.types.is_decimal(field_type):
        return "REAL"
    return "TEXT"


def _snowflake_type(field_type: pa.DataType) -> str:
    if pa.types.is_boolean(field_type):
        return "BOOLEAN"
    if pa.types.is_integer(field_type):
        return "NUMBER(38,0)"
    if pa.types.is_floating(field_type) or pa.types.is_decimal(field_type):
        return "FLOAT"
    if pa.types.is_timestamp(field_type) or pa.types.is_date(field_type):
        return "TIMESTAMP_NTZ"
    return "VARCHAR"


def _batch_rows(batch: pa.RecordBatch) -> list[tuple]:
    """Arrow batch → list of row tuples with python scalars."""
    columns = [col.to_pylist() for col in batch.columns]
    return list(zip(*columns)) if columns else []


def _artifact_files(artifact_dir: str, table_names: list[str]) -> list[tuple[str, Path]]:
    files = []
    for name in table_names:
        path = Path(artifact_dir) / f"{name}.parquet"
        if path.exists():
            files.append((name, path))
    return files


def write_artifacts_to_sqlite(
    artifact_dir: str,
    db_path: str,
    table_names: list[str],
    progress=None,
) -> int:
    """Write each table's Parquet artifact into the SQLite file at db_path.

    Returns the number of tables written. Raises on failure (caller turns
    it into a job warning).
    """
    conn = sqlite3.connect(db_path)
    written = 0
    try:
        for name, path in _artifact_files(artifact_dir, table_names):
            pf = pq.ParquetFile(path)
            schema = pf.schema_arrow
            cols = ", ".join(
                f'"{f.name}" {_sqlite_type(f.type)}' for f in schema
            )
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
            conn.execute(f'CREATE TABLE "{name}" ({cols})')
            placeholders = ", ".join("?" for _ in schema)
            insert = f'INSERT INTO "{name}" VALUES ({placeholders})'
            for batch in pf.iter_batches(batch_size=50_000):
                conn.executemany(insert, _batch_rows(batch))
            conn.commit()
            written += 1
            if progress:
                progress(f"Wrote {name} to sink ({written}/{len(table_names)})…")
        return written
    finally:
        conn.close()


def write_artifacts_to_snowflake(
    artifact_dir: str,
    config: Any,                # SnowflakeConfig
    database: str,
    schema: str,
    table_names: list[str],
    progress=None,
) -> int:
    """Write artifacts into a Snowflake schema via batched INSERTs.

    Functional for moderate volumes; large loads should use staged COPY
    (future work). Raises on failure.
    """
    from app.connectors.snowflake.client import SnowflakeConnector

    connector = SnowflakeConnector(config)
    conn = connector._get_connection()  # noqa: SLF001 — internal writer
    written = 0
    try:
        cursor = conn.cursor()
        for name, path in _artifact_files(artifact_dir, table_names):
            pf = pq.ParquetFile(path)
            schema_arrow = pf.schema_arrow
            fqn = f'"{database}"."{schema}"."{name}"'
            cols = ", ".join(
                f'"{f.name}" {_snowflake_type(f.type)}' for f in schema_arrow
            )
            cursor.execute(f"CREATE OR REPLACE TABLE {fqn} ({cols})")
            placeholders = ", ".join("%s" for _ in schema_arrow)
            insert = f"INSERT INTO {fqn} VALUES ({placeholders})"  # noqa: S608
            for batch in pf.iter_batches(batch_size=10_000):
                rows = _batch_rows(batch)
                if rows:
                    cursor.executemany(insert, rows)
            written += 1
            if progress:
                progress(f"Wrote {name} to sink ({written}/{len(table_names)})…")
        return written
    finally:
        conn.close()
