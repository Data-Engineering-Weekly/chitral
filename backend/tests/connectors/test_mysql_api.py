"""Integration tests for MySQL connector API routes."""

from __future__ import annotations

import os
import uuid

import pytest


@pytest.fixture()
def client(isolated_client):
    return isolated_client


@pytest.fixture()
def mysql_creds() -> dict:
    url = os.environ.get("TEST_MYSQL_URL")
    if not url:
        pytest.skip("TEST_MYSQL_URL not set")
    from urllib.parse import urlparse

    parsed = urlparse(url)
    db = (parsed.path or "/synthlayer_test").lstrip("/")
    return {
        "connector_type": "mysql",
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 3307,
        "user": parsed.username or "root",
        "password": parsed.password or "",
        "database": db,
        "ssl": False,
    }


@pytest.fixture()
def mysql_api_db(mysql_creds: dict):
    from app.connectors.mysql.client import MySQLConfig

    config = MySQLConfig(
        host=mysql_creds["host"],
        port=mysql_creds["port"],
        user=mysql_creds["user"],
        password=mysql_creds["password"],
        database=mysql_creds["database"],
        ssl=mysql_creds["ssl"],
    )
    conn = config.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            cur.execute("""
                CREATE TABLE users (
                    user_id INT AUTO_INCREMENT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id INT AUTO_INCREMENT PRIMARY KEY,
                    user_id INT NOT NULL,
                    amount DECIMAL(10, 2) NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)
            cur.execute(
                "INSERT INTO users (email) VALUES ('a@x.com'), ('b@x.com')",
            )
            cur.execute(
                "INSERT INTO orders (user_id, amount) VALUES (1, 10.0), (1, 20.0), (2, 5.0)",
            )
        conn.commit()
        yield mysql_creds
    finally:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
        conn.close()


@pytest.mark.integration
class TestMySQLConnectorApi:
    def test_test_connection(self, client, mysql_creds):
        resp = client.post("/api/connectors/mysql/test", json=mysql_creds)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert mysql_creds["database"] in data["databases"]

    def test_introspect(self, client, mysql_api_db):
        creds = mysql_api_db
        resp = client.post(
            "/api/connectors/mysql/introspect",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": creds["database"],
            },
        )
        assert resp.status_code == 200
        names = {t["name"].lower() for t in resp.json()}
        assert names >= {"users", "orders"}

    def test_infer_relationships(self, client, mysql_api_db):
        creds = mysql_api_db
        resp = client.post(
            "/api/connectors/mysql/infer-relationships",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": creds["database"],
                "table_names": ["users", "orders"],
            },
        )
        assert resp.status_code == 200
        rels = resp.json()["relationships"]
        assert len(rels) == 1
        assert rels[0]["source_table"].lower() == "users"
        assert rels[0]["target_table"].lower() == "orders"
        assert rels[0]["confidence"] == 1.0

    def test_import_creates_datasets_and_relationship(
        self,
        client,
        mysql_api_db,
    ):
        creds = mysql_api_db
        resp = client.post(
            "/api/connectors/mysql/import",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": creds["database"],
                "tables": ["users", "orders"],
                "infer_relationships": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["datasets_created"] == 2
        assert data["relationships_created"] == 1

        rels = client.get("/api/relationships").json()
        mysql_rels = [
            r
            for r in rels
            if r.get("connector_source") == "mysql" and r.get("source_column") == "user_id"
        ]
        assert len(mysql_rels) >= 1


@pytest.mark.integration
class TestMySQLDataSourceApi:
    def test_datasource_round_trip(self, client, mysql_api_db):
        creds = mysql_api_db
        name = f"mysql-test-{uuid.uuid4().hex[:8]}"
        create = client.post(
            "/api/datasources",
            json={
                "name": name,
                "connector_type": "mysql",
                "config": creds,
                "database": creds["database"],
                "schema_name": creds["database"],
            },
        )
        assert create.status_code == 201, create.text
        source_id = create.json()["id"]
        assert "host" in create.json()["config_summary"]

        test = client.post(f"/api/datasources/{source_id}/test")
        assert test.status_code == 200
        assert test.json()["success"] is True

        intro = client.post(f"/api/datasources/{source_id}/introspect")
        assert intro.status_code == 200
        assert {t["name"].lower() for t in intro.json()} >= {"users", "orders"}

        imp = client.post(
            f"/api/datasources/{source_id}/import",
            json={"tables": ["users"], "infer_relationships": False},
        )
        assert imp.status_code == 200
        assert imp.json()["datasets_created"] == 1

        client.delete(f"/api/datasources/{source_id}")


@pytest.mark.integration
class TestMySQLSynthesisDispatch:
    def test_synthesis_job_accepts_mysql_credentials(
        self,
        client,
        mysql_api_db,
    ):
        creds = mysql_api_db
        schema = creds["database"]
        imp = client.post(
            "/api/connectors/mysql/import",
            json={
                "credentials": creds,
                "database": creds["database"],
                "schema_name": schema,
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
                "schema_name": schema,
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
