"""Disk-backed artifact lifecycle: Parquet streaming, ZIP building, cleanup."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.core.artifacts import (
    ParquetArtifactWriter,
    build_download_zip,
    create_job_dir,
    delete_job_dir,
)
from app.generation.engine import ProfileSynthesizer


def _batch(start: int, n: int) -> pa.RecordBatch:
    return pa.RecordBatch.from_arrays(
        [
            pa.array(np.arange(start, start + n, dtype=np.int64)),
            pa.array([f"v{i}" for i in range(start, start + n)]),
        ],
        names=["id", "val"],
    )


class TestParquetWriter:
    def test_multi_batch_roundtrip(self, tmp_path):
        with ParquetArtifactWriter(tmp_path) as writer:
            writer.write_batch("t1", _batch(0, 100))
            writer.write_batch("t1", _batch(100, 50))
            writer.write_batch("t2", _batch(0, 10))

        t1 = pq.read_table(tmp_path / "t1.parquet")
        assert t1.num_rows == 150
        assert t1.column("id").to_pylist() == list(range(150))
        assert pq.read_table(tmp_path / "t2.parquet").num_rows == 10

    def test_create_and_delete_job_dir(self, tmp_path):
        job_dir = create_job_dir("job-x", str(tmp_path))
        assert job_dir.exists()
        (job_dir / "t.parquet").write_bytes(b"x")
        delete_job_dir(str(job_dir))
        assert not job_dir.exists()


class TestDownloadZip:
    @pytest.fixture
    def job_dir(self, tmp_path) -> Path:
        with ParquetArtifactWriter(tmp_path) as writer:
            writer.write_batch("orders", _batch(0, 1000))
        return tmp_path

    def test_csv_zip_contents(self, job_dir):
        zip_path = build_download_zip(str(job_dir), fmt="csv")
        with zipfile.ZipFile(zip_path) as zf:
            assert zf.namelist() == ["orders.csv"]
            lines = zf.read("orders.csv").decode().strip().splitlines()
        assert lines[0] == "id,val"
        assert len(lines) == 1001
        assert lines[1] == "0,v0"

    def test_parquet_zip_contents(self, job_dir):
        zip_path = build_download_zip(str(job_dir), fmt="parquet")
        with zipfile.ZipFile(zip_path) as zf:
            assert zf.namelist() == ["orders.parquet"]
            table = pq.read_table(io.BytesIO(zf.read("orders.parquet")))
        assert table.num_rows == 1000

    def test_zip_cached_across_calls(self, job_dir):
        p1 = build_download_zip(str(job_dir), fmt="csv")
        mtime = p1.stat().st_mtime_ns
        p2 = build_download_zip(str(job_dir), fmt="csv")
        assert p1 == p2
        assert p2.stat().st_mtime_ns == mtime


class TestEngineToSinkE2E:
    def test_generate_to_parquet_and_csv(self, users_orders, tmp_path):
        datasets, relationships, profiles, rel_profiles = users_orders
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            rel_profiles=rel_profiles,
            seed=11,
        )
        synth.train([])
        with ParquetArtifactWriter(tmp_path) as writer:
            score, _warnings = synth.generate_to_sink(writer.write_batch)

        assert score > 85
        users = pq.read_table(tmp_path / "users.parquet")
        orders = pq.read_table(tmp_path / "orders.parquet")
        assert users.num_rows == 2_000
        assert orders.num_rows == 10_000

        # FK integrity holds in the persisted artifacts
        parent_ids = set(users.column("user_id").to_pylist())
        child_fks = [v for v in orders.column("user_id").to_pylist() if v is not None]
        assert all(v in parent_ids for v in child_fks)

        zip_path = build_download_zip(str(tmp_path), fmt="csv")
        with zipfile.ZipFile(zip_path) as zf:
            assert sorted(zf.namelist()) == ["orders.csv", "users.csv"]


@pytest.mark.slow
class TestLargeScaleSmoke:
    def test_million_rows_streams_in_batches(self, users_orders, tmp_path):
        """1M child rows stream through without accumulating in memory:
        the sink sees multiple batches and the Parquet output is complete."""
        import time

        datasets, relationships, profiles, rel_profiles = users_orders
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            rel_profiles=rel_profiles,
            seed=5,
            row_targets={"users": 100_000, "orders": 1_000_000},
        )
        synth.train([])

        batch_counts: dict[str, int] = {}
        start = time.monotonic()
        with ParquetArtifactWriter(tmp_path) as writer:

            def counting_sink(table, batch):
                batch_counts[table] = batch_counts.get(table, 0) + 1
                writer.write_batch(table, batch)

            score, _ = synth.generate_to_sink(counting_sink)
        elapsed = time.monotonic() - start

        assert batch_counts["orders"] == 10  # 1M / 100k batches
        orders = pq.ParquetFile(tmp_path / "orders.parquet")
        assert orders.metadata.num_rows == 1_000_000
        assert score > 80
        # generous bound: well under a minute on any dev machine
        assert elapsed < 60
