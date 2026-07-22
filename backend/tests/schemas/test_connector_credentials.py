"""Credential schema validation for Postgres, MySQL, and MongoDB."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.connector import (
    MongoDBCredentials,
    MongoDBImportRequest,
    MySQLCredentials,
    MySQLImportRequest,
    PostgresCredentials,
    PostgresImportRequest,
)
from app.schemas.datasource import DataSourceCreate
from app.schemas.synthetic import SynthesisRequest, TableSynthesisConfig


class TestPostgresCredentials:

    def test_valid_defaults(self):
        creds = PostgresCredentials(
            host="localhost",
            user="app",
            password="secret",
            database="analytics",
        )
        assert creds.connector_type == "postgres"
        assert creds.port == 5432
        assert creds.sslmode == "prefer"

    def test_rejects_invalid_port(self):
        with pytest.raises(ValidationError):
            PostgresCredentials(
                host="localhost",
                port=0,
                user="app",
                password="secret",
                database="analytics",
            )


class TestMySQLCredentials:

    def test_valid_defaults(self):
        creds = MySQLCredentials(
            host="localhost",
            user="app",
            password="secret",
            database="analytics",
        )
        assert creds.connector_type == "mysql"
        assert creds.port == 3306
        assert creds.ssl is False


class TestMongoDBCredentials:

    def test_valid_uri(self):
        creds = MongoDBCredentials(
            uri="mongodb+srv://user:pass@cluster.mongodb.net/",
        )
        assert creds.connector_type == "mongodb"
        assert "cluster.mongodb.net" in creds.uri

    def test_requires_uri(self):
        with pytest.raises(ValidationError):
            MongoDBCredentials()


class TestDataSourceCreate:

    def test_postgres_config_validated_at_save(self):
        body = DataSourceCreate(
            name="pg-local",
            connector_type="postgres",
            config={
                "host": "localhost",
                "user": "app",
                "password": "secret",
                "database": "analytics",
            },
            database="analytics",
            schema_name="public",
        )
        assert body.config["connector_type"] == "postgres"
        assert body.config["port"] == 5432

    def test_mysql_config_validated_at_save(self):
        body = DataSourceCreate(
            name="mysql-local",
            connector_type="mysql",
            config={
                "host": "localhost",
                "user": "app",
                "password": "secret",
                "database": "analytics",
            },
            database="analytics",
            schema_name="analytics",
        )
        assert body.config["connector_type"] == "mysql"

    def test_mongodb_config_validated_at_save(self):
        body = DataSourceCreate(
            name="mongo-local",
            connector_type="mongodb",
            config={"uri": "mongodb://localhost:27017"},
            database="synthlayer_test",
            schema_name="default",
        )
        assert body.config["connector_type"] == "mongodb"
        assert body.config["uri"] == "mongodb://localhost:27017"


class TestSynthesisRequestDiscriminator:

    def test_postgres_inline_credentials(self):
        req = SynthesisRequest(
            credentials=PostgresCredentials(
                host="localhost",
                user="app",
                password="secret",
                database="analytics",
            ),
            database="analytics",
            schema_name="public",
            tables=[TableSynthesisConfig(dataset_id="ds-1", table_name="users")],
        )
        assert req.credentials.connector_type == "postgres"

    def test_mysql_inline_credentials(self):
        req = SynthesisRequest(
            credentials=MySQLCredentials(
                host="localhost",
                user="app",
                password="secret",
                database="analytics",
            ),
            database="analytics",
            schema_name="analytics",
            tables=[TableSynthesisConfig(dataset_id="ds-1", table_name="users")],
        )
        assert req.credentials.connector_type == "mysql"

    def test_mongodb_inline_credentials(self):
        req = SynthesisRequest(
            credentials=MongoDBCredentials(
                uri="mongodb://localhost:27017",
            ),
            database="synthlayer_test",
            schema_name="default",
            tables=[TableSynthesisConfig(dataset_id="ds-1", table_name="users")],
        )
        assert req.credentials.connector_type == "mongodb"


class TestImportRequests:

    def test_postgres_import_request(self):
        req = PostgresImportRequest(
            credentials=PostgresCredentials(
                host="localhost",
                user="app",
                password="secret",
                database="analytics",
            ),
            database="analytics",
            tables=["users", "orders"],
        )
        assert req.infer_relationships is True
        assert req.schema_name == "public"

    def test_mysql_import_request(self):
        req = MySQLImportRequest(
            credentials=MySQLCredentials(
                host="localhost",
                user="app",
                password="secret",
                database="analytics",
            ),
            database="analytics",
            tables=["users"],
        )
        assert req.infer_relationships is True

    def test_mongodb_import_request(self):
        req = MongoDBImportRequest(
            credentials=MongoDBCredentials(uri="mongodb://localhost:27017"),
            database="synthlayer_test",
            tables=["users", "orders"],
        )
        assert req.schema_name == "default"
        assert req.infer_relationships is True
