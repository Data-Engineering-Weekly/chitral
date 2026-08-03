"""Integration tests for MySQLSampler against a live MySQL database."""

from __future__ import annotations

import json
import os

import pytest

from app.connectors.base import ConnectorError
from app.connectors.mysql.client import MySQLConfig
from app.connectors.mysql.sampler import MySQLSampler
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo


@pytest.fixture()
def mysql_url() -> str | None:
    return os.environ.get("TEST_MYSQL_URL")


@pytest.fixture()
def mysql_config(mysql_url: str | None) -> MySQLConfig:
    if not mysql_url:
        pytest.skip("TEST_MYSQL_URL not set")
    from urllib.parse import urlparse

    parsed = urlparse(mysql_url)
    return MySQLConfig(
        host=parsed.hostname or "localhost",
        port=parsed.port or 3306,
        user=parsed.username or "root",
        password=parsed.password or "",
        database=(parsed.path or "/synthlayer_test").lstrip("/"),
    )


@pytest.fixture()
def seeded_sample_db(mysql_config: MySQLConfig):
    conn = mysql_config.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS customers")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            cur.execute("""
                CREATE TABLE customers (
                    customer_id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    city VARCHAR(50)
                )
            """)
            cur.executemany(
                "INSERT INTO customers (name, email, city) VALUES (%s, %s, %s)",
                [
                    ("Alice", "alice@example.com", "NYC"),
                    ("Bob", "bob@example.com", "LA"),
                    ("Charlie", "charlie@example.com", None),
                    ("Diana", "diana@example.com", "NYC"),
                    ("Eve", "eve@example.com", "SF"),
                ],
            )
            cur.execute("""
                CREATE TABLE orders (
                    order_id INT AUTO_INCREMENT PRIMARY KEY,
                    customer_id INT NOT NULL,
                    amount DECIMAL(10, 2) NOT NULL,
                    status VARCHAR(50) NOT NULL
                )
            """)
            cur.executemany(
                "INSERT INTO orders (customer_id, amount, status) VALUES (%s, %s, %s)",
                [
                    (1, 29.99, "shipped"),
                    (2, 49.50, "pending"),
                    (3, 12.00, "shipped"),
                    (4, 99.99, "delivered"),
                    (5, 5.00, "shipped"),
                ],
            )
        conn.commit()
        yield mysql_config
    finally:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS customers")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
        conn.close()


@pytest.fixture()
def json_sample_db(mysql_config: MySQLConfig):
    conn = mysql_config.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS events")
            cur.execute("""
                CREATE TABLE events (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    data JSON NOT NULL
                )
            """)
            for i in range(20):
                payload = json.dumps(
                    {
                        "event_type": ["click", "view", "purchase"][i % 3],
                        "amount": round(10.0 + i * 0.5, 2),
                    }
                )
                cur.execute("INSERT INTO events (data) VALUES (%s)", (payload,))
        conn.commit()
        yield mysql_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS events")
        conn.commit()
        conn.close()


@pytest.mark.integration
class TestMySQLSamplerIntegration:
    def test_sample_single_table(self, seeded_sample_db: MySQLConfig):
        sampler = MySQLSampler(seeded_sample_db)
        schema = seeded_sample_db.database
        sample = sampler.sample_table(
            seeded_sample_db.database,
            schema,
            "customers",
        )
        assert sample.table_name == "customers"
        assert sample.schema_name == schema
        assert len(sample.data) == 5
        assert "customer_id" in sample.data.columns

    def test_sample_respects_max_rows(self, seeded_sample_db: MySQLConfig):
        sampler = MySQLSampler(seeded_sample_db)
        schema = seeded_sample_db.database
        sample = sampler.sample_table(
            seeded_sample_db.database,
            schema,
            "orders",
            max_rows=3,
        )
        assert len(sample.data) == 3

    def test_sample_multiple_tables(self, seeded_sample_db: MySQLConfig):
        sampler = MySQLSampler(seeded_sample_db)
        schema = seeded_sample_db.database
        samples = sampler.sample_tables(
            seeded_sample_db.database,
            schema,
            ["customers", "orders"],
        )
        assert len(samples) == 2
        assert samples[0].table_name == "customers"
        assert samples[1].table_name == "orders"
        assert len(samples[0].data) == 5
        assert len(samples[1].data) == 5

    def test_sample_empty_table_raises(self, mysql_config: MySQLConfig):
        conn = mysql_config.connect()
        schema = mysql_config.database
        try:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS empty_table")
                cur.execute("CREATE TABLE empty_table (id INT, name VARCHAR(50))")
            conn.commit()
        finally:
            conn.close()

        sampler = MySQLSampler(mysql_config)
        try:
            with pytest.raises(ConnectorError, match="no rows"):
                sampler.sample_table(mysql_config.database, schema, "empty_table")
        finally:
            conn = mysql_config.connect()
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS empty_table")
            conn.commit()
            conn.close()

    def test_json_few_shot_extraction(self, json_sample_db: MySQLConfig):
        schema_def = JsonColumnSchema(
            column_name="data",
            total_json_rows=20,
            fields=[
                JsonFieldInfo(
                    key_path="event_type",
                    value_type="string",
                    presence_rate=1.0,
                    distinct_count=3,
                ),
                JsonFieldInfo(
                    key_path="amount",
                    value_type="number",
                    presence_rate=1.0,
                    distinct_count=20,
                ),
            ],
        )
        sampler = MySQLSampler(json_sample_db)
        db_schema = json_sample_db.database
        sample = sampler.sample_table(
            json_sample_db.database,
            db_schema,
            "events",
            json_schemas={"data": schema_def},
        )
        assert "data" in sample.data.columns
        assert len(sample.data) == 20
        assert sample.json_samples["data"]
        assert all(isinstance(s, dict) for s in sample.json_samples["data"])
