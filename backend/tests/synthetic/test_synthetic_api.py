"""
Unit tests for the synthetic data REST API endpoints.

Uses FastAPI TestClient with mocked database, job_store, and executor.
No real Snowflake or SDV calls are made.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.jobs import Job, JobStatus, job_store


# ---------------------------------------------------------------------------
# App + TestClient setup
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(tmp_path):
    """TestClient with a SQLite test DB and mocked job_store/executor."""
    import os
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")

    from app.main import app
    from app.core.database import init_db
    init_db()

    with TestClient(app) as c:
        yield c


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
        "tables": [
            {"dataset_id": dataset_id, "table_name": table_name,
             "sample_rows": 1000, "output_rows": 500}
        ],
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

        with patch("app.api.synthetic.crud.get_dataset", return_value=fake_ds), \
             patch("app.api.synthetic.crud.get_relationships", return_value=[]), \
             patch("app.api.synthetic._executor") as mock_exec:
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

        with patch("app.api.synthetic.crud.get_dataset", return_value=fake_ds), \
             patch("app.api.synthetic.crud.get_relationships", return_value=[]), \
             patch("app.api.synthetic._executor") as mock_exec:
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

    def test_returns_zip_bytes_when_done(self, client):
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, result=b"PK\x00fake-zip-bytes")
        resp = client.get(f"/api/synthetic/jobs/{job.id}/download")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/zip"
        assert b"PK" in resp.content

    def test_result_discarded_after_download(self, client):
        """ZIP bytes are freed from job_store after the download stream completes."""
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, result=b"PKfake-zip")
        client.get(f"/api/synthetic/jobs/{job.id}/download")
        assert job_store.get(job.id).result is None

    def test_second_download_returns_410(self, client):
        """After the first download the result is gone; second call returns 410."""
        job = job_store.create()
        job_store.update(job.id, status=JobStatus.DONE, result=b"PKfake")
        client.get(f"/api/synthetic/jobs/{job.id}/download")
        resp2 = client.get(f"/api/synthetic/jobs/{job.id}/download")
        assert resp2.status_code == 410
