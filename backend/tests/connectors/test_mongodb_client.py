"""Tests for MongoDBConfig and MongoDBConnector."""

from __future__ import annotations

import os
from collections import OrderedDict, UserDict
from datetime import datetime

import pytest

from app.connectors.base import ConnectorError
from app.connectors.mongodb.client import (
    DEFAULT_SCHEMA,
    MongoDBConfig,
    MongoDBConnector,
    map_bson_type,
    resolve_mongodb_schema,
)


class TestMapBsonType:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (True, "BOOLEAN"),
            (False, "BOOLEAN"),
            (42, "INTEGER"),
            (3.14, "FLOAT"),
            ("hello", "VARCHAR"),
            (datetime(2024, 1, 1), "TIMESTAMP"),
            ({"a": 1}, "JSON"),
            ([1, 2], "JSON"),
            (None, "VARCHAR"),
            (b"raw", "BINARY"),
            (OrderedDict([("a", 1)]), "JSON"),
            (UserDict({"a": 1}), "JSON"),
            ((1, 2), "JSON"),  # Sequence, not str/bytes
        ],
    )
    def test_maps_canonical_types(self, value, expected):
        assert map_bson_type(value) == expected

    def test_nested_location_shaped_object_is_json(self):
        location = {
            "address": {"city": "Bloomington", "state": "MN"},
            "geo": {"type": "Point", "coordinates": [-93.24565, 44.85466]},
        }
        assert map_bson_type(location) == "JSON"

    def test_resolve_schema_defaults(self):
        assert resolve_mongodb_schema(None) == DEFAULT_SCHEMA
        assert resolve_mongodb_schema("") == DEFAULT_SCHEMA
        assert resolve_mongodb_schema() == DEFAULT_SCHEMA
        assert resolve_mongodb_schema("default") == DEFAULT_SCHEMA


class TestMongoDBConfig:
    def test_connect_rejects_bad_uri(self):
        config = MongoDBConfig(uri="mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=500")
        with pytest.raises(ConnectorError, match="Could not connect to MongoDB"):
            config.connect(server_selection_timeout_ms=500)


@pytest.fixture()
def mongodb_url() -> str | None:
    return os.environ.get("TEST_MONGODB_URL")


@pytest.fixture()
def mongodb_config(mongodb_url: str | None) -> MongoDBConfig:
    if not mongodb_url:
        pytest.skip("TEST_MONGODB_URL not set")
    return MongoDBConfig(uri=mongodb_url)


@pytest.fixture()
def seeded_mongodb(mongodb_config: MongoDBConfig):
    """Seed users + orders collections; drop on teardown."""
    client = mongodb_config.connect()
    db = client["synthlayer_test"]
    try:
        db.drop_collection("users")
        db.drop_collection("orders")
        db["users"].insert_many(
            [
                {"_id": 1, "email": "a@x.com", "country": "US", "is_active": True},
                {"_id": 2, "email": "b@x.com", "country": "DE", "is_active": False},
                {"_id": 3, "email": "c@x.com", "country": "US", "is_active": True},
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
class TestMongoDBConnectorIntegration:
    def test_connection(self, mongodb_config: MongoDBConfig):
        connector = MongoDBConnector(mongodb_config)
        assert connector.test_connection() is True

    def test_list_databases(self, seeded_mongodb: MongoDBConfig):
        connector = MongoDBConnector(seeded_mongodb)
        dbs = connector.list_databases()
        assert "synthlayer_test" in dbs

    def test_list_schemas(self, mongodb_config: MongoDBConfig):
        connector = MongoDBConnector(mongodb_config)
        assert connector.list_schemas("synthlayer_test") == [DEFAULT_SCHEMA]

    def test_list_tables(self, seeded_mongodb: MongoDBConfig):
        connector = MongoDBConnector(seeded_mongodb)
        tables = connector.list_tables("synthlayer_test", DEFAULT_SCHEMA)
        names = {t.name for t in tables}
        assert names >= {"users", "orders"}
        assert all(t.schema == DEFAULT_SCHEMA for t in tables)

    def test_describe_table(self, seeded_mongodb: MongoDBConfig):
        connector = MongoDBConnector(seeded_mongodb)
        fields = connector.describe_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "users",
        )
        by_name = {f.name: f for f in fields}
        assert by_name["_id"].is_primary_key is True
        assert by_name["_id"].is_unique is True
        assert by_name["email"].data_type == "VARCHAR"
        assert by_name["is_active"].data_type == "BOOLEAN"
        assert by_name["country"].data_type == "VARCHAR"

    def test_describe_table_missing_raises(self, seeded_mongodb: MongoDBConfig):
        connector = MongoDBConnector(seeded_mongodb)
        with pytest.raises(ConnectorError, match="not found"):
            connector.describe_table(
                "synthlayer_test",
                DEFAULT_SCHEMA,
                "no_such_collection",
            )

    def test_describe_orders_amount(self, seeded_mongodb: MongoDBConfig):
        connector = MongoDBConnector(seeded_mongodb)
        fields = connector.describe_table(
            "synthlayer_test",
            DEFAULT_SCHEMA,
            "orders",
        )
        amount = next(f for f in fields if f.name == "amount")
        assert amount.data_type == "FLOAT"
