"""
JobStore — thread-safe execution registry with optional durable persistence.

Jobs are created when a synthesis request is submitted and updated by the
background ThreadPoolExecutor thread as the pipeline progresses.

TTL: a job's disk-backed artifacts (Parquet + cached download ZIPs) are
removed 1 hour after creation to prevent unbounded disk growth. The job
metadata (status, score, error) is kept for 24 hours for status polling.

The application singleton persists privacy-safe snapshots and transition events
in the metadata database. Credentials and source values are intentionally never
stored. Standalone ``JobStore()`` instances remain in-memory for unit tests.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.generation_execution import GenerationExecutionEvent, GenerationExecutionRecord

logger = logging.getLogger(__name__)


class JobStatus(StrEnum):
    """Job Status. Extends str, Enum."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobCancelled(RuntimeError):
    """Raised at a cooperative checkpoint after a cancellation request."""


class JobDeadlineExceeded(JobCancelled):
    """Raised when a job crosses its persisted execution deadline."""


class JobCapacityExceeded(RuntimeError):
    """Raised when configured execution concurrency is exhausted."""


@dataclass
class Job:
    """Job."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: JobStatus = JobStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    progress_message: str = ""
    progress_step: str | None = None  # structured stage id for UI step indicators
    quality_score: float | None = None
    diagnostic_warnings: list[str] = field(default_factory=list)
    error: str | None = None
    engine: str | None = None  # "profile"
    engine_version: str | None = None  # sanitized reproducibility contract
    seed: int | None = None  # effective seed for reproducible reruns
    artifact_dir: str | None = None  # disk-backed Parquet artifacts
    sink_name: str | None = None  # sink connection the job writes into
    cancellation_requested: bool = False
    spec_id: str | None = None
    spec_version: int | None = None
    publication_status: str = "unpublished"
    quality_results: list[dict[str, Any]] = field(default_factory=list)
    revision: int = 1
    heartbeat_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    deadline_at: datetime | None = None
    worker_id: str | None = None
    stage_attempt: int = 0
    manifest_pointer: str | None = None


class JobStore:
    """Thread-safe in-memory job registry."""

    _RESULT_TTL = timedelta(hours=1)  # remove artifact dirs after this
    _JOB_TTL = timedelta(hours=24)  # discard job metadata after this

    def __init__(
        self,
        session_factory: Callable[[], Session] | None = None,
        *,
        default_deadline_seconds: float | None = None,
        worker_id: str | None = None,
        start_cleanup_thread: bool = True,
    ) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._session_factory = session_factory
        self._default_deadline_seconds = default_deadline_seconds
        self._worker_id = worker_id or f"worker-{uuid.uuid4()}"
        # Start background cleanup thread
        if start_cleanup_thread:
            self._start_cleanup_thread()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create(
        self,
        *,
        deadline_seconds: float | None = None,
        max_active_jobs: int | None = None,
    ) -> Job:
        """Create a new PENDING job and store it. Returns the Job."""
        now = datetime.now(UTC)
        seconds = self._default_deadline_seconds if deadline_seconds is None else deadline_seconds
        deadline_at = now + timedelta(seconds=seconds) if seconds is not None else None
        job = Job(
            created_at=now,
            updated_at=now,
            heartbeat_at=now,
            deadline_at=deadline_at,
            worker_id=self._worker_id,
        )
        with self._lock:
            if max_active_jobs is not None:
                if self._session_factory is None:
                    active = sum(
                        existing.status in {JobStatus.PENDING, JobStatus.RUNNING}
                        for existing in self._jobs.values()
                    )
                else:
                    with self._session_factory() as session:
                        active = int(
                            session.scalar(
                                select(func.count())
                                .select_from(GenerationExecutionRecord)
                                .where(
                                    GenerationExecutionRecord.status.in_(
                                        [JobStatus.PENDING.value, JobStatus.RUNNING.value]
                                    )
                                )
                            )
                            or 0
                        )
                if active >= max_active_jobs:
                    raise JobCapacityExceeded(
                        f"Execution concurrency limit ({max_active_jobs}) is currently full."
                    )
            self._jobs[job.id] = job
            self._persist_create(job)
        return job

    def get(self, job_id: str) -> Job | None:
        """Return the Job or None if not found."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                return job
            job = self._load(job_id)
            if job is not None:
                self._jobs[job_id] = job
            return job

    def update(self, job_id: str, **kwargs: Any) -> None:
        """
        Update fields on the given job. Automatically sets updated_at.
        Thread-safe.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            prior_status = job.status
            prior_step = job.progress_step
            # Terminal snapshots are immutable. In particular, a pending job
            # cancelled before its worker starts cannot be resurrected.
            if job.status in {JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED}:
                return
            for key, value in kwargs.items():
                if hasattr(job, key):
                    setattr(job, key, value)
            now = datetime.now(UTC)
            if job.progress_step != prior_step:
                job.stage_attempt += 1
            job.updated_at = now
            job.heartbeat_at = now
            job.worker_id = self._worker_id
            self._persist_update(job, prior_status=prior_status, prior_step=prior_step)

    def request_cancel(self, job_id: str) -> Job | None:
        """Request cooperative cancellation without overwriting terminal jobs."""

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = self._load(job_id)
                if job is not None:
                    self._jobs[job_id] = job
            if job is None:
                return None
            if job.status in {JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED}:
                return job
            job.cancellation_requested = True
            if job.status is JobStatus.PENDING:
                job.status = JobStatus.CANCELLED
                job.progress_message = "Cancelled before execution"
            else:
                job.progress_message = "Cancellation requested"
            job.updated_at = datetime.now(UTC)
            job.heartbeat_at = job.updated_at
            self._persist_update(
                job,
                prior_status=JobStatus.PENDING if job.status is JobStatus.CANCELLED else job.status,
                prior_step=job.progress_step,
                event_type="cancellation_requested",
            )
            return job

    def checkpoint(self, job_id: str) -> None:
        """Raise when a job has been cancelled; safe for worker hot paths."""

        with self._lock:
            job = self._jobs.get(job_id)
            cancelled = (
                job is None or job.cancellation_requested or (job.status is JobStatus.CANCELLED)
            )
            deadline_at = job.deadline_at if job is not None else None
        if cancelled:
            raise JobCancelled("Generation was cancelled.")
        if deadline_at is not None and datetime.now(UTC) >= _as_utc(deadline_at):
            self.update(
                job_id,
                cancellation_requested=True,
                progress_message="Execution deadline exceeded",
            )
            raise JobDeadlineExceeded("Generation execution deadline exceeded.")

    def active_count(self) -> int:
        """Return pending/running jobs from durable state when configured."""

        if self._session_factory is None:
            with self._lock:
                return sum(
                    job.status in {JobStatus.PENDING, JobStatus.RUNNING}
                    for job in self._jobs.values()
                )
        with self._session_factory() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(GenerationExecutionRecord)
                    .where(
                        GenerationExecutionRecord.status.in_(
                            [JobStatus.PENDING.value, JobStatus.RUNNING.value]
                        )
                    )
                )
                or 0
            )

    def reconcile_incomplete(self, *, stale_before: datetime) -> int:
        """Fail stale orphaned work without accepting or deleting published output."""

        if self._session_factory is None:
            return 0
        stale_before = _as_utc(stale_before)
        reconciled = 0
        with self._lock, self._session_factory() as session:
            records = list(
                session.scalars(
                    select(GenerationExecutionRecord).where(
                        GenerationExecutionRecord.status.in_(
                            [JobStatus.PENDING.value, JobStatus.RUNNING.value]
                        ),
                        GenerationExecutionRecord.heartbeat_at < stale_before,
                    )
                )
            )
            for record in records:
                prior_status = record.status
                record.status = JobStatus.FAILED.value
                record.error = (
                    "Execution interrupted before completion; operator reconciliation required."
                )
                record.progress_message = "Reconciled after worker lease expired"
                record.publication_status = "unpublished"
                record.updated_at = datetime.now(UTC)
                record.heartbeat_at = record.updated_at
                record.revision += 1
                session.add(
                    GenerationExecutionEvent(
                        execution_id=record.id,
                        sequence=record.revision,
                        event_type="reconciled",
                        from_status=prior_status,
                        to_status=record.status,
                        stage=record.progress_step,
                        stage_attempt=record.stage_attempt,
                        occurred_at=record.updated_at,
                    )
                )
                self._jobs.pop(record.id, None)
                logger.warning(
                    "generation_execution_reconciled",
                    extra={
                        "execution_id": record.id,
                        "from_status": prior_status,
                        "to_status": record.status,
                        "stage": record.progress_step,
                    },
                )
                reconciled += 1
            session.commit()
        return reconciled

    def events(self, job_id: str) -> list[GenerationExecutionEvent]:
        """Return the durable privacy-safe execution trace in sequence order."""

        if self._session_factory is None:
            return []
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(GenerationExecutionEvent)
                    .where(GenerationExecutionEvent.execution_id == job_id)
                    .order_by(GenerationExecutionEvent.sequence)
                )
            )

    def metrics_snapshot(self) -> dict[str, object]:
        """Return aggregate execution counters with bounded, non-sensitive dimensions."""

        if self._session_factory is None:
            with self._lock:
                statuses: dict[str, int] = {}
                stages: dict[str, int] = {}
                for job in self._jobs.values():
                    statuses[job.status.value] = statuses.get(job.status.value, 0) + 1
                    if job.progress_step:
                        stages[job.progress_step] = stages.get(job.progress_step, 0) + 1
            return {"statuses": statuses, "active_stages": stages, "events": 0}
        with self._session_factory() as session:
            statuses = {
                str(status): int(count)
                for status, count in session.execute(
                    select(GenerationExecutionRecord.status, func.count()).group_by(
                        GenerationExecutionRecord.status
                    )
                )
            }
            stages = {
                str(stage): int(count)
                for stage, count in session.execute(
                    select(GenerationExecutionRecord.progress_step, func.count())
                    .where(
                        GenerationExecutionRecord.status.in_(
                            [JobStatus.PENDING.value, JobStatus.RUNNING.value]
                        ),
                        GenerationExecutionRecord.progress_step.is_not(None),
                    )
                    .group_by(GenerationExecutionRecord.progress_step)
                )
            }
            event_count = int(
                session.scalar(select(func.count()).select_from(GenerationExecutionEvent)) or 0
            )
        return {"statuses": statuses, "active_stages": stages, "events": event_count}

    def _persist_create(self, job: Job) -> None:
        if self._session_factory is None:
            return
        with self._session_factory() as session:
            session.add(_record_from_job(job))
            session.add(
                GenerationExecutionEvent(
                    execution_id=job.id,
                    sequence=job.revision,
                    event_type="created",
                    from_status=None,
                    to_status=job.status.value,
                    stage=job.progress_step,
                    stage_attempt=job.stage_attempt,
                    occurred_at=job.created_at,
                )
            )
            session.commit()
        logger.info(
            "generation_execution_created",
            extra={
                "execution_id": job.id,
                "to_status": job.status.value,
                "stage": job.progress_step,
            },
        )

    def _load(self, job_id: str) -> Job | None:
        if self._session_factory is None:
            return None
        with self._session_factory() as session:
            record = session.get(GenerationExecutionRecord, job_id)
            return _job_from_record(record) if record is not None else None

    def _persist_update(
        self,
        job: Job,
        *,
        prior_status: JobStatus,
        prior_step: str | None,
        event_type: str | None = None,
    ) -> None:
        if self._session_factory is None:
            job.revision += 1
            return
        previous_revision = job.revision
        job.revision += 1
        values = _record_values(job)
        values["revision"] = job.revision
        with self._session_factory() as session:
            result = session.execute(
                update(GenerationExecutionRecord)
                .where(
                    GenerationExecutionRecord.id == job.id,
                    GenerationExecutionRecord.revision == previous_revision,
                )
                .values(**values)
            )
            if result.rowcount != 1:
                session.rollback()
                current = session.get(GenerationExecutionRecord, job.id)
                if current is not None:
                    self._jobs[job.id] = _job_from_record(current)
                raise RuntimeError(f"Concurrent execution update rejected for '{job.id}'.")
            event_kind = event_type
            if event_kind is None and (
                job.status != prior_status or job.progress_step != prior_step
            ):
                event_kind = (
                    "state_transition" if job.status != prior_status else "stage_transition"
                )
            if event_kind is not None:
                session.add(
                    GenerationExecutionEvent(
                        execution_id=job.id,
                        sequence=job.revision,
                        event_type=event_kind,
                        from_status=prior_status.value,
                        to_status=job.status.value,
                        stage=job.progress_step,
                        stage_attempt=job.stage_attempt,
                        occurred_at=job.updated_at,
                    )
                )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                raise RuntimeError(f"Concurrent execution event rejected for '{job.id}'.") from None
        if event_kind is not None:
            logger.info(
                "generation_execution_transition",
                extra={
                    "execution_id": job.id,
                    "event_type": event_kind,
                    "from_status": prior_status.value,
                    "to_status": job.status.value,
                    "stage": job.progress_step,
                    "stage_attempt": job.stage_attempt,
                },
            )

    # ------------------------------------------------------------------
    # TTL cleanup
    # ------------------------------------------------------------------

    def _cleanup(self) -> None:
        """Remove artifact dirs for old jobs; remove very old job metadata."""
        now = datetime.now(UTC)
        dirs_to_remove: set[str] = set()
        with self._lock:
            to_delete = []
            for job_id, job in self._jobs.items():
                age = now - job.created_at
                if age > self._JOB_TTL:
                    to_delete.append(job_id)
                    if job.artifact_dir:
                        dirs_to_remove.add(job.artifact_dir)
                        job.artifact_dir = None
                elif age > self._RESULT_TTL and job.artifact_dir:
                    dirs_to_remove.add(job.artifact_dir)
                    job.artifact_dir = None
            for job_id in to_delete:
                del self._jobs[job_id]

        if self._session_factory is not None:
            result_cutoff = now - self._RESULT_TTL
            job_cutoff = now - self._JOB_TTL
            with self._session_factory() as session:
                expired_artifacts = list(
                    session.execute(
                        select(
                            GenerationExecutionRecord.id,
                            GenerationExecutionRecord.artifact_dir,
                            GenerationExecutionRecord.created_at,
                        ).where(
                            GenerationExecutionRecord.artifact_dir.is_not(None),
                            GenerationExecutionRecord.created_at < result_cutoff,
                        )
                    )
                )
                for execution_id, artifact_dir, _created_at in expired_artifacts:
                    if artifact_dir:
                        dirs_to_remove.add(str(artifact_dir))
                    session.execute(
                        update(GenerationExecutionRecord)
                        .where(GenerationExecutionRecord.id == execution_id)
                        .values(artifact_dir=None)
                    )
                expired_ids = list(
                    session.scalars(
                        select(GenerationExecutionRecord.id).where(
                            GenerationExecutionRecord.created_at < job_cutoff
                        )
                    )
                )
                if expired_ids:
                    session.execute(
                        delete(GenerationExecutionEvent).where(
                            GenerationExecutionEvent.execution_id.in_(expired_ids)
                        )
                    )
                    session.execute(
                        delete(GenerationExecutionRecord).where(
                            GenerationExecutionRecord.id.in_(expired_ids)
                        )
                    )
                session.commit()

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
                except Exception:
                    pass  # never crash the cleanup thread

        t = threading.Thread(target=_loop, daemon=True, name="job-store-cleanup")
        t.start()


@dataclass(frozen=True, slots=True)
class JobCancellationSignal:
    """Adapter exposing a stored job as the generation cancellation protocol."""

    job_id: str
    store: JobStore

    @property
    def deadline(self) -> datetime | None:
        job = self.store.get(self.job_id)
        return job.deadline_at if job is not None else None

    def checkpoint(self) -> None:
        self.store.checkpoint(self.job_id)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _record_values(job: Job) -> dict[str, Any]:
    return {
        "status": job.status.value,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "heartbeat_at": job.heartbeat_at,
        "deadline_at": job.deadline_at,
        "worker_id": job.worker_id,
        "progress_message": job.progress_message,
        "progress_step": job.progress_step,
        "stage_attempt": job.stage_attempt,
        "quality_score": job.quality_score,
        "diagnostic_warnings": list(job.diagnostic_warnings),
        "error": job.error,
        "engine": job.engine,
        "engine_version": job.engine_version,
        "seed": job.seed,
        "artifact_dir": job.artifact_dir,
        "manifest_pointer": job.manifest_pointer,
        "sink_name": job.sink_name,
        "cancellation_requested": job.cancellation_requested,
        "spec_id": job.spec_id,
        "spec_version": job.spec_version,
        "publication_status": job.publication_status,
        "quality_results": list(job.quality_results),
    }


def _record_from_job(job: Job) -> GenerationExecutionRecord:
    return GenerationExecutionRecord(id=job.id, revision=job.revision, **_record_values(job))


def _job_from_record(record: GenerationExecutionRecord) -> Job:
    return Job(
        id=record.id,
        status=JobStatus(record.status),
        created_at=_as_utc(record.created_at),
        updated_at=_as_utc(record.updated_at),
        progress_message=record.progress_message,
        progress_step=record.progress_step,
        quality_score=record.quality_score,
        diagnostic_warnings=list(record.diagnostic_warnings or []),
        error=record.error,
        engine=record.engine,
        engine_version=record.engine_version,
        seed=record.seed,
        artifact_dir=record.artifact_dir,
        sink_name=record.sink_name,
        cancellation_requested=record.cancellation_requested,
        spec_id=record.spec_id,
        spec_version=record.spec_version,
        publication_status=record.publication_status,
        quality_results=list(record.quality_results or []),
        revision=record.revision,
        heartbeat_at=_as_utc(record.heartbeat_at),
        deadline_at=_as_utc(record.deadline_at) if record.deadline_at else None,
        worker_id=record.worker_id,
        stage_attempt=record.stage_attempt,
        manifest_pointer=record.manifest_pointer,
    )


# Module-level singleton — durable snapshots, shared by API and worker threads.
from app.core.config import settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402

job_store = JobStore(
    SessionLocal,
    default_deadline_seconds=settings.generation_execution_deadline_seconds,
)
