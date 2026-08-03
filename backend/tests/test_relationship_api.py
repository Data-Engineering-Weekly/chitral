"""F3: correlated_fanout on the relationship API + /spec preservation."""

from __future__ import annotations

import pytest


@pytest.fixture()
def client(isolated_client):
    return isolated_client


def _make_graph(client) -> tuple[str, str, str]:
    ids = []
    for name in ("users", "orders"):
        resp = client.post(
            "/api/datasets",
            json={
                "name": name,
                "type": "dimension",
                "fields": [
                    {"name": "user_id", "dataType": "INTEGER", "isPrimaryKey": name == "users"}
                ],
            },
        )
        ids.append(resp.json()["id"])
    rel = client.post(
        "/api/relationships",
        json={
            "sourceId": ids[0],
            "targetId": ids[1],
            "relationshipType": "one_to_many",
            "columnPairs": [
                {"source_column": "user_id", "target_column": "user_id", "role": "join_key"}
            ],
            "correlatedFanout": True,
        },
    )
    assert rel.status_code == 201, rel.text
    return ids[0], ids[1], rel.json()["id"]


class TestCorrelatedFanoutApi:
    def test_create_with_flag(self, client):
        _, _, rel_id = _make_graph(client)
        rels = client.get("/api/relationships").json()
        rel = next(r for r in rels if r["id"] == rel_id)
        assert rel["correlated_fanout"] is True

    def test_patch_toggle(self, client):
        _, _, rel_id = _make_graph(client)
        resp = client.patch(f"/api/relationships/{rel_id}", json={"correlated_fanout": False})
        assert resp.status_code == 200
        assert resp.json()["correlated_fanout"] is False

        resp = client.patch(f"/api/relationships/{rel_id}", json={"correlatedFanout": True})
        assert resp.json()["correlated_fanout"] is True

    def test_patch_unknown_404(self, client):
        resp = client.patch("/api/relationships/nope", json={"correlated_fanout": True})
        assert resp.status_code == 404

    def test_spec_save_preserves_flagged_edge(self, client):
        """A flagged edge missing from the canvas payload must survive the
        debounced /spec save (same guard as column_pairs edges)."""
        _, _, rel_id = _make_graph(client)
        graph = client.get("/spec").json()
        graph["edges"] = []  # canvas hasn't rendered the edge yet
        resp = client.post("/spec", json=graph)
        assert resp.status_code == 200
        rels = client.get("/api/relationships").json()
        assert any(r["id"] == rel_id for r in rels)

    def test_spec_save_preserves_connector_inferred_edge(self, client):
        """Connector-import edges (is_inferred, often empty column_pairs) must
        survive a stale empty-canvas POST /spec."""
        ids = []
        for name in ("parents", "children"):
            resp = client.post(
                "/api/datasets",
                json={
                    "name": name,
                    "type": "dimension",
                    "fields": [
                        {"name": "id", "dataType": "INTEGER", "isPrimaryKey": name == "parents"}
                    ],
                },
            )
            ids.append(resp.json()["id"])
        rel = client.post(
            "/api/relationships",
            json={
                "sourceId": ids[0],
                "targetId": ids[1],
                "relationshipType": "one_to_many",
                "sourceHandle": "id",
                "targetHandle": "id",
                "is_inferred": True,
                "connector_source": "postgres",
                "source_column": "id",
                "target_column": "id",
                # intentionally no columnPairs — matches connector import shape
            },
        )
        assert rel.status_code == 201, rel.text
        rel_id = rel.json()["id"]

        graph = client.get("/spec").json()
        graph["edges"] = []
        resp = client.post("/spec", json=graph)
        assert resp.status_code == 200

        rels = client.get("/api/relationships").json()
        assert any(r["id"] == rel_id for r in rels)


class TestConditioningColumnApi:
    def test_create_and_patch_round_trip(self, client):
        _, _, rel_id = _make_graph(client)
        resp = client.patch(f"/api/relationships/{rel_id}", json={"conditioningColumn": "segment"})
        assert resp.status_code == 200
        assert resp.json()["conditioning_column"] == "segment"

        rels = client.get("/api/relationships").json()
        rel = next(r for r in rels if r["id"] == rel_id)
        assert rel["conditioning_column"] == "segment"

        # clear it
        resp = client.patch(f"/api/relationships/{rel_id}", json={"conditioning_column": None})
        assert resp.json()["conditioning_column"] is None

    def test_create_with_conditioning_column(self, client):
        ids = []
        for name in ("segments", "events"):
            resp = client.post(
                "/api/datasets",
                json={
                    "name": name,
                    "type": "dimension",
                    "fields": [
                        {
                            "name": "seg_id",
                            "dataType": "INTEGER",
                            "isPrimaryKey": name == "segments",
                        },
                        {"name": "tier", "dataType": "STRING"},
                    ],
                },
            )
            ids.append(resp.json()["id"])
        rel = client.post(
            "/api/relationships",
            json={
                "sourceId": ids[0],
                "targetId": ids[1],
                "columnPairs": [
                    {"source_column": "seg_id", "target_column": "seg_id", "role": "join_key"}
                ],
                "conditioningColumn": "tier",
            },
        )
        assert rel.status_code == 201
        assert rel.json()["conditioning_column"] == "tier"

    def test_spec_save_preserves_conditioning_only_edge(self, client):
        ids = []
        for name in ("p_tbl", "c_tbl"):
            resp = client.post(
                "/api/datasets",
                json={
                    "name": name,
                    "type": "dimension",
                    "fields": [
                        {"name": "k", "dataType": "INTEGER", "isPrimaryKey": name == "p_tbl"}
                    ],
                },
            )
            ids.append(resp.json()["id"])
        rel = client.post(
            "/api/relationships",
            json={
                "sourceId": ids[0],
                "targetId": ids[1],
                "conditioningColumn": "k",  # no column_pairs, no fanout flag
            },
        )
        rel_id = rel.json()["id"]
        graph = client.get("/spec").json()
        graph["edges"] = []
        client.post("/spec", json=graph)
        rels = client.get("/api/relationships").json()
        assert any(r["id"] == rel_id for r in rels)

    def test_spec_edge_data_includes_conditioning(self, client):
        _, _, rel_id = _make_graph(client)
        client.patch(f"/api/relationships/{rel_id}", json={"conditioningColumn": "tier"})
        graph = client.get("/spec").json()
        edge = next(e for e in graph["edges"] if e["id"] == rel_id)
        assert edge["data"]["conditioningColumn"] == "tier"
