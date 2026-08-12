"""ORM persistence for draft identities and immutable published spec versions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


class PublishedVersionImmutableError(RuntimeError):
    """Raised when ORM code tries to mutate or delete a published version."""


_IMMUTABLE_MESSAGE = "Published generation specification versions are immutable"


class GenerationSpecRecord(Base):
    """Stable specification identity containing the one mutable draft."""

    __tablename__ = "generation_specs"
    __table_args__ = (
        CheckConstraint("state = 'draft'", name="ck_generation_specs_state_draft"),
        CheckConstraint("draft_revision >= 1", name="ck_generation_specs_draft_revision"),
    )

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=lambda: f"genspec-{uuid.uuid4()}",
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    draft_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    normalized_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(50), nullable=False)
    last_published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_published_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    versions: Mapped[list[GenerationSpecVersion]] = relationship(
        back_populates="spec",
        order_by="GenerationSpecVersion.version",
        cascade="save-update, merge",
    )


class GenerationSpecVersion(Base):
    """Append-only published specification version."""

    __tablename__ = "generation_spec_versions"
    __table_args__ = (
        UniqueConstraint("spec_id", "version", name="uq_generation_spec_version"),
        UniqueConstraint("spec_id", "content_hash", name="uq_generation_spec_content_hash"),
        CheckConstraint("state = 'published'", name="ck_generation_spec_versions_published"),
        CheckConstraint("version >= 1", name="ck_generation_spec_versions_version"),
    )

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=lambda: f"genspec-version-{uuid.uuid4()}",
    )
    spec_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("generation_specs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="published")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    normalized_payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    compiled_plan: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(50), nullable=False)
    audit_event_id: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    spec: Mapped[GenerationSpecRecord] = relationship(back_populates="versions")


@event.listens_for(GenerationSpecVersion, "before_update", propagate=True)
def _reject_published_update(_mapper: object, _connection: object, _target: object) -> None:
    raise PublishedVersionImmutableError(_IMMUTABLE_MESSAGE)


@event.listens_for(GenerationSpecVersion, "before_delete", propagate=True)
def _reject_published_delete(_mapper: object, _connection: object, _target: object) -> None:
    raise PublishedVersionImmutableError(_IMMUTABLE_MESSAGE)
