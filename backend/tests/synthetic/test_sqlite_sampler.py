"""
Tests for SQLiteSampler — verifies row sampling from SQLite produces correct
TableSample objects with proper DataFrame shapes.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
from app.connectors.sqlite.client import SQLiteConfig
from app.connectors.sqlite.sampler import SQLiteSampler


@pytest.fixture()
def sample_db(tmp_path):
    """Create a SQLite DB with test tables."""
    db_path = str(tmp_path / "test.db")
    conn = sqlite3.connect(db_path)

    conn.execute("""
        CREATE TABLE customers (
            customer_id INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            email       TEXT NOT NULL,
            city        TEXT
        )
    """)
    customers = [
        (1, "Alice", "alice@example.com", "NYC"),
        (2, "Bob", "bob@example.com", "LA"),
        (3, "Charlie", "charlie@example.com", None),
        (4, "Diana", "diana@example.com", "NYC"),
        (5, "Eve", "eve@example.com", "SF"),
    ]
    conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?)", customers)

    conn.execute("""
        CREATE TABLE orders (
            order_id    INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL,
            amount      REAL NOT NULL,
            status      TEXT NOT NULL
        )
    """)
    orders = [
        (1, 1, 29.99, "shipped"),
        (2, 2, 49.50, "pending"),
        (3, 1, 12.00, "shipped"),
        (4, 3, 99.99, "delivered"),
        (5, 4, 5.00, "shipped"),
        (6, 2, 75.25, "cancelled"),
        (7, 5, 33.33, "shipped"),
        (8, 1, 18.00, "pending"),
    ]
    conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", orders)

    conn.commit()
    conn.close()

    return SQLiteConfig(db_path=db_path)


@pytest.fixture()
def json_db(tmp_path):
    """Create a SQLite DB with a JSON column."""
    db_path = str(tmp_path / "json_test.db")
    conn = sqlite3.connect(db_path)

    conn.execute("""
        CREATE TABLE events (
            id   INTEGER PRIMARY KEY,
            data TEXT NOT NULL
        )
    """)
    for i in range(20):
        payload = json.dumps(
            {
                "event_type": ["click", "view", "purchase"][i % 3],
                "amount": round(10.0 + i * 0.5, 2),
            }
        )
        conn.execute("INSERT INTO events VALUES (?, ?)", (i, payload))

    conn.commit()
    conn.close()
    return SQLiteConfig(db_path=db_path)


class TestSQLiteSampler:
    def test_sample_single_table(self, sample_db):
        sampler = SQLiteSampler(sample_db)
        sample = sampler.sample_table("main", "main", "customers")

        assert sample.table_name == "customers"
        assert sample.schema_name == "main"
        assert sample.database == "main"
        assert len(sample.data) == 5
        assert "customer_id" in sample.data.columns
        assert "name" in sample.data.columns

    def test_sample_respects_max_rows(self, sample_db):
        sampler = SQLiteSampler(sample_db)
        sample = sampler.sample_table("main", "main", "orders", max_rows=3)

        assert len(sample.data) == 3
        assert "order_id" in sample.data.columns

    def test_sample_all_rows_when_limit_exceeds_count(self, sample_db):
        sampler = SQLiteSampler(sample_db)
        sample = sampler.sample_table("main", "main", "customers", max_rows=10000)

        assert len(sample.data) == 5

    def test_sample_multiple_tables(self, sample_db):
        sampler = SQLiteSampler(sample_db)
        samples = sampler.sample_tables(
            "main",
            "main",
            ["customers", "orders"],
        )

        assert len(samples) == 2
        assert samples[0].table_name == "customers"
        assert samples[1].table_name == "orders"
        assert len(samples[0].data) == 5
        assert len(samples[1].data) == 8

    def test_sample_empty_table_raises(self, tmp_path):
        db_path = str(tmp_path / "empty.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE empty_table (id INTEGER, name TEXT)")
        conn.commit()
        conn.close()

        config = SQLiteConfig(db_path=db_path)
        sampler = SQLiteSampler(config)

        from app.connectors.base import ConnectorError

        with pytest.raises(ConnectorError, match="no rows"):
            sampler.sample_table("main", "main", "empty_table")

    def test_sample_preserves_column_types(self, sample_db):
        sampler = SQLiteSampler(sample_db)
        sample = sampler.sample_table("main", "main", "orders")

        assert sample.data["amount"].dtype.kind == "f"

    def test_json_few_shot_extraction(self, json_db):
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

        sampler = SQLiteSampler(json_db)
        sample = sampler.sample_table(
            "main",
            "main",
            "events",
            json_schemas={"data": schema},
        )

        assert "data" in sample.data.columns  # no flattening — column intact
        assert len(sample.data) == 20
        assert "data" in sample.json_schemas
        # raw dicts captured for LLM few-shot prompting
        assert sample.json_samples["data"]
        assert all(isinstance(s, dict) for s in sample.json_samples["data"])

    def test_nonexistent_db_raises(self, tmp_path):
        config = SQLiteConfig(db_path=str(tmp_path / "nonexistent.db"))
        sampler = SQLiteSampler(config)

        from app.connectors.base import ConnectorError

        with pytest.raises(ConnectorError):
            sampler.sample_table("main", "main", "orders")
