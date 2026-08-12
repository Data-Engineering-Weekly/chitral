from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.jobs import (
    JobCancellationSignal,
    JobCancelled,
    JobCapacityExceeded,
    JobDeadlineExceeded,
    JobStatus,
    JobStore,
)
from app.models import Base, GenerationExecutionEvent, GenerationExecutionRecord


def test_pending_cancellation_is_terminal_and_cannot_be_resurrected() -> None:
    store = JobStore()
    job = store.create()

    cancelled = store.request_cancel(job.id)
    assert cancelled is not None
    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.cancellation_requested is True

    store.update(job.id, status=JobStatus.RUNNING, progress_message="worker started")
    assert store.get(job.id).status is JobStatus.CANCELLED  # type: ignore[union-attr]
    with pytest.raises(JobCancelled):
        JobCancellationSignal(job.id, store).checkpoint()


def test_running_cancellation_is_observed_at_checkpoint() -> None:
    store = JobStore()
    job = store.create()
    store.update(job.id, status=JobStatus.RUNNING)

    requested = store.request_cancel(job.id)
    assert requested is not None
    assert requested.status is JobStatus.RUNNING
    with pytest.raises(JobCancelled):
        store.checkpoint(job.id)


def _persistent_store(tmp_path, **kwargs):
    engine = create_engine(
        f"sqlite:///{tmp_path}/jobs.db",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    return JobStore(sessions, start_cleanup_thread=False, **kwargs), sessions


def test_durable_snapshot_and_transition_history_survive_new_store(tmp_path) -> None:
    store, sessions = _persistent_store(tmp_path, worker_id="worker-a")
    job = store.create(deadline_seconds=60)
    store.update(job.id, status=JobStatus.RUNNING, progress_step="profiling")
    store.update(job.id, progress_step="generating", progress_message="Generating")

    restarted = JobStore(sessions, start_cleanup_thread=False, worker_id="worker-b")
    loaded = restarted.get(job.id)

    assert loaded is not None
    assert loaded.status is JobStatus.RUNNING
    assert loaded.progress_step == "generating"
    assert loaded.stage_attempt == 2
    assert loaded.deadline_at is not None
    with sessions() as session:
        events = list(
            session.scalars(
                select(GenerationExecutionEvent)
                .where(GenerationExecutionEvent.execution_id == job.id)
                .order_by(GenerationExecutionEvent.sequence)
            )
        )
    assert [event.event_type for event in events] == [
        "created",
        "state_transition",
        "stage_transition",
    ]


def test_persisted_deadline_is_enforced(tmp_path) -> None:
    store, _ = _persistent_store(tmp_path)
    job = store.create(deadline_seconds=-1)

    with pytest.raises(JobDeadlineExceeded):
        store.checkpoint(job.id)
    persisted = store.get(job.id)
    assert persisted is not None
    assert persisted.cancellation_requested is True


def test_stale_execution_reconciliation_is_fail_closed(tmp_path) -> None:
    store, sessions = _persistent_store(tmp_path, worker_id="worker-a")
    job = store.create()
    store.update(job.id, status=JobStatus.RUNNING, progress_step="writing")
    stale_at = datetime.now(UTC) - timedelta(minutes=5)
    with sessions() as session:
        record = session.get(GenerationExecutionRecord, job.id)
        assert record is not None
        record.heartbeat_at = stale_at
        session.commit()

    restarted = JobStore(sessions, start_cleanup_thread=False, worker_id="worker-b")
    assert (
        restarted.reconcile_incomplete(stale_before=datetime.now(UTC) - timedelta(minutes=1)) == 1
    )
    reconciled = restarted.get(job.id)
    assert reconciled is not None
    assert reconciled.status is JobStatus.FAILED
    assert reconciled.publication_status == "unpublished"
    assert reconciled.error is not None


def test_concurrency_admission_is_atomic_with_creation(tmp_path) -> None:
    store, _ = _persistent_store(tmp_path)
    first = store.create(max_active_jobs=1)

    with pytest.raises(JobCapacityExceeded):
        store.create(max_active_jobs=1)

    store.update(first.id, status=JobStatus.DONE)
    second = store.create(max_active_jobs=1)
    assert second.status is JobStatus.PENDING


def test_cleanup_applies_to_durable_jobs_not_loaded_in_memory(tmp_path) -> None:
    store, sessions = _persistent_store(tmp_path)
    artifact = tmp_path / "durable-artifact"
    artifact.mkdir()
    job = store.create()
    store.update(job.id, status=JobStatus.DONE, artifact_dir=str(artifact))
    with sessions() as session:
        record = session.get(GenerationExecutionRecord, job.id)
        assert record is not None
        record.created_at = datetime.now(UTC) - store._RESULT_TTL - timedelta(seconds=1)
        session.commit()

    restarted = JobStore(sessions, start_cleanup_thread=False)
    restarted._cleanup()

    assert not artifact.exists()
    with sessions() as session:
        record = session.get(GenerationExecutionRecord, job.id)
        assert record is not None
        assert record.artifact_dir is None


def test_cross_worker_stale_revision_is_rejected_and_refreshed(tmp_path) -> None:
    first, sessions = _persistent_store(tmp_path, worker_id="worker-a")
    job = first.create()
    second = JobStore(sessions, start_cleanup_thread=False, worker_id="worker-b")
    assert second.get(job.id) is not None

    first.update(job.id, status=JobStatus.RUNNING, progress_step="profiling")
    with pytest.raises(RuntimeError, match="Concurrent execution update rejected"):
        second.update(job.id, status=JobStatus.FAILED, progress_step="stale")

    refreshed = second.get(job.id)
    assert refreshed is not None
    assert refreshed.status is JobStatus.RUNNING
    assert refreshed.progress_step == "profiling"


def test_pending_job_can_be_cancelled_directly_after_restart(tmp_path) -> None:
    first, sessions = _persistent_store(tmp_path, worker_id="worker-a")
    job = first.create()
    restarted = JobStore(sessions, start_cleanup_thread=False, worker_id="worker-b")

    cancelled = restarted.request_cancel(job.id)

    assert cancelled is not None
    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.publication_status == "unpublished"
