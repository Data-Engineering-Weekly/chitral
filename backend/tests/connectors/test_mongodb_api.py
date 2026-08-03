"""Integration tests for MongoDB connector API routes."""

from __future__ import annotations

import os
import uuid

import pytest

from app.connectors.mongodb.client import DEFAULT_SCHEMA


@pytest.fixture()
def client(isolated_client):
    return isolated_client


@pytest.fixture()
def mongodb_creds() -> dict:
    url = os.environ.get("TEST_MONGODB_URL")
    if not url:
        pytest.skip("TEST_MONGODB_URL not set")
    return {
        "connector_type": "mongodb",
        "uri": url,
    }


@pytest.fixture()
def mongodb_api_db(mongodb_creds: dict):
    from app.connectors.mongodb.client import MongoDBConfig

    config = MongoDBConfig(uri=mongodb_creds["uri"])
    client = config.connect()
    db = client["synthlayer_test"]
    try:
        db.drop_collection("users")
        db.drop_collection("orders")
        db["users"].insert_many(
            [
                {"_id": 1, "email": "a@x.com", "country": "US"},
                {"_id": 2, "email": "b@x.com", "country": "DE"},
            ]
        )
        db["orders"].insert_many(
            [
                {"_id": 1, "user_id": 1, "amount": 10.0},
                {"_id": 2, "user_id": 1, "amount": 20.0},
                {"_id": 3, "user_id": 2, "amount": 5.0},
            ]
        )
        yield mongodb_creds
    finally:
        db.drop_collection("users")
        db.drop_collection("orders")
        client.close()


@pytest.mark.integration
class TestMongoDBConnectorApi:
    def test_test_connection(self, client, mongodb_creds):
        resp = client.post("/api/connectors/mongodb/test", json=mongodb_creds)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert isinstance(data["databases"], list)

    def test_introspect(self, client, mongodb_api_db):
        creds = mongodb_api_db
        resp = client.post(
            "/api/connectors/mongodb/introspect",
            json={
                "credentials": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
            },
        )
        assert resp.status_code == 200
        names = {t["name"] for t in resp.json()}
        assert names >= {"users", "orders"}
        assert all(t["schema"] == DEFAULT_SCHEMA for t in resp.json())

    def test_infer_relationships_empty(self, client, mongodb_api_db):
        creds = mongodb_api_db
        resp = client.post(
            "/api/connectors/mongodb/infer-relationships",
            json={
                "credentials": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
                "table_names": ["users", "orders"],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["relationships"] == []

    def test_import_creates_datasets_no_relationships(
        self,
        client,
        mongodb_api_db,
    ):
        creds = mongodb_api_db
        resp = client.post(
            "/api/connectors/mongodb/import",
            json={
                "credentials": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
                "tables": ["users", "orders"],
                "infer_relationships": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["datasets_created"] == 2
        assert data["relationships_created"] == 0


@pytest.mark.integration
class TestMongoDBDataSourceApi:
    def test_datasource_round_trip(self, client, mongodb_api_db):
        creds = mongodb_api_db
        name = f"mongodb-test-{uuid.uuid4().hex[:8]}"
        create = client.post(
            "/api/datasources",
            json={
                "name": name,
                "connector_type": "mongodb",
                "config": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
            },
        )
        assert create.status_code == 201, create.text
        source_id = create.json()["id"]
        summary = create.json()["config_summary"]
        assert summary.startswith("mongodb")
        assert "@" not in summary  # credentials redacted

        test = client.post(f"/api/datasources/{source_id}/test")
        assert test.status_code == 200
        assert test.json()["success"] is True

        intro = client.post(f"/api/datasources/{source_id}/introspect")
        assert intro.status_code == 200
        assert {t["name"] for t in intro.json()} >= {"users", "orders"}

        imp = client.post(
            f"/api/datasources/{source_id}/import",
            json={"tables": ["users"], "infer_relationships": False},
        )
        assert imp.status_code == 200
        assert imp.json()["datasets_created"] == 1
        assert imp.json()["relationships_created"] == 0

        client.delete(f"/api/datasources/{source_id}")


@pytest.mark.integration
class TestMongoDBSynthesisDispatch:
    def test_synthesis_job_accepts_mongodb_credentials(
        self,
        client,
        mongodb_api_db,
    ):
        creds = mongodb_api_db
        imp = client.post(
            "/api/connectors/mongodb/import",
            json={
                "credentials": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
                "tables": ["users"],
                "infer_relationships": False,
            },
        )
        assert imp.status_code == 200
        ds_id = imp.json()["dataset_ids"][0]

        gen = client.post(
            "/api/synthetic/generate",
            json={
                "credentials": creds,
                "database": "synthlayer_test",
                "schema_name": DEFAULT_SCHEMA,
                "tables": [{"dataset_id": ds_id, "table_name": "users"}],
                "scale": 0.5,
                "seed": 42,
            },
        )
        assert gen.status_code == 202, gen.text
        job_id = gen.json()["job_id"]

        import time

        status = {}
        for _ in range(60):
            status = client.get(f"/api/synthetic/jobs/{job_id}").json()
            if status["status"] in ("done", "failed"):
                break
            time.sleep(0.5)

        assert status["status"] == "done", status.get("error")
        assert status["quality_score"] is not None
