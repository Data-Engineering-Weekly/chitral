"""
Tests for SQLiteProfiler — verifies aggregate profiling against an in-memory
SQLite database produces correct ColumnProfile / TableProfile objects.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.connectors.sqlite.client import SQLiteConfig
from app.connectors.sqlite.profiler import SQLiteProfiler


@pytest.fixture()
def sample_db(tmp_path):
    """Create a SQLite DB with a test table and return its config."""
    db_path = str(tmp_path / "test.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE orders (
            order_id    INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL,
            amount      REAL NOT NULL,
            status      TEXT NOT NULL,
            order_date  TEXT NOT NULL,
            notes       TEXT
        )
    """)
    rows = [
        (1, 100, 29.99, "shipped", "2024-01-15", "rush order"),
        (2, 101, 49.50, "pending", "2024-02-10", None),
        (3, 100, 12.00, "shipped", "2024-03-01", None),
        (4, 102, 99.99, "delivered", "2024-03-15", "fragile"),
        (5, 103, 5.00, "shipped", "2024-04-01", None),
        (6, 101, 75.25, "cancelled", "2024-04-20", None),
        (7, 104, 33.33, "shipped", "2024-05-05", "gift wrap"),
        (8, 100, 18.00, "pending", "2024-06-01", None),
        (9, 105, 200.00, "delivered", "2024-07-10", None),
        (10, 106, 44.44, "shipped", "2024-08-15", "expedited"),
    ]
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()

    return SQLiteConfig(db_path=db_path)


@pytest.fixture()
def sample_db_with_meta(tmp_path):
    """Create a SQLite DB with metadata table for Snowflake type mapping."""
    db_path = str(tmp_path / "meta_test.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE orders (
            order_id    INTEGER PRIMARY KEY,
            amount      REAL NOT NULL,
            order_date  TEXT NOT NULL
        )
    """)
    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?)",
        [(1, 29.99, "2024-01-15"), (2, 49.50, "2024-02-10")],
    )
    conn.execute("""
        CREATE TABLE _synthlayer_column_types (
            table_name  TEXT NOT NULL,
            column_name TEXT NOT NULL,
            data_type   TEXT NOT NULL,
            is_nullable TEXT,
            is_primary_key TEXT,
            ordinal_position INTEGER,
            PRIMARY KEY (table_name, column_name)
        )
    """)
    conn.executemany(
        "INSERT INTO _synthlayer_column_types VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("orders", "order_id", "INTEGER", "NO", "TRUE", 1),
            ("orders", "amount", "DECIMAL(10,2)", "NO", "FALSE", 2),
            ("orders", "order_date", "DATE", "NO", "FALSE", 3),
        ],
    )
    conn.commit()
    conn.close()
    return SQLiteConfig(db_path=db_path)


@pytest.fixture()
def json_db(tmp_path):
    """Create a SQLite DB with a JSON column for schema discovery testing."""
    db_path = str(tmp_path / "json_test.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE events (
            id   INTEGER PRIMARY KEY,
            data TEXT NOT NULL
        )
    """)
    for i in range(100):
        payload = json.dumps(
            {
                "event_type": ["click", "view", "purchase"][i % 3],
                "amount": round(10.0 + i * 0.5, 2),
                "metadata": {"source": ["web", "mobile", "api"][i % 3]},
            }
        )
        conn.execute("INSERT INTO events VALUES (?, ?)", (i, payload))

    conn.execute("""
        CREATE TABLE _synthlayer_column_types (
            table_name TEXT NOT NULL,
            column_name TEXT NOT NULL,
            data_type TEXT NOT NULL,
            is_nullable TEXT,
            is_primary_key TEXT,
            ordinal_position INTEGER,
            PRIMARY KEY (table_name, column_name)
        )
    """)
    conn.executemany(
        "INSERT INTO _synthlayer_column_types VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("events", "id", "INTEGER", "NO", "TRUE", 1),
            ("events", "data", "VARIANT", "NO", "FALSE", 2),
        ],
    )
    conn.commit()
    conn.close()
    return SQLiteConfig(db_path=db_path)


class TestSQLiteProfiler:
    def test_profile_basic_table(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table("main", "main", "orders")

        assert profile.table_name == "orders"
        assert profile.total_rows == 10

        col_names = [c.column_name for c in profile.columns]
        assert "order_id" in col_names
        assert "amount" in col_names
        assert "status" in col_names

    def test_row_count(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table("main", "main", "orders")
        assert profile.total_rows == 10

    def test_null_counts(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table("main", "main", "orders")

        notes_col = profile.get_column("notes")
        assert notes_col is not None
        assert notes_col.null_count == 6
        assert notes_col.null_rate == pytest.approx(0.6)

        amount_col = profile.get_column("amount")
        assert amount_col is not None
        assert amount_col.null_count == 0

    def test_distinct_counts(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table("main", "main", "orders")

        status_col = profile.get_column("status")
        assert status_col is not None
        assert status_col.distinct_count == 4

        order_id_col = profile.get_column("order_id")
        assert order_id_col is not None
        assert order_id_col.distinct_count == 10

    def test_numerical_stats(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table(
            "main",
            "main",
            "orders",
            column_types={"amount": "FLOAT"},
        )

        amount_col = profile.get_column("amount")
        assert amount_col is not None
        assert amount_col.min_value == pytest.approx(5.0)
        assert amount_col.max_value == pytest.approx(200.0)
        assert amount_col.mean_value is not None
        assert amount_col.stddev_value is not None
        assert amount_col.stddev_value >= 0

    def test_categorical_top_categories(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profile = profiler.profile_table("main", "main", "orders")

        status_col = profile.get_column("status")
        assert status_col is not None
        assert len(status_col.top_categories) > 0
        assert status_col.top_categories[0] == "shipped"
        assert len(status_col.top_category_freqs) == len(status_col.top_categories)
        assert sum(status_col.top_category_freqs) == pytest.approx(1.0)

    def test_meta_table_types(self, sample_db_with_meta):
        profiler = SQLiteProfiler(sample_db_with_meta)
        profile = profiler.profile_table("main", "main", "orders")

        amount_col = profile.get_column("amount")
        assert amount_col is not None
        assert amount_col.data_type == "DECIMAL(10,2)"

        date_col = profile.get_column("order_date")
        assert date_col is not None
        assert date_col.data_type == "DATE"
        assert date_col.min_datetime is not None

    def test_profile_tables(self, sample_db):
        profiler = SQLiteProfiler(sample_db)
        profiles = profiler.profile_tables("main", "main", ["orders"])
        assert len(profiles) == 1
        assert profiles[0].table_name == "orders"

    def test_json_schema_discovery(self, json_db):
        profiler = SQLiteProfiler(json_db)
        profile = profiler.profile_table("main", "main", "events")

        assert "data" in profile.json_schemas
        js = profile.json_schemas["data"]
        assert len(js.fields) > 0

        field_paths = [f.key_path for f in js.fields]
        assert any("event_type" in p for p in field_paths)

    def test_non_numeric_float_column_falls_back_to_varchar(self, tmp_path):
        """REAL/FLOAT columns containing strings should be reclassified as VARCHAR."""
        db_path = str(tmp_path / "mistyped.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE users (email REAL, score REAL)")
        conn.executemany(
            "INSERT INTO users VALUES (?, ?)",
            [
                ("alice@example.com", 95.5),
                ("bob@example.com", 87.3),
                ("carol@example.com", 72.0),
            ],
        )
        conn.commit()
        conn.close()

        config = SQLiteConfig(db_path=db_path)
        profiler = SQLiteProfiler(config)
        profile = profiler.profile_table("main", "main", "users")

        email_col = profile.get_column("email")
        assert email_col is not None
        assert email_col.data_type == "VARCHAR"
        assert email_col.min_value is None
        assert email_col.max_value is None

        score_col = profile.get_column("score")
        assert score_col is not None
        assert score_col.data_type == "FLOAT"
        assert score_col.min_value == pytest.approx(72.0)
        assert score_col.max_value == pytest.approx(95.5)

    def test_non_numeric_fallback_gets_categorical_profiling(self, tmp_path):
        """After reclassification, the column should get categorical top_categories."""
        db_path = str(tmp_path / "fallback_cat.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE items (status REAL)")
        conn.executemany(
            "INSERT INTO items VALUES (?)",
            [("active",), ("active",), ("inactive",), ("pending",)],
        )
        conn.commit()
        conn.close()

        config = SQLiteConfig(db_path=db_path)
        profiler = SQLiteProfiler(config)
        profile = profiler.profile_table("main", "main", "items")

        status_col = profile.get_column("status")
        assert status_col is not None
        assert status_col.data_type == "VARCHAR"
        assert len(status_col.top_categories) > 0
        assert status_col.top_categories[0] == "active"

    def test_empty_table(self, tmp_path):
        db_path = str(tmp_path / "empty.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE empty_table (id INTEGER, name TEXT)")
        conn.commit()
        conn.close()

        config = SQLiteConfig(db_path=db_path)
        profiler = SQLiteProfiler(config)
        profile = profiler.profile_table("main", "main", "empty_table")

        assert profile.total_rows == 0
        assert len(profile.columns) == 2
        for col in profile.columns:
            assert col.null_count == 0
            assert col.distinct_count == 0
