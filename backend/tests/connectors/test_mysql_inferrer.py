"""Tests for MySQLRelationshipInferrer (FK metadata from information_schema)."""

from __future__ import annotations

import os

import pytest

from app.connectors.base import InferredRelationship
from app.connectors.mysql.client import MySQLConfig
from app.connectors.mysql.inferrer import MySQLRelationshipInferrer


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
def seeded_fk_schema(mysql_config: MySQLConfig):
    conn = mysql_config.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS articles")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            cur.execute("""
                CREATE TABLE users (
                    user_id INT AUTO_INCREMENT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL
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
            cur.execute("""
                CREATE TABLE articles (
                    article_id INT AUTO_INCREMENT PRIMARY KEY,
                    title VARCHAR(255) NOT NULL
                )
            """)
        conn.commit()
        yield mysql_config
    finally:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS articles")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
        conn.close()


class TestMySQLInferrerUnit:
    def test_fetch_query_logs_returns_empty(self):
        inferrer = MySQLRelationshipInferrer(
            MySQLConfig(host="localhost", user="u", password="p", database="db"),
        )
        assert inferrer.fetch_query_logs("db", "db") == []

    def test_infer_empty_table_list(self):
        inferrer = MySQLRelationshipInferrer(
            MySQLConfig(host="localhost", user="u", password="p", database="db"),
        )
        assert inferrer.infer_relationships("db", "db", []) == []


@pytest.mark.integration
class TestMySQLInferrerIntegration:
    def test_discovers_users_orders_fk(self, seeded_fk_schema: MySQLConfig):
        inferrer = MySQLRelationshipInferrer(seeded_fk_schema)
        schema = seeded_fk_schema.database
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            schema,
            ["users", "orders"],
        )
        assert len(rels) == 1
        rel = rels[0]
        assert rel == InferredRelationship(
            source_table="users",
            source_column="user_id",
            target_table="orders",
            target_column="user_id",
            confidence=1.0,
            sample_query_count=1,
        )

    def test_parent_not_in_import_list_excluded(self, seeded_fk_schema: MySQLConfig):
        inferrer = MySQLRelationshipInferrer(seeded_fk_schema)
        schema = seeded_fk_schema.database
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            schema,
            ["orders"],
        )
        assert rels == []

    def test_unrelated_table_not_in_results(self, seeded_fk_schema: MySQLConfig):
        inferrer = MySQLRelationshipInferrer(seeded_fk_schema)
        schema = seeded_fk_schema.database
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            schema,
            ["users", "orders", "articles"],
        )
        assert len(rels) == 1
        assert rels[0].target_table == "orders"

    def test_table_name_case_insensitive(self, seeded_fk_schema: MySQLConfig):
        inferrer = MySQLRelationshipInferrer(seeded_fk_schema)
        schema = seeded_fk_schema.database
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            schema,
            ["USERS", "Orders"],
        )
        assert len(rels) == 1
        assert rels[0].source_table.lower() == "users"
        assert rels[0].target_column == "user_id"


@pytest.mark.integration
class TestMySQLCompositeFk:
    @pytest.fixture()
    def composite_schema(self, mysql_config: MySQLConfig):
        conn = mysql_config.connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SET FOREIGN_KEY_CHECKS = 0")
                cur.execute("DROP TABLE IF EXISTS line_items")
                cur.execute("DROP TABLE IF EXISTS order_lines")
                cur.execute("SET FOREIGN_KEY_CHECKS = 1")
                cur.execute("""
                    CREATE TABLE order_lines (
                        order_id INT NOT NULL,
                        line_no INT NOT NULL,
                        PRIMARY KEY (order_id, line_no)
                    )
                """)
                cur.execute("""
                    CREATE TABLE line_items (
                        order_id INT NOT NULL,
                        line_no INT NOT NULL,
                        sku VARCHAR(64) NOT NULL,
                        FOREIGN KEY (order_id, line_no)
                            REFERENCES order_lines (order_id, line_no)
                    )
                """)
            conn.commit()
            yield mysql_config
        finally:
            with conn.cursor() as cur:
                cur.execute("SET FOREIGN_KEY_CHECKS = 0")
                cur.execute("DROP TABLE IF EXISTS line_items")
                cur.execute("DROP TABLE IF EXISTS order_lines")
                cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            conn.commit()
            conn.close()

    def test_composite_fk_emits_one_edge_per_column_pair(
        self,
        composite_schema: MySQLConfig,
    ):
        inferrer = MySQLRelationshipInferrer(composite_schema)
        schema = composite_schema.database
        rels = inferrer.infer_relationships(
            composite_schema.database,
            schema,
            ["order_lines", "line_items"],
        )
        assert len(rels) == 2
        pairs = {(r.source_column, r.target_column) for r in rels}
        assert pairs == {("order_id", "order_id"), ("line_no", "line_no")}
