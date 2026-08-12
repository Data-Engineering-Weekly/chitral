"""Typed seams for versioned generation planning and execution.

Phase 0 defines dependency direction only. Concrete specification, temporal,
journey, and Lakehouse implementations arrive behind disabled capabilities in
later phases.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol, TypeVar

ENGINE_VERSION = "profile-v1"

SpecT = TypeVar("SpecT", contravariant=True)
PlanOutT = TypeVar("PlanOutT", covariant=True)
PlanInT = TypeVar("PlanInT", contravariant=True)
BatchInT = TypeVar("BatchInT", contravariant=True)
BatchOutT = TypeVar("BatchOutT", covariant=True)
ManifestT = TypeVar("ManifestT", covariant=True)


class PlanCompiler(Protocol[SpecT, PlanOutT]):
    """Compile a validated, immutable specification into a frozen plan."""

    def compile(self, specification: SpecT) -> PlanOutT:
        """Return the immutable execution plan or raise a typed compile error."""
        ...


class CancellationSignal(Protocol):
    """Cooperative cancellation/deadline boundary for bounded work."""

    @property
    def deadline(self) -> datetime | None:
        """Return the absolute timezone-aware deadline, when configured."""
        ...

    def checkpoint(self) -> None:
        """Raise a typed cancellation/deadline exception when work must stop."""
        ...


class GenerationStage(Protocol[PlanInT, BatchInT, BatchOutT]):
    """Transform one bounded batch under an immutable generation plan."""

    def process_batch(
        self,
        plan: PlanInT,
        batch: BatchInT,
        *,
        batch_index: int,
        cancellation: CancellationSignal,
    ) -> BatchOutT:
        """Process one batch without retaining unbounded row state."""
        ...


class OutputDestination(Protocol[PlanInT, BatchInT, ManifestT]):
    """Minimal output seam; Phase 6 defines transactional publication details."""

    def stage_batches(
        self,
        plan: PlanInT,
        batches: Iterable[BatchInT],
        *,
        cancellation: CancellationSignal,
    ) -> None:
        """Write bounded batches to job-scoped, unpublished storage."""
        ...

    def publish(self, plan: PlanInT) -> ManifestT:
        """Publish an accepted staged result and return its immutable manifest."""
        ...

    def abort(self, plan: PlanInT) -> None:
        """Idempotently abandon unpublished output for the plan."""
        ...
