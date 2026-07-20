"""Step 1: credential schema validation for Postgres and MySQL."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.connector import (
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
