"""Tests for PostgresProfiler against a live PostgreSQL database."""

from __future__ import annotations

import os

import pytest

from app.connectors.postgres.client import PostgresConfig
from app.connectors.postgres.profiler import PostgresProfiler
from app.connectors.snowflake.profiler import PERCENTILE_GRID, derive_generation_hints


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
def seeded_profiler_db(postgres_config: PostgresConfig):
    conn = postgres_config.connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("""
                CREATE TABLE users (
                    user_id SERIAL PRIMARY KEY,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    country TEXT,
                    is_active BOOLEAN DEFAULT true,
                    signup_date TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    amount NUMERIC(10, 2) NOT NULL,
                    status TEXT NOT NULL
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
            # Skewed fan-out: user 1 gets 3 orders, user 2 gets 1, user 3 gets 0
            cur.executemany(
                "INSERT INTO orders (user_id, amount, status) VALUES (%s, %s, %s)",
                [
                    (1, 10.00, "open"),
                    (1, 20.00, "shipped"),
                    (1, 30.00, "shipped"),
                    (2, 5.00, "open"),
                ],
            )
        yield postgres_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
        conn.close()


@pytest.mark.integration
class TestPostgresProfilerIntegration:
    def test_profile_users_table(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            "public",
            "users",
        )
        assert profile.total_rows == 3
        email = profile.get_column("email")
        assert email is not None
        assert email.null_count == 0
        assert email.distinct_count == 3
        assert email.uniqueness in ("declared", "statistical")
        user_id = profile.get_column("user_id")
        assert user_id.pk_strategy == "sequential"

    def test_profile_orders_numeric_and_categorical(
        self,
        seeded_profiler_db: PostgresConfig,
    ):
        profiler = PostgresProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            "public",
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
        assert sum(status.top_category_freqs) == pytest.approx(1.0, abs=0.01)

    def test_profile_missing_table_raises(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        with pytest.raises(Exception, match="not found"):
            profiler.profile_table(
                seeded_profiler_db.database,
                "public",
                "no_such_table",
            )

    def test_boolean_true_rate(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            "public",
            "users",
            column_types={"is_active": "BOOLEAN"},
        )
        active = profile.get_column("is_active")
        assert active.true_rate == pytest.approx(2 / 3, abs=0.01)

    def test_datetime_quantiles(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            "public",
            "users",
            column_types={"signup_date": "TIMESTAMP"},
        )
        sd = profile.get_column("signup_date")
        assert sd.min_datetime is not None
        assert sd.max_datetime is not None
        assert sd.quantiles is not None

    def test_generation_hints_derived(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            seeded_profiler_db.database,
            "public",
            "users",
        )
        user_id = profile.get_column("user_id")
        assert user_id.pk_strategy is not None
        derive_generation_hints(user_id)
        assert user_id.pk_strategy == "sequential"


@pytest.mark.integration
class TestPostgresRelationshipProfiling:
    def test_fanout_distribution(self, seeded_profiler_db: PostgresConfig):
        profiler = PostgresProfiler(seeded_profiler_db)
        rels = profiler.profile_relationships(
            seeded_profiler_db.database,
            "public",
            [("users", "user_id", "orders", "user_id")],
        )
        assert len(rels) == 1
        rp = rels[0]
        assert rp.fanout_max == pytest.approx(3.0)
        assert rp.fanout_min >= 1.0
        assert len(rp.fanout_quantiles) == len(PERCENTILE_GRID)
        assert len(rp.fanout_counts) == 2  # users 1 and 2 referenced
        assert rp.fanout_counts[-1] == pytest.approx(3.0)
        assert rp.parents_with_children_ratio == pytest.approx(2 / 3)
        assert rp.child_total_rows == 4
        assert rp.child_null_fk_rate == 0.0
