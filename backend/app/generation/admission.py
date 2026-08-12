"""Pure, deterministic resource admission for compiled generation plans."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.generation.contracts import CancellationSignal
from app.generation.specs.compiler import GenerationPlan


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    max_tables: int
    max_rows: int
    max_estimated_bytes: int


@dataclass(frozen=True, slots=True)
class ExecutionEstimate:
    tables: int
    rows: int | None
    estimated_bytes: int | None
    journey_rows: int | None


class ResourceAdmissionError(ValueError):
    """A compiled plan or profiled workload exceeds a configured hard cap."""

    def __init__(self, code: str, message: str, *, actual: int, maximum: int) -> None:
        super().__init__(message)
        self.code = code
        self.actual = actual
        self.maximum = maximum


@dataclass(frozen=True, slots=True)
class ArtifactQuotaSignal:
    """Combine cancellation/deadline checks with a bounded local disk quota."""

    cancellation: CancellationSignal
    artifact_dir: Path
    maximum_bytes: int

    @property
    def deadline(self) -> datetime | None:
        return self.cancellation.deadline

    def checkpoint(self) -> None:
        self.cancellation.checkpoint()
        actual = sum(item.stat().st_size for item in self.artifact_dir.rglob("*") if item.is_file())
        if actual > self.maximum_bytes:
            raise ResourceAdmissionError(
                "EXECUTION_DISK_LIMIT_EXCEEDED",
                "Unaccepted local artifacts exceed the configured disk quota.",
                actual=actual,
                maximum=self.maximum_bytes,
            )


def estimate_execution(plan: GenerationPlan) -> ExecutionEstimate:
    """Estimate rows and bytes solely from immutable compiled plan metadata."""

    journey_rows = (
        plan.journey_state.estimated_maximum_rows if plan.mode.value == "journey_scenario" else None
    )
    rows = journey_rows if journey_rows is not None else plan.estimated_rows
    if rows is None:
        estimated_bytes = None
    else:
        # Conservative logical-row estimate: scalar overhead plus each declared
        # field. Physical output is checked again before publication.
        total_declared_fields = sum(max(len(item.field_types), 1) for item in plan.datasets)
        average_fields = max(1, total_declared_fields // max(len(plan.datasets), 1))
        estimated_bytes = rows * (32 + average_fields * 64)
    return ExecutionEstimate(
        tables=len(plan.datasets),
        rows=rows,
        estimated_bytes=estimated_bytes,
        journey_rows=journey_rows,
    )


def admit_compiled_execution(
    plan: GenerationPlan,
    limits: ExecutionLimits,
) -> ExecutionEstimate:
    """Reject compiled workloads outside the configured execution envelope."""

    estimate = estimate_execution(plan)
    _enforce("EXECUTION_TABLE_LIMIT_EXCEEDED", estimate.tables, limits.max_tables, "tables")
    if estimate.rows is not None:
        _enforce("EXECUTION_ROW_LIMIT_EXCEEDED", estimate.rows, limits.max_rows, "rows")
    if estimate.estimated_bytes is not None:
        _enforce(
            "EXECUTION_BYTE_LIMIT_EXCEEDED",
            estimate.estimated_bytes,
            limits.max_estimated_bytes,
            "estimated bytes",
        )
    return estimate


def admit_profiled_execution(
    plan: GenerationPlan,
    profiled_rows: dict[str, int],
    *,
    scale: float,
    limits: ExecutionLimits,
) -> ExecutionEstimate:
    """Resolve unknown row counts after aggregate profiling and re-admit."""

    base_rows = sum(
        item.output_rows
        if item.output_rows is not None
        else max(1, round(profiled_rows[item.source_name] * scale))
        for item in plan.datasets
    )
    journey_rows = (
        plan.journey_state.estimated_maximum_rows if plan.mode.value == "journey_scenario" else None
    )
    rows = journey_rows if journey_rows is not None else base_rows
    total_declared_fields = sum(max(len(item.field_types), 1) for item in plan.datasets)
    average_fields = max(1, total_declared_fields // max(len(plan.datasets), 1))
    estimated_bytes = rows * (32 + average_fields * 64)
    estimate = ExecutionEstimate(
        tables=len(plan.datasets),
        rows=rows,
        estimated_bytes=estimated_bytes,
        journey_rows=journey_rows,
    )
    _enforce("EXECUTION_ROW_LIMIT_EXCEEDED", rows, limits.max_rows, "rows")
    _enforce(
        "EXECUTION_BYTE_LIMIT_EXCEEDED",
        estimated_bytes,
        limits.max_estimated_bytes,
        "estimated bytes",
    )
    return estimate


def _enforce(code: str, actual: int, maximum: int, label: str) -> None:
    if actual > maximum:
        raise ResourceAdmissionError(
            code,
            f"Execution {label} ({actual}) exceed the configured maximum ({maximum}).",
            actual=actual,
            maximum=maximum,
        )
