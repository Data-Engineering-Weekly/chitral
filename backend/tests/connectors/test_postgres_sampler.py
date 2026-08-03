"""Integration tests for PostgresSampler against a live PostgreSQL database."""

from __future__ import annotations

import json
import os

import pytest

from app.connectors.base import ConnectorError
from app.connectors.postgres.client import PostgresConfig
from app.connectors.postgres.sampler import PostgresSampler
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo


@pytest.fixture()
def postgres_url() -> str | None:
    return os.environ.get("TEST_POSTGRES_URL")


@pytest.fixture()
def postgres_config(postgres_url: str | None) -> PostgresConfig:
    if not postgres_url:
        pytest.skip("TEST_POSTGRES_URL not set")
    from urllib.parse import urlparse

    parsed = urlparse(postgres_url)
    return PostgresConfig(
        host=parsed.hostname or "localhost",
        port=parsed.port or 5432,
        user=parsed.username or "postgres",
        password=parsed.password or "",
        database=(parsed.path or "/postgres").lstrip("/"),
        sslmode="disable",
    )


@pytest.fixture()
def seeded_sample_db(postgres_config: PostgresConfig):
    conn = postgres_config.connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS customers")
            cur.execute("""
                CREATE TABLE customers (
                    customer_id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    city TEXT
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
                    order_id SERIAL PRIMARY KEY,
                    customer_id INTEGER NOT NULL,
                    amount NUMERIC(10, 2) NOT NULL,
                    status TEXT NOT NULL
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
        yield postgres_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS customers")
        conn.close()


@pytest.fixture()
def json_sample_db(postgres_config: PostgresConfig):
    conn = postgres_config.connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS events")
            cur.execute("""
                CREATE TABLE events (
                    id SERIAL PRIMARY KEY,
                    data JSONB NOT NULL
                )
            """)
            for i in range(20):
                payload = json.dumps(
                    {
                        "event_type": ["click", "view", "purchase"][i % 3],
                        "amount": round(10.0 + i * 0.5, 2),
                    }
                )
                cur.execute("INSERT INTO events (data) VALUES (%s::jsonb)", (payload,))
        yield postgres_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS events")
        conn.close()


@pytest.mark.integration
class TestPostgresSamplerIntegration:
    def test_sample_single_table(self, seeded_sample_db: PostgresConfig):
        sampler = PostgresSampler(seeded_sample_db)
        sample = sampler.sample_table(
            seeded_sample_db.database,
            "public",
            "customers",
        )
        assert sample.table_name == "customers"
        assert sample.schema_name == "public"
        assert len(sample.data) == 5
        assert "customer_id" in sample.data.columns

    def test_sample_respects_max_rows(self, seeded_sample_db: PostgresConfig):
        sampler = PostgresSampler(seeded_sample_db)
        sample = sampler.sample_table(
            seeded_sample_db.database,
            "public",
            "orders",
            max_rows=3,
        )
        assert len(sample.data) == 3

    def test_sample_multiple_tables(self, seeded_sample_db: PostgresConfig):
        sampler = PostgresSampler(seeded_sample_db)
        samples = sampler.sample_tables(
            seeded_sample_db.database,
            "public",
            ["customers", "orders"],
        )
        assert len(samples) == 2
        assert samples[0].table_name == "customers"
        assert samples[1].table_name == "orders"
        assert len(samples[0].data) == 5
        assert len(samples[1].data) == 5

    def test_sample_empty_table_raises(self, postgres_config: PostgresConfig):
        conn = postgres_config.connect()
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS empty_table")
                cur.execute("CREATE TABLE empty_table (id INTEGER, name TEXT)")
        finally:
            conn.close()

        sampler = PostgresSampler(postgres_config)
        try:
            with pytest.raises(ConnectorError, match="no rows"):
                sampler.sample_table(
                    postgres_config.database,
                    "public",
                    "empty_table",
                )
        finally:
            conn = postgres_config.connect()
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS empty_table")
            conn.close()

    def test_json_few_shot_extraction(self, json_sample_db: PostgresConfig):
        schema = JsonColumnSchema(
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
        sampler = PostgresSampler(json_sample_db)
        sample = sampler.sample_table(
            json_sample_db.database,
            "public",
            "events",
            json_schemas={"data": schema},
        )
        assert "data" in sample.data.columns
        assert len(sample.data) == 20
        assert sample.json_samples["data"]
        assert all(isinstance(s, dict) for s in sample.json_samples["data"])
