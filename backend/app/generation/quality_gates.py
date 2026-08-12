"""Versioned composable quality gates and server-signed publication attestation."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

QUALITY_REPORT_SCHEMA_VERSION = 1


class QualitySeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKING = "blocking"


class QualityGateResult(BaseModel):
    code: str
    severity: QualitySeverity
    subject: str
    evaluated_count: int
    violation_count: int
    metric: float | int | str | None = None
    threshold: float | int | str | None = None
    safe_message: str

    model_config = ConfigDict(extra="forbid", frozen=True)


class QualityReport(BaseModel):
    schema_version: int = QUALITY_REPORT_SCHEMA_VERSION
    spec_hash: str
    execution_id: str
    accepted: bool
    results: tuple[QualityGateResult, ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class QualityAttestation(BaseModel):
    report: QualityReport
    signature: str

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True, slots=True)
class QualityObservation:
    code: str
    severity: QualitySeverity
    subject: str
    evaluated_count: int
    violation_count: int
    metric: float | int | str | None
    threshold: float | int | str | None
    safe_message: str


class QualityGate(Protocol):
    def evaluate(self, observations: tuple[QualityObservation, ...]) -> Iterable[QualityGateResult]:
        """Return deterministic results for one quality domain."""
        ...


@dataclass(frozen=True, slots=True)
class ObservationGate:
    """Select one stable quality code from typed execution observations."""

    code: str

    def evaluate(self, observations: tuple[QualityObservation, ...]) -> Iterable[QualityGateResult]:
        for observation in observations:
            if observation.code == self.code:
                yield QualityGateResult(
                    code=observation.code,
                    severity=observation.severity,
                    subject=observation.subject,
                    evaluated_count=observation.evaluated_count,
                    violation_count=observation.violation_count,
                    metric=observation.metric,
                    threshold=observation.threshold,
                    safe_message=observation.safe_message,
                )


class QualitySigner:
    """Issue/verify attestations; clients cannot assert acceptance themselves."""

    def __init__(self, signing_key: str) -> None:
        if len(signing_key) < 16:
            raise ValueError("quality signing key must contain at least 16 characters")
        self._key = signing_key.encode("utf-8")

    @staticmethod
    def _payload(report: QualityReport) -> bytes:
        return json.dumps(
            report.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    def issue(self, report: QualityReport) -> QualityAttestation:
        signature = hmac.new(self._key, self._payload(report), hashlib.sha256).hexdigest()
        return QualityAttestation(report=report, signature=signature)

    def verify(self, attestation: QualityAttestation, *, execution_id: str) -> bool:
        if attestation.report.execution_id != execution_id:
            return False
        expected = hmac.new(
            self._key,
            self._payload(attestation.report),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, attestation.signature)


class QualityGateRegistry:
    def __init__(self, gates: Iterable[QualityGate]) -> None:
        self._gates = tuple(gates)

    def evaluate(
        self,
        observations: Iterable[QualityObservation],
        *,
        spec_hash: str,
        execution_id: str,
    ) -> QualityReport:
        frozen = tuple(observations)
        results = tuple(
            sorted(
                (result for gate in self._gates for result in gate.evaluate(frozen)),
                key=lambda item: (item.code, item.subject, item.severity.value),
            )
        )
        accepted = not any(
            result.severity is QualitySeverity.BLOCKING and result.violation_count > 0
            for result in results
        )
        return QualityReport(
            spec_hash=spec_hash,
            execution_id=execution_id,
            accepted=accepted,
            results=results,
        )


QUALITY_CODES = (
    "SCHEMA_CONTRACT_VIOLATION",
    "ROW_COUNT_VIOLATION",
    "UNIQUENESS_VIOLATION",
    "FK_ORPHAN_VIOLATION",
    "ORDERING_VIOLATION",
    "TEMPORAL_RULE_VIOLATION",
    "TRANSITION_RATE_VIOLATION",
    "DELAY_DISTRIBUTION_VIOLATION",
    "CORRELATION_VIOLATION",
    "PRIVACY_POLICY_VIOLATION",
)


def default_quality_registry() -> QualityGateRegistry:
    return QualityGateRegistry(ObservationGate(code) for code in QUALITY_CODES)


class PublicationCandidate(Protocol):
    def stage(self) -> None: ...

    def publish(self) -> str: ...

    def abort(self) -> None: ...


class QualityPublicationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class QualityControlledPublisher:
    """Small Phase-5 guard; Phase 6 adapters sit behind this boundary."""

    def __init__(self, signer: QualitySigner) -> None:
        self._signer = signer

    def publish(
        self,
        attestation: QualityAttestation,
        *,
        execution_id: str,
        candidate: PublicationCandidate,
    ) -> str:
        if not self._signer.verify(attestation, execution_id=execution_id):
            raise QualityPublicationError(
                "QUALITY_ATTESTATION_INVALID",
                "Quality acceptance was not issued for this execution.",
            )
        if not attestation.report.accepted:
            raise QualityPublicationError(
                "QUALITY_GATE_BLOCKED",
                "Blocking quality violations prevent publication.",
            )
        try:
            candidate.stage()
            return candidate.publish()
        except Exception:
            candidate.abort()
            raise
