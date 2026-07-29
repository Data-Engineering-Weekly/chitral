"""Tests for PostgresConfig and PostgresConnector."""

from __future__ import annotations

import os

import pytest

from app.connectors.base import ConnectorError
from app.connectors.postgres.client import (
    PostgresConfig,
    PostgresConnector,
    map_postgres_type,
)


class TestMapPostgresType:
    @pytest.mark.parametrize(
        ("data_type", "udt_name", "expected"),
        [
            ("integer", None, "INTEGER"),
            ("bigint", None, "INTEGER"),
            ("numeric", None, "DECIMAL"),
            ("double precision", None, "FLOAT"),
            ("boolean", None, "BOOLEAN"),
            ("timestamp without time zone", None, "TIMESTAMP"),
            ("jsonb", None, "JSON"),
            ("character varying", None, "VARCHAR"),
            ("USER-DEFINED", "uuid", "VARCHAR"),
            ("ARRAY", None, "JSON"),
        ],
    )
    def test_maps_canonical_types(self, data_type, udt_name, expected):
        assert map_postgres_type(data_type, udt_name) == expected


class TestPostgresConfig:
    def test_connect_rejects_bad_host(self):
        config = PostgresConfig(
            host="127.0.0.1",
            port=1,
            user="nobody",
            password="secret",
            database="postgres",
            sslmode="disable",
        )
        with pytest.raises(ConnectorError, match="Could not connect to PostgreSQL"):
            config.connect(connect_timeout=1)


@pytest.fixture()
def postgres_url() -> str | None:
    return os.environ.get("TEST_POSTGRES_URL")


@pytest.fixture()
def postgres_config(postgres_url: str | None) -> PostgresConfig:
    if not postgres_url:
        pytest.skip("TEST_POSTGRES_URL not set")
    # postgresql://user:pass@host:port/dbname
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
def seeded_postgres(postgres_config: PostgresConfig):
    """Create users + orders tables with FK; drop on teardown."""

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
                    country TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    amount NUMERIC(10, 2) NOT NULL
                )
            """)
            cur.executemany(
                "INSERT INTO users (email, country) VALUES (%s, %s)",
                [("a@x.com", "US"), ("b@x.com", "DE")],
            )
            cur.executemany(
                "INSERT INTO orders (user_id, amount) VALUES (%s, %s)",
                [(1, 10.0), (1, 20.0), (2, 5.0)],
            )
        yield postgres_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS users")
        conn.close()


@pytest.mark.integration
class TestPostgresConnectorIntegration:
    def test_connection(self, postgres_config: PostgresConfig):
        connector = PostgresConnector(postgres_config)
        assert connector.test_connection() is True

    def test_list_databases(self, postgres_config: PostgresConfig):
        connector = PostgresConnector(postgres_config)
        dbs = connector.list_databases()
        assert postgres_config.database in dbs

    def test_list_schemas(self, postgres_config: PostgresConfig):
        connector = PostgresConnector(postgres_config)
        schemas = connector.list_schemas(postgres_config.database)
        assert "public" in schemas

    def test_list_tables(self, seeded_postgres: PostgresConfig):
        connector = PostgresConnector(seeded_postgres)
        tables = connector.list_tables(seeded_postgres.database, "public")
        names = {t.name for t in tables}
        assert names == {"orders", "users"}
        users = next(t for t in tables if t.name == "users")
        assert users.row_count is not None

    def test_describe_table(self, seeded_postgres: PostgresConfig):
        connector = PostgresConnector(seeded_postgres)
        fields = connector.describe_table(
            seeded_postgres.database,
            "public",
            "users",
        )
        by_name = {f.name: f for f in fields}
        assert by_name["user_id"].is_primary_key is True
        assert by_name["user_id"].data_type == "INTEGER"
        assert by_name["email"].is_unique is True
        assert by_name["email"].is_nullable is False
        assert by_name["country"].data_type == "VARCHAR"

    def test_describe_table_missing_raises(self, seeded_postgres: PostgresConfig):
        connector = PostgresConnector(seeded_postgres)
        with pytest.raises(ConnectorError, match="not found"):
            connector.describe_table(
                seeded_postgres.database,
                "public",
                "no_such_table",
            )

    def test_orders_fk_column(self, seeded_postgres: PostgresConfig):
        connector = PostgresConnector(seeded_postgres)
        fields = connector.describe_table(
            seeded_postgres.database,
            "public",
            "orders",
        )
        user_id = next(f for f in fields if f.name == "user_id")
        assert user_id.data_type == "INTEGER"
        assert user_id.is_nullable is False
