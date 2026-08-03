"""Disk-backed job artifacts: streaming Parquet writes + on-demand ZIP.

The profile engine streams pyarrow RecordBatches here as it generates;
memory stays bounded at one batch regardless of total row count. Download
converts Parquet → CSV batch-wise (or zips the Parquet files directly),
never materializing a full table.

Layout: {base_dir}/{job_id}/{table}.parquet (+ cached download ZIPs).
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

_CSV_CHUNK_ROWS = 65_536


def base_dir(configured: str | None = None) -> Path:
    """Handle base dir.

    Args:
        configured: str | None.

    Returns:
        Path.
    """
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "synthlayer-jobs"


class ParquetArtifactWriter:
    """Append RecordBatches to one Parquet file per table."""

    def __init__(self, job_dir: Path) -> None:
        self._job_dir = job_dir
        self._job_dir.mkdir(parents=True, exist_ok=True)
        self._writers: dict[str, pq.ParquetWriter] = {}

    def write_batch(self, table: str, batch: pa.RecordBatch) -> None:
        """Handle write batch.

        Args:
            table: str.
            batch: pa.RecordBatch.

        Returns:
            None.
        """
        writer = self._writers.get(table)
        if writer is None:
            writer = pq.ParquetWriter(
                self._job_dir / f"{table}.parquet",
                batch.schema,
            )
            self._writers[table] = writer
        writer.write_batch(batch)

    def close(self) -> dict[str, Path]:
        """Finalize all files; returns {table: path}."""
        paths = {}
        for table, writer in self._writers.items():
            writer.close()
            paths[table] = self._job_dir / f"{table}.parquet"
        self._writers.clear()
        return paths

    def __enter__(self) -> ParquetArtifactWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def create_job_dir(job_id: str, configured: str | None = None) -> Path:
    """Create create job dir.

    Args:
        job_id: str.
        configured: str | None.

    Returns:
        Path.
    """
    job_dir = base_dir(configured) / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir


def delete_job_dir(artifact_dir: str) -> None:
    """Delete delete job dir.

    Args:
        artifact_dir: str.

    Returns:
        None.
    """
    try:
        shutil.rmtree(artifact_dir, ignore_errors=True)
    except Exception:
        logger.warning("Could not remove artifact dir %s", artifact_dir)


def build_download_zip(artifact_dir: str, fmt: str = "csv") -> Path:
    """Build (or reuse) the download ZIP for a job's Parquet artifacts.

    fmt="csv": each table converted to CSV batch-wise inside the ZIP.
    fmt="parquet": Parquet files stored as-is (no recompression).
    The ZIP is cached in the job dir so repeat downloads are free.
    """
    job_dir = Path(artifact_dir)
    zip_path = job_dir / f"download_{fmt}.zip"
    if zip_path.exists():
        return zip_path

    tmp_path = zip_path.with_suffix(".tmp")
    parquet_files = sorted(job_dir.glob("*.parquet"))
    with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for pq_path in parquet_files:
            table = pq_path.stem
            if fmt == "parquet":
                zf.write(pq_path, arcname=f"{table}.parquet")
                continue
            with zf.open(f"{table}.csv", mode="w") as out:
                _write_csv_stream(pq_path, out)
    tmp_path.rename(zip_path)
    return zip_path


def _write_csv_stream(pq_path: Path, out) -> None:
    """Parquet → CSV in bounded-memory chunks."""
    reader = pq.ParquetFile(pq_path)
    first = True
    for batch in reader.iter_batches(batch_size=_CSV_CHUNK_ROWS):
        df = batch.to_pandas()
        out.write(df.to_csv(index=False, header=first).encode("utf-8"))
        first = False
    if first:  # empty table — still emit the header
        out.write(
            (",".join(reader.schema_arrow.names) + "\n").encode("utf-8"),
        )
