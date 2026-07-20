"""Unit tests for connector import relationship idempotency."""
from __future__ import annotations

from app.api.import_helpers import create_import_relationship_if_new, relationship_edge_id
from app.schemas import RelationshipCreate


def _create_users_orders(client) -> tuple[str, str]:
    users = client.post("/api/datasets", json={
        "name": "users",
        "type": "dimension",
        "fields": [{"name": "user_id", "dataType": "INTEGER", "isPrimaryKey": True}],
    }).json()["id"]
    orders = client.post("/api/datasets", json={
        "name": "orders",
        "type": "fact",
        "fields": [{"name": "user_id", "dataType": "INTEGER"}],
    }).json()["id"]
    return users, orders


class TestImportRelationshipIfNew:
    def test_skips_when_edge_id_exists(self, isolated_client):
        client = isolated_client
        users, orders = _create_users_orders(client)
        edge_id = relationship_edge_id(users, orders)
        client.post("/api/relationships", json={
            "id": edge_id,
            "sourceId": users,
            "targetId": orders,
            "relationshipType": "one_to_many",
        })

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
