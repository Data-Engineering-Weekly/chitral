from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.core.config import settings
from app.generation.preview import (
    GenerationPreviewService,
    PreviewDeadlineExceeded,
    PreviewError,
)
from app.generation.quality_gates import QUALITY_CODES, QualitySigner
from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompilerContext,
    DatasetSnapshot,
    FieldSnapshot,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec
from tests.generation.journey.test_journey_engine import _campaign_payload, _compile
from tests.generation.specs.test_phase2_temporal_mapping import _event, _temporal_spec


class _Cancelled:
    deadline: datetime | None = None

    def checkpoint(self) -> None:
        raise RuntimeError("injected preview cancellation")


def test_campaign_preview_is_stable_bounded_complete_and_side_effect_free() -> None:
    specification_payload = _campaign_payload(discriminator=True, rows=10_000)
    specification = GenerationSpec.model_validate(specification_payload)
    plan = _compile(specification_payload, discriminator=True)
    service = GenerationPreviewService(signing_key="preview-test-signing-key")

    first = service.preview(
        spec_id="campaign-spec",
        version=1,
        specification=specification,
        plan=plan,
        rows_per_table=100,
    )
    second = service.preview(
        spec_id="campaign-spec",
        version=1,
        specification=specification,
        plan=plan,
        rows_per_table=100,
    )

    assert first == second
    assert first.rows_per_table_cap == 100
    assert all(len(table.sample_rows) <= 100 for table in first.tables)
    assert first.serialized_bytes <= 10 * 1024 * 1024
    assert first.timestamp_histograms
    assert all(len(item.bins) <= 20 for item in first.timestamp_histograms)
    assert {item.transition_id for item in first.transitions} == {
        "impression-click",
        "click-conversion",
    }
    codes = {item.code for item in first.quality.report.results}
    assert codes == set(QUALITY_CODES)
    assert first.quality.report.accepted is True
    assert QualitySigner("preview-test-signing-key").verify(
        first.quality,
        execution_id=first.execution_id,
    )
    assert first.projection.estimated_journey_rows is not None


def test_preview_privacy_blocks_secret_fields_and_sanitizes_identifiers_and_uri() -> None:
    payload = _campaign_payload(discriminator=True, rows=100)
    specification = GenerationSpec.model_validate(payload)
    plan = _compile(payload, discriminator=True)
    dataset = next(item for item in plan.datasets if item.dataset_id == "events")
    unsafe = dataset.model_copy(
        update={
            "table_name": "postgresql://user:canary-password@example.invalid/events",
            "field_names": (*dataset.field_names, "email", "password", "api_token"),
            "field_types": (
                *dataset.field_types,
                ("email", "VARCHAR"),
                ("password", "VARCHAR"),
                ("api_token", "VARCHAR"),
            ),
        }
    )
    plan = plan.model_copy(
        update={
            "datasets": tuple(
                unsafe if item.dataset_id == "events" else item for item in plan.datasets
            )
        }
    )
    response = GenerationPreviewService(signing_key="preview-test-signing-key").preview(
        spec_id="privacy-spec",
        version=1,
        specification=specification,
        plan=plan,
        rows_per_table=10,
    )
    serialized = json.dumps(response.model_dump(mode="json"), sort_keys=True)
    assert "canary-password" not in serialized
    assert "postgresql://" not in serialized
    assert "api_token" not in serialized
    events = next(item for item in response.tables if item.dataset_id == "events")
    assert all(str(row["email"]).startswith("syn_") for row in events.sample_rows)
    assert response.quality.report.accepted is False
    privacy = next(
        item for item in response.quality.report.results if item.code == "PRIVACY_POLICY_VIOLATION"
    )
    assert privacy.violation_count == 2


def test_preview_row_byte_and_deadline_caps(monkeypatch) -> None:
    payload = _campaign_payload(discriminator=True, rows=1_000)
    specification = GenerationSpec.model_validate(payload)
    plan = _compile(payload, discriminator=True)
    service = GenerationPreviewService(signing_key="preview-test-signing-key")

    monkeypatch.setattr(settings, "preview_maximum_rows_per_table", 25)
    with pytest.raises(PreviewError) as rows_error:
        service.preview(
            spec_id="cap-spec",
            version=1,
            specification=specification,
            plan=plan,
            rows_per_table=26,
        )
    assert rows_error.value.code == "PREVIEW_ROW_LIMIT_EXCEEDED"

    monkeypatch.setattr(settings, "preview_maximum_rows_per_table", 500)
    monkeypatch.setattr(settings, "preview_maximum_bytes", 100)
    with pytest.raises(PreviewError) as byte_error:
        service.preview(
            spec_id="cap-spec",
            version=1,
            specification=specification,
            plan=plan,
            rows_per_table=10,
        )
    assert byte_error.value.code == "PREVIEW_BYTE_LIMIT_EXCEEDED"

    values = iter((0.0, 0.0, 31.0))
    deadline_service = GenerationPreviewService(
        signing_key="preview-test-signing-key",
        clock=lambda: next(values),
    )
    monkeypatch.setattr(settings, "preview_maximum_bytes", 10 * 1024 * 1024)
    with pytest.raises(PreviewDeadlineExceeded):
        deadline_service.preview(
            spec_id="cap-spec",
            version=1,
            specification=specification,
            plan=plan,
            rows_per_table=10,
        )


def test_preview_diagnostic_count_is_bounded(monkeypatch) -> None:
    payload = _campaign_payload(discriminator=True, rows=500)
    specification = GenerationSpec.model_validate(payload)
    plan = _compile(payload, discriminator=True)
    monkeypatch.setattr(settings, "preview_maximum_diagnostics", 1)
    response = GenerationPreviewService(signing_key="preview-test-signing-key").preview(
        spec_id="diagnostic-spec",
        version=1,
        specification=specification,
        plan=plan,
        rows_per_table=5,
    )
    assert len(response.diagnostics) <= 1


def test_preview_honors_external_cancellation_before_generation() -> None:
    payload = _campaign_payload(discriminator=True, rows=500)
    specification = GenerationSpec.model_validate(payload)
    plan = _compile(payload, discriminator=True)
    with pytest.raises(RuntimeError, match="injected preview cancellation"):
        GenerationPreviewService(signing_key="preview-test-signing-key").preview(
            spec_id="cancelled-spec",
            version=1,
            specification=specification,
            plan=plan,
            rows_per_table=5,
            cancellation=_Cancelled(),
        )


def test_temporal_preview_uses_profile_and_temporal_stages_without_public_artifacts() -> None:
    customer_key = FieldSnapshot("customer_id", "INTEGER", is_primary_key=True)
    customer_fk = FieldSnapshot("customer_id", "INTEGER")
    occurred_at = FieldSnapshot(
        "occurred_at",
        "TIMESTAMP_TZ",
        temporal_profile_available=True,
    )
    context = CompilerContext(
        datasets=(
            DatasetSnapshot("customers", "customers", (customer_key,)),
            DatasetSnapshot(
                "impressions",
                "impressions",
                (
                    FieldSnapshot("impression_id", "INTEGER", True),
                    customer_fk,
                    occurred_at,
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
            DatasetSnapshot(
                "clicks",
                "clicks",
                (
                    FieldSnapshot("click_id", "INTEGER", True),
                    customer_fk,
                    occurred_at,
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            ),
        ),
        relationships=tuple(
            RelationshipSnapshot(
                id=f"customers-{target}",
                source_dataset_id="customers",
                target_dataset_id=target,
                column_pairs=(ColumnPairSnapshot("customer_id", "customer_id"),),
            )
            for target in ("impressions", "clicks")
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )
    specification = _temporal_spec(
        datasets=[
            {"dataset_id": item.id, "table_name": item.name, "output_rows": 30}
            for item in context.datasets
        ],
        relationships=[
            {
                "id": item.id,
                "source_dataset_id": item.source_dataset_id,
                "target_dataset_id": item.target_dataset_id,
            }
            for item in context.relationships
        ],
        events=[_event("impression", "impressions"), _event("click", "clicks")],
        rules=[
            {
                "id": "impression-click",
                "rule_type": "within",
                "anchor": {"kind": "event", "event_id": "impression"},
                "target": {"kind": "event", "event_id": "click"},
                "min_delay_ms": 1_000,
                "max_delay_ms": 60_000,
                "null_behavior": "skip_when_anchor_null",
            }
        ],
    )
    compiled = compile_spec(specification, context)
    assert compiled.valid and compiled.plan is not None

    response = GenerationPreviewService(signing_key="preview-test-signing-key").preview(
        spec_id="temporal-preview",
        version=1,
        specification=specification,
        plan=compiled.plan,
        rows_per_table=20,
    )

    assert all(len(table.sample_rows) <= 20 for table in response.tables)
    assert response.timestamp_histograms, response.tables
    assert response.quality.report.accepted is True
