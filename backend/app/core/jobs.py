"""
JobStore — thread-safe in-memory store for background synthesis jobs.

Jobs are created when a synthesis request is submitted and updated by the
background ThreadPoolExecutor thread as the pipeline progresses.

TTL: a job's disk-backed artifacts (Parquet + cached download ZIPs) are
removed 1 hour after creation to prevent unbounded disk growth. The job
metadata (status, score, error) is kept for 24 hours for status polling.

Scope: in-process only. If the server restarts, all jobs are lost.
A persistent queue (Celery + Redis) is deferred to a future phase.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass
class Job:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: JobStatus = JobStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    progress_message: str = ""
    progress_step: str | None = None  # structured stage id for UI step indicators
    quality_score: float | None = None
    diagnostic_warnings: list[str] = field(default_factory=list)
    error: str | None = None
    engine: str | None = None   # "profile"
    seed: int | None = None     # effective seed for reproducible reruns
    artifact_dir: str | None = None  # disk-backed Parquet artifacts
    sink_name: str | None = None     # sink connection the job writes into


class JobStore:
    """Thread-safe in-memory job registry."""

    _RESULT_TTL = timedelta(hours=1)    # remove artifact dirs after this
    _JOB_TTL = timedelta(hours=24)      # discard job metadata after this

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # Start background cleanup thread
        self._start_cleanup_thread()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create(self) -> Job:
        """Create a new PENDING job and store it. Returns the Job."""
        job = Job()
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        """Return the Job or None if not found."""
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **kwargs: Any) -> None:
        """
        Update fields on the given job. Automatically sets updated_at.
        Thread-safe.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for key, value in kwargs.items():
                if hasattr(job, key):
                    setattr(job, key, value)
            job.updated_at = datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # TTL cleanup
    # ------------------------------------------------------------------

    def _cleanup(self) -> None:
        """Remove artifact dirs for old jobs; remove very old job metadata."""
        now = datetime.now(timezone.utc)
        dirs_to_remove: list[str] = []
        with self._lock:
            to_delete = []
            for job_id, job in self._jobs.items():
                age = now - job.created_at
                if age > self._JOB_TTL:
                    to_delete.append(job_id)
                    if job.artifact_dir:
                        dirs_to_remove.append(job.artifact_dir)
                        job.artifact_dir = None
                elif age > self._RESULT_TTL and job.artifact_dir:
                    dirs_to_remove.append(job.artifact_dir)
                    job.artifact_dir = None
            for job_id in to_delete:
                del self._jobs[job_id]

        # Filesystem work outside the lock
        if dirs_to_remove:
            from app.core.artifacts import delete_job_dir
            for d in dirs_to_remove:
                delete_job_dir(d)

    def _start_cleanup_thread(self) -> None:
        """Start a daemon thread that runs _cleanup() every 15 minutes."""
        def _loop() -> None:
            import time
            while True:
                time.sleep(900)  # 15 minutes
                try:
                    self._cleanup()
                except Exception:  # noqa: BLE001
                    pass  # never crash the cleanup thread

        t = threading.Thread(target=_loop, daemon=True, name="job-store-cleanup")
        t.start()


# Module-level singleton — shared across the FastAPI app
job_store = JobStore()
