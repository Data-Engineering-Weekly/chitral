"""Tests for MySQLConfig and MySQLConnector."""

from __future__ import annotations

import os

import pytest

from app.connectors.base import ConnectorError
from app.connectors.mysql.client import (
    MySQLConfig,
    MySQLConnector,
    map_mysql_type,
    resolve_mysql_schema,
)


class TestMapMySQLType:
    @pytest.mark.parametrize(
        ("data_type", "column_type", "expected"),
        [
            ("int", "int", "INTEGER"),
            ("bigint", "bigint", "INTEGER"),
            ("decimal", "decimal(10,2)", "DECIMAL"),
            ("double", "double", "FLOAT"),
            ("tinyint", "tinyint(1)", "BOOLEAN"),
            ("datetime", "datetime", "TIMESTAMP"),
            ("json", "json", "JSON"),
            ("varchar", "varchar(255)", "VARCHAR"),
        ],
    )
    def test_maps_canonical_types(self, data_type, column_type, expected):
        assert map_mysql_type(data_type, column_type) == expected

    def test_resolve_schema_defaults_to_database(self):
        assert resolve_mysql_schema("", "mydb") == "mydb"
        assert resolve_mysql_schema("custom", "mydb") == "custom"


class TestMySQLConfig:
    def test_connect_rejects_bad_host(self):
        config = MySQLConfig(
            host="127.0.0.1",
            port=1,
            user="nobody",
            password="secret",
            database="mysql",
        )
        with pytest.raises(ConnectorError, match="Could not connect to MySQL"):
            config.connect(connect_timeout=1)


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
def seeded_mysql(mysql_config: MySQLConfig):
    """Create users + orders tables with FK; drop on teardown."""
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
                    country VARCHAR(50)
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id INT AUTO_INCREMENT PRIMARY KEY,
                    user_id INT NOT NULL,
                    amount DECIMAL(10, 2) NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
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
class TestMySQLConnectorIntegration:
    def test_connection(self, mysql_config: MySQLConfig):
        connector = MySQLConnector(mysql_config)
        assert connector.test_connection() is True

    def test_list_databases(self, mysql_config: MySQLConfig):
        connector = MySQLConnector(mysql_config)
        dbs = connector.list_databases()
        assert mysql_config.database in dbs

    def test_list_schemas(self, mysql_config: MySQLConfig):
        connector = MySQLConnector(mysql_config)
        schemas = connector.list_schemas(mysql_config.database)
        assert mysql_config.database in schemas

    def test_list_tables(self, seeded_mysql: MySQLConfig):
        connector = MySQLConnector(seeded_mysql)
        schema = seeded_mysql.database
        tables = connector.list_tables(seeded_mysql.database, schema)
        names = {t.name.lower() for t in tables}
        assert names == {"orders", "users"}

    def test_describe_table(self, seeded_mysql: MySQLConfig):
        connector = MySQLConnector(seeded_mysql)
        schema = seeded_mysql.database
        fields = connector.describe_table(
            seeded_mysql.database,
            schema,
            "users",
        )
        by_name = {f.name: f for f in fields}
        assert by_name["user_id"].is_primary_key is True
        assert by_name["user_id"].data_type == "INTEGER"
        assert by_name["email"].is_unique is True
        assert by_name["email"].is_nullable is False
        assert by_name["country"].data_type == "VARCHAR"

    def test_describe_table_missing_raises(self, seeded_mysql: MySQLConfig):
        connector = MySQLConnector(seeded_mysql)
        schema = seeded_mysql.database
        with pytest.raises(ConnectorError, match="not found"):
            connector.describe_table(
                seeded_mysql.database,
                schema,
                "no_such_table",
            )

    def test_orders_fk_column(self, seeded_mysql: MySQLConfig):
        connector = MySQLConnector(seeded_mysql)
        schema = seeded_mysql.database
        fields = connector.describe_table(
            seeded_mysql.database,
            schema,
            "orders",
        )
        user_id = next(f for f in fields if f.name == "user_id")
        assert user_id.data_type == "INTEGER"
        assert user_id.is_nullable is False
