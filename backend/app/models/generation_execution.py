"""Durable, privacy-safe execution snapshots and transition history."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


class GenerationExecutionRecord(Base):
    """Latest durable execution snapshot, updated through optimistic CAS."""

    __tablename__ = "generation_executions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    progress_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    progress_step: Mapped[str | None] = mapped_column(String(50), nullable=True)
    stage_attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quality_score: Mapped[float | None] = mapped_column(nullable=True)
    diagnostic_warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    engine: Mapped[str | None] = mapped_column(String(50), nullable=True)
    engine_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    seed: Mapped[int | None] = mapped_column(nullable=True)
    artifact_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    manifest_pointer: Mapped[str | None] = mapped_column(Text, nullable=True)
    sink_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    cancellation_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    spec_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    spec_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publication_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="unpublished"
    )
    quality_results: Mapped[list[dict[str, object]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    events: Mapped[list[GenerationExecutionEvent]] = relationship(
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="GenerationExecutionEvent.sequence",
    )


class GenerationExecutionEvent(Base):
    """Append-only state/stage audit event containing no source values."""

    __tablename__ = "generation_execution_events"
    __table_args__ = (
        UniqueConstraint("execution_id", "sequence", name="uq_generation_execution_event_sequence"),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: f"genexec-event-{uuid.uuid4()}"
    )
    execution_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("generation_executions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(50), nullable=True)
    stage_attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    execution: Mapped[GenerationExecutionRecord] = relationship(back_populates="events")
