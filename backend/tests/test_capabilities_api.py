"""Capability discovery is public-safe and server-authoritative."""

from app.core.config import settings


def test_capabilities_default_to_disabled(isolated_client) -> None:
    response = isolated_client.get("/api/capabilities")

    assert response.status_code == 200
    assert response.json() == {
        "schema_version": 1,
        "generation": {
            "generation_specs": False,
            "temporal_generation": False,
            "journey_generation": False,
            "generation_preview": False,
            "lakehouse_publication": False,
            "execution_max_tables": 50,
            "execution_max_rows": 100_000_000,
            "execution_max_active_jobs": 8,
        },
    }


def test_capabilities_reflect_only_server_settings(isolated_client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "generation_specs_enabled", True)
    monkeypatch.setattr(settings, "journey_generation_enabled", True)
    monkeypatch.setattr(settings, "generation_preview_enabled", True)

    payload = isolated_client.get("/api/capabilities").json()

    assert payload["generation"]["generation_specs"] is True
    assert payload["generation"]["journey_generation"] is True
    assert payload["generation"]["generation_preview"] is True
    assert "destination" not in str(payload).lower()
