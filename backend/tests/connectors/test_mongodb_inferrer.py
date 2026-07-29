"""Tests for MongoDBRelationshipInferrer (always empty — no FKs)."""

from __future__ import annotations

import os

import pytest

from app.connectors.mongodb.client import DEFAULT_SCHEMA, MongoDBConfig
from app.connectors.mongodb.inferrer import MongoDBRelationshipInferrer


class TestMongoDBInferrerUnit:
    def test_fetch_query_logs_returns_empty(self):
        inferrer = MongoDBRelationshipInferrer(
            MongoDBConfig(uri="mongodb://localhost"),
        )
        assert inferrer.fetch_query_logs("db", DEFAULT_SCHEMA) == []

    def test_infer_always_empty(self):
        inferrer = MongoDBRelationshipInferrer(
            MongoDBConfig(uri="mongodb://localhost"),
        )
        assert (
            inferrer.infer_relationships(
                "db",
                DEFAULT_SCHEMA,
                ["users", "orders"],
            )
            == []
        )

    def test_infer_empty_table_list(self):
        inferrer = MongoDBRelationshipInferrer(
            MongoDBConfig(uri="mongodb://localhost"),
        )
        assert inferrer.infer_relationships("db", DEFAULT_SCHEMA, []) == []


@pytest.fixture()
def mongodb_config() -> MongoDBConfig:
    url = os.environ.get("TEST_MONGODB_URL")
    if not url:
        pytest.skip("TEST_MONGODB_URL not set")
    return MongoDBConfig(uri=url)


@pytest.mark.integration
class TestMongoDBInferrerIntegration:
    def test_live_infer_still_empty(self, mongodb_config: MongoDBConfig):
        client = mongodb_config.connect()
        try:
            db = client["synthlayer_test"]
            db.drop_collection("users")
            db.drop_collection("orders")
            db["users"].insert_one({"_id": 1, "email": "a@x.com"})
            db["orders"].insert_one({"_id": 1, "user_id": 1})
        finally:
            client.close()

        inferrer = MongoDBRelationshipInferrer(mongodb_config)
        rels = inferrer.infer_relationships(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            ["users", "orders"],
        )
        assert rels == []

        client = mongodb_config.connect()
        try:
            client["synthlayer_test"].drop_collection("users")
            client["synthlayer_test"].drop_collection("orders")
        finally:
            client.close()
