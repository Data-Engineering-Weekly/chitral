"""
Unit tests for JobStore.
"""
from __future__ import annotations

import threading
import time

import pytest

from app.core.jobs import Job, JobStatus, JobStore


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def store():
    """Fresh JobStore for each test (avoids TTL thread interference)."""
    s = JobStore.__new__(JobStore)
    s._jobs = {}
    s._lock = threading.Lock()
    return s


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestJobStoreCreate:

    def test_create_returns_job_with_unique_id(self, store):
        j1 = store.create()
        j2 = store.create()
        assert j1.id != j2.id
        assert isinstance(j1.id, str) and len(j1.id) > 0

    def test_create_initial_status_is_pending(self, store):
        job = store.create()
        assert job.status == JobStatus.PENDING

    def test_create_stores_job_in_registry(self, store):
        job = store.create()
        assert store.get(job.id) is job


class TestJobStoreGet:

    def test_get_returns_none_for_unknown_id(self, store):
        assert store.get("nonexistent-id") is None

    def test_get_returns_correct_job(self, store):
        j1 = store.create()
        j2 = store.create()
        assert store.get(j1.id) is j1
        assert store.get(j2.id) is j2


class TestJobStoreUpdate:

    def test_update_changes_status(self, store):
        job = store.create()
        store.update(job.id, status=JobStatus.RUNNING)
        assert store.get(job.id).status == JobStatus.RUNNING

    def test_update_changes_progress_message(self, store):
        job = store.create()
        store.update(job.id, progress_message="Sampling…")
        assert store.get(job.id).progress_message == "Sampling…"

    def test_update_sets_updated_at(self, store):
        job = store.create()
        original_time = job.updated_at
        time.sleep(0.01)
        store.update(job.id, status=JobStatus.DONE)
        assert store.get(job.id).updated_at > original_time

    def test_update_on_nonexistent_job_is_noop(self, store):
        # Should not raise
        store.update("bad-id", status=JobStatus.DONE)

    def test_update_is_thread_safe(self, store):
        """Concurrent updates from multiple threads should not corrupt state."""
        job = store.create()
        errors = []

        def worker(msg):
            try:
                store.update(job.id, progress_message=msg)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(f"msg-{i}",)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Thread safety errors: {errors}"


class TestJobStoreDiscardResult:

    def test_discard_result_clears_result_bytes(self, store):
        job = store.create()
        store.update(job.id, result=b"fake-zip-bytes", status=JobStatus.DONE)
        store.discard_result(job.id)
        assert store.get(job.id).result is None

    def test_discard_on_nonexistent_job_is_noop(self, store):
        store.discard_result("nonexistent")


class TestJobStoreTTLCleanup:

    def test_cleanup_discards_result_for_old_jobs(self, store):
        """Jobs older than RESULT_TTL have their result bytes discarded."""
        from datetime import timedelta, timezone
        from datetime import datetime

        job = store.create()
        store.update(job.id, result=b"zip", status=JobStatus.DONE)

        # Backdate the job's created_at past the result TTL
        with store._lock:
            store._jobs[job.id].created_at = (
                datetime.now(timezone.utc) - store._RESULT_TTL - timedelta(seconds=1)
            )

        store._cleanup()
        assert store.get(job.id).result is None

    def test_cleanup_removes_very_old_job_metadata(self, store):
        """Jobs older than JOB_TTL are removed entirely."""
        from datetime import timedelta, timezone
        from datetime import datetime

        job = store.create()
        with store._lock:
            store._jobs[job.id].created_at = (
                datetime.now(timezone.utc) - store._JOB_TTL - timedelta(seconds=1)
            )

        store._cleanup()
        assert store.get(job.id) is None
