"""Unit tests for connector import helpers."""

from __future__ import annotations

from app.api.import_helpers import (
    create_import_relationship_if_new,
    import_batch_position_offset,
    relationship_edge_id,
    resolve_import_dataset_name,
)
from app.schemas import RelationshipCreate


class _Pos:
    def __init__(self, x: float, y: float = 0.0):
        self.position_x = x
        self.position_y = y


class TestImportBatchPositionOffset:
    def test_empty_canvas_no_offset(self):
        assert import_batch_position_offset([]) == (0.0, 0.0)

    def test_offsets_right_of_existing_bbox(self):
        assert import_batch_position_offset([_Pos(0), _Pos(350)]) == (750.0, 0.0)


def _create_users_orders(client) -> tuple[str, str]:
    users = client.post(
        "/api/datasets",
        json={
            "name": "users",
            "type": "dimension",
            "fields": [{"name": "user_id", "dataType": "INTEGER", "isPrimaryKey": True}],
        },
    ).json()["id"]
    orders = client.post(
        "/api/datasets",
        json={
            "name": "orders",
            "type": "fact",
            "fields": [{"name": "user_id", "dataType": "INTEGER"}],
        },
    ).json()["id"]
    return users, orders


class TestResolveImportDatasetName:
    def test_no_collision_creates_as_is(self):
        decision = resolve_import_dataset_name(
            "users",
            "ds-a",
            existing_datasource_by_name={},
            occupied_names=set(),
            disambiguator="postgres",
        )
        assert decision.action == "create"
        assert decision.name == "users"
        assert decision.warning is None

    def test_same_source_skips(self):
        decision = resolve_import_dataset_name(
            "users",
            "ds-a",
            existing_datasource_by_name={"users": "ds-a"},
            occupied_names={"users"},
            disambiguator="postgres",
        )
        assert decision.action == "skip"
        assert "already exists" in (decision.warning or "")

    def test_both_adhoc_null_skips(self):
        decision = resolve_import_dataset_name(
            "users",
            None,
            existing_datasource_by_name={"users": None},
            occupied_names={"users"},
            disambiguator="mysql",
        )
        assert decision.action == "skip"

    def test_cross_source_renames_with_warning(self):
        decision = resolve_import_dataset_name(
            "users",
            "ds-pg",
            existing_datasource_by_name={"users": "ds-mongo"},
            occupied_names={"users"},
            disambiguator="postgres",
        )
        assert decision.action == "create"
        assert decision.name == "users (postgres)"
        assert "Imported as 'users (postgres)'" in (decision.warning or "")
        assert "another source" in (decision.warning or "")

    def test_null_vs_saved_renames(self):
        decision = resolve_import_dataset_name(
            "users",
            "ds-pg",
            existing_datasource_by_name={"users": None},
            occupied_names={"users"},
            disambiguator="postgres",
        )
        assert decision.action == "create"
        assert decision.name == "users (postgres)"

    def test_suffix_collision_appends_counter(self):
        decision = resolve_import_dataset_name(
            "users",
            "ds-c",
            existing_datasource_by_name={
                "users": "ds-a",
                "users (postgres)": "ds-b",
            },
            occupied_names={"users", "users (postgres)"},
            disambiguator="postgres",
        )
        assert decision.name == "users (postgres) (2)"


class TestImportRelationshipIfNew:
    def test_skips_when_edge_id_exists(self, isolated_client):
        client = isolated_client
        users, orders = _create_users_orders(client)
        edge_id = relationship_edge_id(users, orders)
        client.post(
            "/api/relationships",
            json={
                "id": edge_id,
                "sourceId": users,
                "targetId": orders,
                "relationshipType": "one_to_many",
            },
        )

        from app.core.database import SessionLocal

        db = SessionLocal()
        warnings: list[str] = []
        try:
            created = create_import_relationship_if_new(
                db,
                source_id=users,
                target_id=orders,
                source_label="users",
                target_label="orders",
                resolved=RelationshipCreate(
                    sourceId=users,
                    targetId=orders,
                    relationshipType="one_to_many",
                    connectorSource="postgres",
                ),
                warnings=warnings,
            )
            db.commit()
        finally:
            db.close()

        assert created is False
        assert len(warnings) == 1
        assert "already exists" in warnings[0]
        assert len(client.get("/api/relationships").json()) == 1
