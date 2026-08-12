# ruff: noqa: F811
from __future__ import annotations

import pytest

from app.generation.admission import (
    ArtifactQuotaSignal,
    ExecutionLimits,
    ResourceAdmissionError,
    admit_compiled_execution,
    admit_profiled_execution,
)
from app.generation.specs.compiler import compile_spec
from tests.generation.specs.conftest import compiler_context, relational_spec_factory  # noqa: F401


class _NoCancellation:
    deadline = None

    def checkpoint(self) -> None:
        return


def _plan(relational_spec_factory, compiler_context, **updates):
    result = compile_spec(relational_spec_factory(**updates), compiler_context)
    assert result.plan is not None
    return result.plan


def test_compiled_rows_and_bytes_are_admitted(relational_spec_factory, compiler_context) -> None:
    plan = _plan(relational_spec_factory, compiler_context)
    estimate = admit_compiled_execution(
        plan,
        ExecutionLimits(max_tables=2, max_rows=400, max_estimated_bytes=200_000),
    )

    assert estimate.tables == 2
    assert estimate.rows == 400
    assert estimate.estimated_bytes is not None


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        (ExecutionLimits(1, 1_000, 1_000_000), "EXECUTION_TABLE_LIMIT_EXCEEDED"),
        (ExecutionLimits(2, 399, 1_000_000), "EXECUTION_ROW_LIMIT_EXCEEDED"),
        (ExecutionLimits(2, 1_000, 100), "EXECUTION_BYTE_LIMIT_EXCEEDED"),
    ],
)
def test_compiled_hard_caps_fail_closed(
    relational_spec_factory,
    compiler_context,
    limits,
    code,
) -> None:
    plan = _plan(relational_spec_factory, compiler_context)

    with pytest.raises(ResourceAdmissionError) as caught:
        admit_compiled_execution(plan, limits)

    assert caught.value.code == code


def test_unknown_rows_are_readmitted_after_aggregate_profile(
    relational_spec_factory,
    compiler_context,
) -> None:
    datasets = [
        {"dataset_id": "customers", "table_name": "customers"},
        {"dataset_id": "events", "table_name": "events"},
    ]
    plan = _plan(relational_spec_factory, compiler_context, datasets=datasets)
    limits = ExecutionLimits(max_tables=2, max_rows=1_000, max_estimated_bytes=1_000_000)
    assert admit_compiled_execution(plan, limits).rows is None

    estimate = admit_profiled_execution(
        plan,
        {"customers": 100, "events": 300},
        scale=2.0,
        limits=limits,
    )
    assert estimate.rows == 800

    with pytest.raises(ResourceAdmissionError) as caught:
        admit_profiled_execution(
            plan,
            {"customers": 300, "events": 300},
            scale=2.0,
            limits=limits,
        )
    assert caught.value.code == "EXECUTION_ROW_LIMIT_EXCEEDED"


def test_artifact_disk_quota_is_checked_at_cooperative_boundaries(tmp_path) -> None:
    (tmp_path / "part.parquet").write_bytes(b"x" * 101)
    signal = ArtifactQuotaSignal(_NoCancellation(), tmp_path, maximum_bytes=100)

    with pytest.raises(ResourceAdmissionError) as caught:
        signal.checkpoint()

    assert caught.value.code == "EXECUTION_DISK_LIMIT_EXCEEDED"
