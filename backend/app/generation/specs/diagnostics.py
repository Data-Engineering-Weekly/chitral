"""Stable, safe compiler diagnostics."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

type DiagnosticScalar = str | int | float | bool | None


class DiagnosticSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class Diagnostic(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=500)
    path: str = Field(default="", max_length=500)
    severity: DiagnosticSeverity = DiagnosticSeverity.ERROR
    details: dict[str, DiagnosticScalar] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", frozen=True)


def sort_diagnostics(diagnostics: list[Diagnostic]) -> tuple[Diagnostic, ...]:
    """Return deterministic path/code/severity ordering."""
    return tuple(
        sorted(
            diagnostics,
            key=lambda item: (item.path, item.code, item.severity.value, item.message),
        )
    )
