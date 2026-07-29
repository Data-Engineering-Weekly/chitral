"""Integration tests for MongoDBSampler against a live MongoDB database."""

from __future__ import annotations

import os

import pytest

from app.connectors.base import ConnectorError
from app.connectors.mongodb.client import DEFAULT_SCHEMA, MongoDBConfig
from app.connectors.mongodb.sampler import MongoDBSampler


@pytest.fixture()
def mongodb_config() -> MongoDBConfig:
    url = os.environ.get("TEST_MONGODB_URL")
    if not url:
        pytest.skip("TEST_MONGODB_URL not set")
    return MongoDBConfig(uri=url)


@pytest.fixture()
def seeded_sample_db(mongodb_config: MongoDBConfig):
    client = mongodb_config.connect()
    db = client["synthlayer_test"]
    try:
        db.drop_collection("customers")
        db.drop_collection("orders")
        db["customers"].insert_many(
            [
                {"_id": 1, "name": "Alice", "email": "alice@example.com", "city": "NYC"},
                {"_id": 2, "name": "Bob", "email": "bob@example.com", "city": "LA"},
                {"_id": 3, "name": "Charlie", "email": "charlie@example.com", "city": None},
                {"_id": 4, "name": "Diana", "email": "diana@example.com", "city": "NYC"},
                {"_id": 5, "name": "Eve", "email": "eve@example.com", "city": "SF"},
            ]
        )
        db["orders"].insert_many(
            [
                {"_id": 1, "customer_id": 1, "amount": 29.99, "status": "shipped"},
                {"_id": 2, "customer_id": 2, "amount": 49.50, "status": "pending"},
                {"_id": 3, "customer_id": 3, "amount": 12.00, "status": "shipped"},
                {"_id": 4, "customer_id": 4, "amount": 99.99, "status": "delivered"},
                {"_id": 5, "customer_id": 5, "amount": 5.00, "status": "shipped"},
            ]
        )
        yield mongodb_config
    finally:
        db.drop_collection("customers")
        db.drop_collection("orders")
        client.close()


@pytest.mark.integration
class TestMongoDBSamplerIntegration:
    def test_sample_single_collection(self, seeded_sample_db: MongoDBConfig):
        sampler = MongoDBSampler(seeded_sample_db)
        sample = sampler.sample_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "customers",
        )
        assert sample.table_name == "customers"
        assert sample.schema_name == DEFAULT_SCHEMA
        assert len(sample.data) == 5
        assert "_id" in sample.data.columns
        assert "email" in sample.data.columns

    def test_sample_respects_max_rows(self, seeded_sample_db: MongoDBConfig):
        sampler = MongoDBSampler(seeded_sample_db)
        sample = sampler.sample_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "orders",
            max_rows=3,
        )
        assert len(sample.data) == 3

    def test_sample_multiple_collections(self, seeded_sample_db: MongoDBConfig):
        sampler = MongoDBSampler(seeded_sample_db)
        samples = sampler.sample_tables(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            ["customers", "orders"],
        )
        assert len(samples) == 2
        assert samples[0].table_name == "customers"
        assert samples[1].table_name == "orders"
        assert len(samples[0].data) == 5
        assert len(samples[1].data) == 5

    def test_sample_empty_collection_raises(self, mongodb_config: MongoDBConfig):
        client = mongodb_config.connect()
        try:
            db = client["synthlayer_test"]
            db.drop_collection("empty_coll")
            db.create_collection("empty_coll")
        finally:
            client.close()

        sampler = MongoDBSampler(mongodb_config)
        try:
            with pytest.raises(ConnectorError, match="no documents"):
                sampler.sample_table(
                    "synthlayer_test",
                    DEFAULT_SCHEMA,
                    "empty_coll",
                )
        finally:
            client = mongodb_config.connect()
            client["synthlayer_test"].drop_collection("empty_coll")
            client.close()
