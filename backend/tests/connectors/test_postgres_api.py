"""Integration tests for Postgres connector API routes."""

from __future__ import annotations

import os
import uuid

import pytest


@pytest.fixture()
def client(isolated_client):
    return isolated_client


@pytest.fixture()
def postgres_creds() -> dict:
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL not set")
    from urllib.parse import urlparse

    parsed = urlparse(url)
    return {
        "connector_type": "postgres",
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 5433,
        "user": parsed.username or "postgres",
        "password": parsed.password or "",
        "database": (parsed.path or "/synthlayer_test").lstrip("/"),
        "sslmode": "disable",
    }


@pytest.fixture()
def postgres_api_db(postgres_creds: dict):
    """Seed users/orders for API import + infer tests."""
    from app.connectors.postgres.client import PostgresConfig

    config = PostgresConfig(
        host=postgres_creds["host"],
        port=postgres_creds["port"],
        user=postgres_creds["user"],
        password=postgres_creds["password"],
        database=postgres_creds["database"],
        sslmode=postgres_creds["sslmode"],
    )
    conn = config.connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("""
                CREATE TABLE users (
                    user_id SERIAL PRIMARY KEY,
                    email TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    amount NUMERIC(10, 2) NOT NULL
                )
            """)
            cur.execute(
                "INSERT INTO users (email) VALUES ('a@x.com'), ('b@x.com')",
            )
            cur.execute(
                "INSERT INTO orders (user_id, amount) VALUES (1, 10.0), (1, 20.0), (2, 5.0)",
            )
        yield postgres_creds
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
        conn.close()


@pytest.mark.integration
class TestPostgresConnectorApi:
    def test_test_connection(self, client, postgres_creds):
        resp = client.post("/api/connectors/postgres/test", json=postgres_creds)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert postgres_creds["database"] in data["databases"]

    def test_introspect(self, client, postgres_api_db):
        creds = postgres_api_db
        resp = client.post(
            "/api/connectors/postgres/introspect",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": "public",
            },
        )
        assert resp.status_code == 200
        names = {t["name"] for t in resp.json()}
        assert names >= {"users", "orders"}

    def test_infer_relationships(self, client, postgres_api_db):
        creds = postgres_api_db
        resp = client.post(
            "/api/connectors/postgres/infer-relationships",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": "public",
                "table_names": ["users", "orders"],
            },
        )
        assert resp.status_code == 200
        rels = resp.json()["relationships"]
        assert len(rels) == 1
        assert rels[0]["source_table"] == "users"
        assert rels[0]["target_table"] == "orders"
        assert rels[0]["confidence"] == 1.0

    def test_import_creates_datasets_and_relationship(
        self,
        client,
        postgres_api_db,
    ):
        creds = postgres_api_db
        uuid.uuid4().hex[:8]
        # Avoid idempotency skips from prior runs
        resp = client.post(
            "/api/connectors/postgres/import",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": "public",
                "tables": ["users", "orders"],
                "infer_relationships": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["datasets_created"] == 2
        assert data["relationships_created"] == 1
        assert len(data["dataset_ids"]) == 2

        rels = client.get("/api/relationships").json()
        pg_rels = [
            r
            for r in rels
            if r.get("connector_source") == "postgres" and r.get("source_column") == "user_id"
        ]
        assert len(pg_rels) >= 1


@pytest.mark.integration
class TestPostgresDataSourceApi:
    def test_datasource_round_trip(self, client, postgres_api_db):
        creds = postgres_api_db
        name = f"pg-test-{uuid.uuid4().hex[:8]}"
        create = client.post(
            "/api/datasources",
            json={
                "name": name,
                "connector_type": "postgres",
                "config": creds,
                "database": creds["database"],
                "schema_name": "public",
            },
        )
        assert create.status_code == 201, create.text
        source_id = create.json()["id"]
        assert "host" in create.json()["config_summary"]
        assert "password" not in create.json()["config_summary"]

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

        client.delete(f"/api/datasources/{source_id}")


@pytest.mark.integration
class TestPostgresSynthesisDispatch:
    def test_synthesis_job_accepts_postgres_credentials(
        self,
        client,
        postgres_api_db,
    ):
        creds = postgres_api_db
        # Import datasets onto canvas first
        imp = client.post(
            "/api/connectors/postgres/import",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": "public",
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
                "database": creds["database"],
                "schema_name": "public",
                "tables": [{"dataset_id": ds_id, "table_name": "users"}],
                "scale": 0.5,
                "seed": 42,
            },
        )
        assert gen.status_code == 202, gen.text
        job_id = gen.json()["job_id"]

        import time

        for _ in range(60):
            status = client.get(f"/api/synthetic/jobs/{job_id}").json()
            if status["status"] in ("done", "failed"):
                break
            time.sleep(0.5)

        assert status["status"] == "done", status.get("error")
        assert status["quality_score"] is not None
