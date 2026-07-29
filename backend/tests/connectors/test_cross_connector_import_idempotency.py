"""Cross-connector import idempotency — relationship must not 500 on re-import."""

from __future__ import annotations

import pytest

pytest_plugins = [
    "tests.connectors.test_postgres_api",
    "tests.connectors.test_mysql_api",
]


@pytest.fixture()
def client(isolated_client):
    return isolated_client


def _postgres_import_body(creds: dict) -> dict:
    return {
        "credentials": creds,
        "database": creds["database"],
        "schema_name": "public",
        "tables": ["users", "orders"],
        "infer_relationships": True,
    }


def _mysql_import_body(creds: dict) -> dict:
    return {
        "credentials": creds,
        "database": creds["database"],
        "schema_name": creds["database"],
        "tables": ["users", "orders"],
        "infer_relationships": True,
    }


@pytest.mark.integration
class TestCrossConnectorImportIdempotency:
    def test_mysql_import_after_postgres_same_names(
        self,
        client,
        postgres_api_db,
        mysql_api_db,
    ):
        pg = postgres_api_db
        my = mysql_api_db

        first = client.post("/api/connectors/postgres/import", json=_postgres_import_body(pg))
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["datasets_created"] == 2
        assert first_body["relationships_created"] == 1

        second = client.post("/api/connectors/mysql/import", json=_mysql_import_body(my))
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["datasets_created"] == 0
        assert second_body["relationships_created"] == 0
        assert any("already exists" in w for w in second_body["warnings"])

        rels = client.get("/api/relationships").json()
        assert len(rels) == 1

    def test_postgres_reimport_same_tables(
        self,
        client,
        postgres_api_db,
    ):
        pg = postgres_api_db
        body = _postgres_import_body(pg)

        first = client.post("/api/connectors/postgres/import", json=body)
        assert first.status_code == 200, first.text
        assert first.json()["relationships_created"] == 1

        second = client.post("/api/connectors/postgres/import", json=body)
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["datasets_created"] == 0
        assert second_body["relationships_created"] == 0
        assert any("already exists" in w for w in second_body["warnings"])

        rels = client.get("/api/relationships").json()
        assert len(rels) == 1
