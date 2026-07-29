"""
Unit tests for the synthetic data REST API endpoints.

Uses FastAPI TestClient with mocked database, job_store, and executor.
No real Snowflake calls are made.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.core.jobs import JobStatus, job_store

# ---------------------------------------------------------------------------
# App + TestClient setup
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(isolated_client):
    """TestClient bound to a throwaway SQLite DB (see tests/conftest.py —
    env-var-based isolation silently leaked into the real synthlayer.db)."""
    return isolated_client


def _creds():
    return {
        "account": "acct",
        "user": "user",
        "password": "pw",
        "warehouse": "WH",
    }


def _generate_body(dataset_id: str = "ds-1", table_name: str = "USERS"):
    return {
        "credentials": _creds(),
        "database": "DB",
        "schema_name": "SCH",
        "tables": [{"dataset_id": dataset_id, "table_name": table_name, "output_rows": 500}],
        "preserve_relationships": True,
        "scale": 1.0,
    }


# ---------------------------------------------------------------------------
# POST /api/synthetic/generate
# ---------------------------------------------------------------------------


class TestGenerateEndpoint:
    def test_returns_422_when_dataset_not_found(self, client):
        """Unknown dataset_id should return HTTP 422."""
        body = _generate_body(dataset_id="nonexistent-id")
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422

    def test_returns_202_and_job_id_when_valid(self, client):
        """Valid request returns 202 with a job_id."""
        # Mock crud.get_dataset to return a fake dataset
        fake_ds = MagicMock()
        fake_ds.id = "ds-1"
        fake_ds.name = "USERS"
        fake_ds.fields = []

        with (
            patch("app.api.synthetic.crud.get_dataset", return_value=fake_ds),
            patch("app.api.synthetic.crud.get_relationships", return_value=[]),
            patch("app.api.synthetic._executor") as mock_exec,
        ):
            mock_exec.submit = MagicMock()
            resp = client.post("/api/synthetic/generate", json=_generate_body())

        assert resp.status_code == 202
        data = resp.json()
        assert "job_id" in data
        assert data["status"] == JobStatus.PENDING

    def test_background_task_submitted(self, client):
        """Ensure _executor.submit() is called once per request."""
        fake_ds = MagicMock()
        fake_ds.id = "ds-1"
        fake_ds.name = "USERS"
        fake_ds.fields = []

        with (
            patch("app.api.synthetic.crud.get_dataset", return_value=fake_ds),
            patch("app.api.synthetic.crud.get_relationships", return_value=[]),
            patch("app.api.synthetic._executor") as mock_exec,
        ):
            mock_exec.submit = MagicMock()
            client.post("/api/synthetic/generate", json=_generate_body())
            assert mock_exec.submit.call_count == 1


# ---------------------------------------------------------------------------
# GET /api/synthetic/jobs/{job_id}
# ---------------------------------------------------------------------------


class TestJobStatusEndpoint:
    def test_returns_404_for_unknown_job(self, client):
        resp = client.get("/api/synthetic/jobs/nonexistent-id")
        assert resp.status_code == 404

    def test_returns_pending_status(self, client):
        job = job_store.create()  # real job, pending
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == JobStatus.PENDING
        assert data["job_id"] == job.id

    def test_returns_running_status_with_message(self, client):
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.RUNNING, progress_message="Profiling…")
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        data = resp.json()
        assert data["status"] == JobStatus.RUNNING
        assert data["progress_message"] == "Profiling…"

    def test_status_exposes_progress_step_engine_and_seed(self, client):
        """Structured fields drive the UI step indicator and reproducibility."""
        job = job_store.create()
        job_store.update(
            job.id,
            status=JobStatus.RUNNING,
            progress_message="Generating 10,000 rows for orders…",
            progress_step="generating",
            engine="profile",
            seed=12345,
        )
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        data = resp.json()
        assert data["progress_step"] == "generating"
        assert data["engine"] == "profile"
        assert data["seed"] == 12345

    def test_progress_step_defaults_null(self, client):
        job = job_store.create()
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        assert resp.json()["progress_step"] is None

    def test_done_status_includes_download_url(self, client):
        job = job_store.create()
        job_store.update(
            job.id,
            status=JobStatus.DONE,
            result=b"fake-zip",
            quality_score=88.5,
        )
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        data = resp.json()
        assert data["status"] == JobStatus.DONE
        assert data["quality_score"] == pytest.approx(88.5)
        assert data["download_url"] is not None
        assert job.id in data["download_url"]

    def test_failed_status_includes_error(self, client):
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.FAILED, error="Synthesis failed: ValueError.")
        resp = client.get(f"/api/synthetic/jobs/{job.id}")
        data = resp.json()
        assert data["status"] == JobStatus.FAILED
        assert "Synthesis failed" in data["error"]


# ---------------------------------------------------------------------------
# GET /api/synthetic/jobs/{job_id}/download
# ---------------------------------------------------------------------------


class TestDownloadEndpoint:
    def test_returns_404_for_unknown_job(self, client):
        resp = client.get("/api/synthetic/jobs/bad-id/download")
        assert resp.status_code == 404

    def test_returns_409_when_job_not_done(self, client):
        job = job_store.create()  # status = PENDING
        resp = client.get(f"/api/synthetic/jobs/{job.id}/download")
        assert resp.status_code == 409

    def test_downloads_artifact_zip_repeatedly(self, client, tmp_path):
        """Disk-backed artifacts download as ZIP and remain available for
        repeat downloads (until TTL cleanup removes the directory)."""
        import numpy as np
        import pyarrow as pa

        from app.core.artifacts import ParquetArtifactWriter

        with ParquetArtifactWriter(tmp_path) as writer:
            writer.write_batch(
                "users",
                pa.RecordBatch.from_arrays(
                    [pa.array(np.arange(3, dtype=np.int64))],
                    names=["id"],
                ),
            )

        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, artifact_dir=str(tmp_path))

        for _ in range(2):  # repeatable, unlike the removed in-memory path
            resp = client.get(f"/api/synthetic/jobs/{job.id}/download")
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "application/zip"
            assert b"PK" in resp.content

    def test_done_without_artifacts_returns_410(self, client):
        """Artifacts expired (TTL removed the directory) → 410."""
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, artifact_dir=None)
        resp = client.get(f"/api/synthetic/jobs/{job.id}/download")
        assert resp.status_code == 410

    def test_invalid_format_returns_422(self, client, tmp_path):
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, artifact_dir=str(tmp_path))
        resp = client.get(f"/api/synthetic/jobs/{job.id}/download?format=xml")
        assert resp.status_code == 422


class TestEngineValidation:
    def test_unknown_engine_rejected_with_422(self, client):
        """Only the profile engine exists; any other engine value must fail
        request validation."""
        body = _generate_body()
        body["engine"] = "legacy"
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422
        assert "engine" in resp.text


class TestRequestValidation:
    def test_more_than_three_tables_rejected(self, client):
        body = _generate_body()
        body["tables"] = [{"dataset_id": f"ds-{i}", "table_name": f"t{i}"} for i in range(4)]
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422

    def test_both_credentials_and_datasource_rejected(self, client):
        body = _generate_body()
        body["datasource_id"] = "datasource-x"
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422
        assert "exactly one" in resp.text

    def test_neither_auth_rejected(self, client):
        body = _generate_body()
        del body["credentials"]
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422

    def test_credentials_without_database_rejected(self, client):
        body = _generate_body()
        body["database"] = ""
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 422
