"""Tests for MySQLProfiler against a live MySQL database."""

from __future__ import annotations

import os

import pytest

from app.connectors.mysql.client import MySQLConfig
from app.connectors.mysql.profiler import MySQLProfiler
from app.connectors.snowflake.profiler import PERCENTILE_GRID, derive_generation_hints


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
def seeded_profiler_db(mysql_config: MySQLConfig):
    conn = mysql_config.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            cur.execute("""
                CREATE TABLE users (
                    user_id INT AUTO_INCREMENT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    country VARCHAR(50),
                    is_active BOOLEAN DEFAULT TRUE,
                    signup_date DATETIME
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id INT AUTO_INCREMENT PRIMARY KEY,
                    user_id INT NOT NULL,
                    amount DECIMAL(10, 2) NOT NULL,
                    status VARCHAR(50) NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)
            cur.executemany(
                "INSERT INTO users (email, country, is_active, signup_date) "
                "VALUES (%s, %s, %s, %s)",
                [
                    ("a@x.com", "US", True, "2024-01-15 10:00:00"),
                    ("b@x.com", "DE", False, "2024-02-10 11:00:00"),
                    ("c@x.com", "US", True, "2024-03-01 12:00:00"),
                ],
            )
            cur.executemany(
                "INSERT INTO orders (user_id, amount, status) VALUES (%s, %s, %s)",
                [
                    (1, 10.00, "open"),
                    (1, 20.00, "shipped"),
                    (1, 30.00, "shipped"),
                    (2, 5.00, "open"),
                ],
            )
        conn.commit()
        yield mysql_config
    finally:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
        conn.close()


@pytest.mark.integration
class TestMySQLProfilerIntegration:
    def test_profile_users_table(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            schema,
            "users",
        )
        assert profile.total_rows == 3
        email = profile.get_column("email")
        assert email is not None
        assert email.null_count == 0
        assert email.distinct_count == 3
        user_id = profile.get_column("user_id")
        assert user_id.pk_strategy == "sequential"

    def test_profile_orders_numeric_and_categorical(
        self,
        seeded_profiler_db: MySQLConfig,
    ):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            schema,
            "orders",
        )
        assert profile.total_rows == 4
        amount = profile.get_column("amount")
        assert amount.min_value == pytest.approx(5.0)
        assert amount.max_value == pytest.approx(30.0)
        assert amount.mean_value == pytest.approx(16.25)
        assert amount.quantiles is not None
        assert len(amount.quantiles) == len(PERCENTILE_GRID)

        status = profile.get_column("status")
        assert status.top_categories
        assert "open" in status.top_categories

    def test_profile_missing_table_raises(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        with pytest.raises(Exception, match="not found"):
            profiler.profile_table(
                seeded_profiler_db.database,
                schema,
                "no_such_table",
            )

    def test_boolean_true_rate(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            schema,
            "users",
            column_types={"is_active": "BOOLEAN"},
        )
        active = profile.get_column("is_active")
        assert active.true_rate == pytest.approx(2 / 3, abs=0.01)

    def test_datetime_quantiles(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            schema,
            "users",
            column_types={"signup_date": "TIMESTAMP"},
        )
        sd = profile.get_column("signup_date")
        assert sd.min_datetime is not None
        assert sd.max_datetime is not None
        assert sd.quantiles is not None

    def test_generation_hints_derived(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            schema,
            "users",
        )
        user_id = profile.get_column("user_id")
        derive_generation_hints(user_id)
        assert user_id.pk_strategy == "sequential"


@pytest.mark.integration
class TestMySQLRelationshipProfiling:
    def test_fanout_distribution(self, seeded_profiler_db: MySQLConfig):
        profiler = MySQLProfiler(seeded_profiler_db)
        schema = seeded_profiler_db.database
        rels = profiler.profile_relationships(
            seeded_profiler_db.database,
            schema,
            [("users", "user_id", "orders", "user_id")],
        )
        assert len(rels) == 1
        rp = rels[0]
        assert rp.fanout_max == pytest.approx(3.0)
        assert rp.fanout_min >= 1.0
        assert len(rp.fanout_quantiles) == len(PERCENTILE_GRID)
        assert len(rp.fanout_counts) == 2
        assert rp.fanout_counts[-1] == pytest.approx(3.0)
        assert rp.parents_with_children_ratio == pytest.approx(2 / 3)
        assert rp.child_total_rows == 4
        assert rp.child_null_fk_rate == 0.0
