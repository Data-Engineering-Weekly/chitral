"""Phase 0 safety checks for temporal/journey capability flags."""

from __future__ import annotations

from app.core.config import Settings
from app.schemas.synthetic import SynthesisRequest


def test_temporal_journey_capabilities_default_disabled() -> None:
    settings = Settings(_env_file=None)

    assert settings.generation_specs_enabled is False
    assert settings.temporal_generation_enabled is False
    assert settings.journey_generation_enabled is False
    assert settings.generation_preview_enabled is False
    assert settings.lakehouse_publication_enabled is False


def test_capability_flags_parse_environment(monkeypatch) -> None:
    monkeypatch.setenv("GENERATION_SPECS_ENABLED", "true")
    monkeypatch.setenv("TEMPORAL_GENERATION_ENABLED", "1")
    monkeypatch.setenv("JOURNEY_GENERATION_ENABLED", "yes")
    monkeypatch.setenv("GENERATION_PREVIEW_ENABLED", "on")
    monkeypatch.setenv("LAKEHOUSE_PUBLICATION_ENABLED", "true")

    settings = Settings(_env_file=None)

    assert settings.generation_specs_enabled is True
    assert settings.temporal_generation_enabled is True
    assert settings.journey_generation_enabled is True
    assert settings.generation_preview_enabled is True
    assert settings.lakehouse_publication_enabled is True


def test_existing_request_payload_cannot_enable_capabilities() -> None:
    payload = {
        "datasource_id": "source-id",
        "tables": [{"dataset_id": "dataset-id", "table_name": "events"}],
        "generation_specs_enabled": True,
        "temporal_generation_enabled": True,
        "journey_generation_enabled": True,
        "generation_preview_enabled": True,
        "lakehouse_publication_enabled": True,
    }

    request = SynthesisRequest.model_validate(payload)

    assert (
        not {
            "generation_specs_enabled",
            "temporal_generation_enabled",
            "journey_generation_enabled",
            "generation_preview_enabled",
            "lakehouse_publication_enabled",
        }
        & request.model_dump().keys()
    )
    assert Settings(_env_file=None).journey_generation_enabled is False
