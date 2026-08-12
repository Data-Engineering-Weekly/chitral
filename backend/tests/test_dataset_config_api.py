"""synthesis_config round-trips through the dataset API and survives the
debounced POST /spec canvas save (the clobber-regression guard)."""

from __future__ import annotations

import pytest


@pytest.fixture()
def client(isolated_client):
    return isolated_client


CONFIG = {
    "discriminator_column": "status",
    "ordering_rules": [{"lower": "created_at", "higher": "shipped_at"}],
    "composite_unique_keys": [["region", "code"]],
}


def _create_dataset(client) -> str:
    resp = client.post(
        "/api/datasets",
        json={
            "name": "orders",
            "type": "fact",
            "fields": [
                {"name": "order_id", "dataType": "INTEGER", "isPrimaryKey": True},
                {"name": "status", "dataType": "VARCHAR"},
                {"name": "created_at", "dataType": "TIMESTAMP"},
                {"name": "shipped_at", "dataType": "TIMESTAMP"},
                {"name": "region", "dataType": "VARCHAR"},
                {"name": "code", "dataType": "VARCHAR"},
            ],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


class TestSynthesisConfigRoundTrip:
    def test_patch_then_get(self, client):
        ds_id = _create_dataset(client)
        resp = client.patch(f"/api/datasets/{ds_id}", json={"synthesis_config": CONFIG})
        assert resp.status_code == 200, resp.text
        assert resp.json()["synthesis_config"] == CONFIG

        got = client.get(f"/api/datasets/{ds_id}").json()
        assert got["synthesis_config"] == CONFIG

    def test_explicit_clear(self, client):
        ds_id = _create_dataset(client)
        client.patch(f"/api/datasets/{ds_id}", json={"synthesis_config": CONFIG})
        resp = client.patch(f"/api/datasets/{ds_id}", json={"synthesis_config": None})
        assert resp.status_code == 200
        assert client.get(f"/api/datasets/{ds_id}").json()["synthesis_config"] is None

    def test_validation_rejects_bad_config(self, client):
        ds_id = _create_dataset(client)
        # same column twice in an ordering rule
        resp = client.patch(
            f"/api/datasets/{ds_id}",
            json={
                "synthesis_config": {
                    "ordering_rules": [{"lower": "created_at", "higher": "created_at"}],
                },
            },
        )
        assert resp.status_code == 422
        # composite group with one column
        resp = client.patch(
            f"/api/datasets/{ds_id}",
            json={
                "synthesis_config": {"composite_unique_keys": [["region"]]},
            },
        )
        assert resp.status_code == 422

    def test_spec_save_does_not_clobber(self, client):
        """The canvas autosave (POST /spec) enumerates dataset fields
        explicitly and must leave synthesis_config untouched."""
        ds_id = _create_dataset(client)
        client.patch(f"/api/datasets/{ds_id}", json={"synthesis_config": CONFIG})

        spec_resp = client.get("/spec")
        assert spec_resp.status_code == 200
        graph = spec_resp.json()

        save_resp = client.post("/spec", json=graph)
        assert save_resp.status_code == 200, save_resp.text

        got = client.get(f"/api/datasets/{ds_id}").json()
        assert got["synthesis_config"] == CONFIG

    def test_stale_spec_save_does_not_clobber_edited_fields(self, client):
        ds_id = _create_dataset(client)
        stale_graph = client.get("/spec").json()
        edited_fields = [
            {"name": "order_id", "data_type": "INTEGER", "is_primary_key": True},
            {"name": "occurred_at", "data_type": "TIMESTAMP"},
        ]
        patched = client.patch(
            f"/api/datasets/{ds_id}",
            json={"fields": edited_fields},
        )
        assert patched.status_code == 200

        saved = client.post("/spec", json=stale_graph)
        assert saved.status_code == 200
        got = client.get(f"/api/datasets/{ds_id}").json()
        assert [field["name"] for field in got["fields"]] == [
            "order_id",
            "occurred_at",
        ]
