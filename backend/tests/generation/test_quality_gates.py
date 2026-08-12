from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.generation.quality_gates import (
    QUALITY_CODES,
    QualityControlledPublisher,
    QualityObservation,
    QualityPublicationError,
    QualitySeverity,
    QualitySigner,
    default_quality_registry,
)


def _observation(
    code: str,
    *,
    severity: QualitySeverity = QualitySeverity.BLOCKING,
    violations: int = 1,
) -> QualityObservation:
    return QualityObservation(
        code=code,
        severity=severity,
        subject="fixture",
        evaluated_count=10,
        violation_count=violations,
        metric=violations,
        threshold=0,
        safe_message="A safe fixture quality result.",
    )


@pytest.mark.parametrize("code", QUALITY_CODES)
def test_each_quality_domain_independently_blocks(code: str) -> None:
    report = default_quality_registry().evaluate(
        [_observation(code)],
        spec_hash="a" * 64,
        execution_id="execution-1",
    )
    assert report.accepted is False
    assert report.results[0].code == code
    assert report.results[0].violation_count == 1


@dataclass
class _Candidate:
    fail_publish: bool = False
    staged: int = 0
    published: int = 0
    aborted: int = 0

    def stage(self) -> None:
        self.staged += 1

    def publish(self) -> str:
        self.published += 1
        if self.fail_publish:
            raise RuntimeError("injected publish failure")
        return "manifest-1"

    def abort(self) -> None:
        self.aborted += 1


def test_warning_only_attestation_publishes_and_is_deterministic() -> None:
    signer = QualitySigner("test-quality-signing-key")
    report = default_quality_registry().evaluate(
        [_observation("TRANSITION_RATE_VIOLATION", severity=QualitySeverity.WARNING)],
        spec_hash="b" * 64,
        execution_id="execution-2",
    )
    assert report.accepted is True
    first = signer.issue(report)
    second = signer.issue(report)
    assert first == second

    candidate = _Candidate()
    manifest_id = QualityControlledPublisher(signer).publish(
        first,
        execution_id="execution-2",
        candidate=candidate,
    )
    assert manifest_id == "manifest-1"
    assert (candidate.staged, candidate.published, candidate.aborted) == (1, 1, 0)


def test_blocking_or_forged_attestation_never_stages_or_publishes() -> None:
    signer = QualitySigner("test-quality-signing-key")
    report = default_quality_registry().evaluate(
        [_observation("PRIVACY_POLICY_VIOLATION")],
        spec_hash="c" * 64,
        execution_id="execution-3",
    )
    attestation = signer.issue(report)
    candidate = _Candidate()
    with pytest.raises(QualityPublicationError, match="Blocking"):
        QualityControlledPublisher(signer).publish(
            attestation,
            execution_id="execution-3",
            candidate=candidate,
        )
    assert (candidate.staged, candidate.published, candidate.aborted) == (0, 0, 0)

    forged = attestation.model_copy(update={"signature": "0" * 64})
    with pytest.raises(QualityPublicationError, match="not issued"):
        QualityControlledPublisher(signer).publish(
            forged,
            execution_id="execution-3",
            candidate=candidate,
        )
    assert (candidate.staged, candidate.published, candidate.aborted) == (0, 0, 0)


def test_publish_failure_aborts_once() -> None:
    signer = QualitySigner("test-quality-signing-key")
    report = default_quality_registry().evaluate(
        [_observation("ROW_COUNT_VIOLATION", violations=0)],
        spec_hash="d" * 64,
        execution_id="execution-4",
    )
    candidate = _Candidate(fail_publish=True)
    with pytest.raises(RuntimeError, match="injected"):
        QualityControlledPublisher(signer).publish(
            signer.issue(report),
            execution_id="execution-4",
            candidate=candidate,
        )
    assert (candidate.staged, candidate.published, candidate.aborted) == (1, 1, 1)
