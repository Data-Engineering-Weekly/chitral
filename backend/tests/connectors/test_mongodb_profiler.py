"""Tests for MongoDBProfiler against a live MongoDB database."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

from app.connectors.mongodb.client import DEFAULT_SCHEMA, MongoDBConfig
from app.connectors.mongodb.profiler import MongoDBProfiler
from app.connectors.snowflake.profiler import PERCENTILE_GRID, derive_generation_hints


@pytest.fixture()
def mongodb_config() -> MongoDBConfig:
    url = os.environ.get("TEST_MONGODB_URL")
    if not url:
        pytest.skip("TEST_MONGODB_URL not set")
    return MongoDBConfig(uri=url)


@pytest.fixture()
def seeded_profiler_db(mongodb_config: MongoDBConfig):
    client = mongodb_config.connect()
    db = client["synthlayer_test"]
    try:
        db.drop_collection("users")
        db.drop_collection("orders")
        db["users"].insert_many(
            [
                {
                    "_id": 1,
                    "email": "a@x.com",
                    "country": "US",
                    "is_active": True,
                    "signup_date": datetime(2024, 1, 15, 10, 0, 0, tzinfo=UTC),
                },
                {
                    "_id": 2,
                    "email": "b@x.com",
                    "country": "DE",
                    "is_active": False,
                    "signup_date": datetime(2024, 2, 10, 11, 0, 0, tzinfo=UTC),
                },
                {
                    "_id": 3,
                    "email": "c@x.com",
                    "country": "US",
                    "is_active": True,
                    "signup_date": datetime(2024, 3, 1, 12, 0, 0, tzinfo=UTC),
                },
            ]
        )
        db["orders"].insert_many(
            [
                {"_id": 1, "user_id": 1, "amount": 10.0, "status": "open"},
                {"_id": 2, "user_id": 1, "amount": 20.0, "status": "shipped"},
                {"_id": 3, "user_id": 1, "amount": 30.0, "status": "shipped"},
                {"_id": 4, "user_id": 2, "amount": 5.0, "status": "open"},
            ]
        )
        yield mongodb_config
    finally:
        db.drop_collection("users")
        db.drop_collection("orders")
        client.close()


@pytest.mark.integration
class TestMongoDBProfilerIntegration:
    def test_profile_users_table(self, seeded_profiler_db: MongoDBConfig):
        profiler = MongoDBProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "users",
        )
        assert profile.total_rows == 3
        assert profile.schema_name == DEFAULT_SCHEMA
        email = profile.get_column("email")
        assert email is not None
        assert email.null_count == 0
        assert email.distinct_count == 3

    def test_profile_orders_numeric_and_categorical(
        self,
        seeded_profiler_db: MongoDBConfig,
    ):
        profiler = MongoDBProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "orders",
        )
        assert profile.total_rows == 4
        amount = profile.get_column("amount")
        assert amount is not None
        assert amount.min_value == pytest.approx(5.0)
        assert amount.max_value == pytest.approx(30.0)
        assert amount.mean_value == pytest.approx(16.25)
        assert amount.quantiles is not None
        assert len(amount.quantiles) == len(PERCENTILE_GRID)

        status = profile.get_column("status")
        assert status is not None
        assert status.top_categories
        assert "open" in status.top_categories

    def test_profile_missing_collection_raises(
        self,
        seeded_profiler_db: MongoDBConfig,
    ):
        profiler = MongoDBProfiler(seeded_profiler_db)
        with pytest.raises(Exception, match="not found"):
            profiler.profile_table(
                "synthlayer_test",
                DEFAULT_SCHEMA,
                "no_such_collection",
            )

    def test_boolean_true_rate(self, seeded_profiler_db: MongoDBConfig):
        profiler = MongoDBProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "users",
            column_types={"is_active": "BOOLEAN"},
        )
        active = profile.get_column("is_active")
        assert active is not None
        assert active.true_rate == pytest.approx(2 / 3, abs=0.01)

    def test_datetime_quantiles(self, seeded_profiler_db: MongoDBConfig):
        profiler = MongoDBProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "users",
            column_types={"signup_date": "TIMESTAMP"},
        )
        sd = profile.get_column("signup_date")
        assert sd is not None
        assert sd.min_datetime is not None
        assert sd.max_datetime is not None
        assert sd.quantiles is not None

    def test_generation_hints_derived(self, seeded_profiler_db: MongoDBConfig):
        profiler = MongoDBProfiler(seeded_profiler_db)
        profile = profiler.profile_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "users",
            column_types={"_id": "INTEGER"},
        )
        user_id = profile.get_column("_id")
        assert user_id is not None
        derive_generation_hints(user_id)
        assert user_id.uniqueness is not None

    def test_relationships_always_empty(self, seeded_profiler_db: MongoDBConfig):
        profiler = MongoDBProfiler(seeded_profiler_db)
        assert (
            profiler.profile_relationships(
                "synthlayer_test",
                DEFAULT_SCHEMA,
                [("users", "_id", "orders", "user_id")],
            )
            == []
        )
