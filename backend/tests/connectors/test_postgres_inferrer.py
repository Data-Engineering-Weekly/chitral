"""Tests for PostgresRelationshipInferrer (FK metadata from information_schema)."""

from __future__ import annotations

import os

import pytest

from app.connectors.base import InferredRelationship
from app.connectors.postgres.client import PostgresConfig
from app.connectors.postgres.inferrer import PostgresRelationshipInferrer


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
def seeded_fk_schema(postgres_config: PostgresConfig):
    """users ← orders FK; articles has no FK to selected set."""
    conn = postgres_config.connect()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS articles")
            cur.execute("DROP TABLE IF EXISTS users")
            cur.execute("""
                CREATE TABLE users (
                    user_id SERIAL PRIMARY KEY,
                    email TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE orders (
                    order_id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(user_id),
                    amount NUMERIC(10, 2) NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE articles (
                    article_id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL
                )
            """)
        yield postgres_config
    finally:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS orders")
            cur.execute("DROP TABLE IF EXISTS articles")
            cur.execute("DROP TABLE IF EXISTS users")
        conn.close()


class TestPostgresInferrerUnit:
    def test_fetch_query_logs_returns_empty(self):
        inferrer = PostgresRelationshipInferrer(
            PostgresConfig(
                host="localhost",
                user="u",
                password="p",
                database="db",
            ),
        )
        assert inferrer.fetch_query_logs("db", "public") == []

    def test_infer_empty_table_list(self):
        inferrer = PostgresRelationshipInferrer(
            PostgresConfig(
                host="localhost",
                user="u",
                password="p",
                database="db",
            ),
        )
        assert inferrer.infer_relationships("db", "public", []) == []

    def test_min_confidence_above_one_filters_all(self):
        inferrer = PostgresRelationshipInferrer(
            PostgresConfig(
                host="localhost",
                user="u",
                password="p",
                database="db",
            ),
        )
        assert (
            inferrer.infer_relationships(
                "db",
                "public",
                ["users"],
                min_confidence=1.1,
            )
            == []
        )


@pytest.mark.integration
class TestPostgresInferrerIntegration:
    def test_discovers_users_orders_fk(self, seeded_fk_schema: PostgresConfig):
        inferrer = PostgresRelationshipInferrer(seeded_fk_schema)
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            "public",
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

    def test_parent_not_in_import_list_excluded(
        self,
        seeded_fk_schema: PostgresConfig,
    ):
        inferrer = PostgresRelationshipInferrer(seeded_fk_schema)
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            "public",
            ["orders"],
        )
        assert rels == []

    def test_unrelated_table_not_in_results(
        self,
        seeded_fk_schema: PostgresConfig,
    ):
        inferrer = PostgresRelationshipInferrer(seeded_fk_schema)
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            "public",
            ["users", "orders", "articles"],
        )
        assert len(rels) == 1
        assert rels[0].target_table == "orders"

    def test_table_name_case_insensitive(
        self,
        seeded_fk_schema: PostgresConfig,
    ):
        inferrer = PostgresRelationshipInferrer(seeded_fk_schema)
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            "public",
            ["USERS", "Orders"],
        )
        assert len(rels) == 1
        assert rels[0].source_table == "users"
        assert rels[0].target_column == "user_id"

    def test_min_confidence_threshold(self, seeded_fk_schema: PostgresConfig):
        inferrer = PostgresRelationshipInferrer(seeded_fk_schema)
        rels = inferrer.infer_relationships(
            seeded_fk_schema.database,
            "public",
            ["users", "orders"],
            min_confidence=0.5,
        )
        assert len(rels) == 1
        assert rels[0].confidence == 1.0


@pytest.mark.integration
class TestPostgresCompositeFk:
    @pytest.fixture()
    def composite_schema(self, postgres_config: PostgresConfig):
        conn = postgres_config.connect()
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS line_items")
                cur.execute("DROP TABLE IF EXISTS order_lines")
                cur.execute("""
                    CREATE TABLE order_lines (
                        order_id INTEGER NOT NULL,
                        line_no INTEGER NOT NULL,
                        PRIMARY KEY (order_id, line_no)
                    )
                """)
                cur.execute("""
                    CREATE TABLE line_items (
                        order_id INTEGER NOT NULL,
                        line_no INTEGER NOT NULL,
                        sku TEXT NOT NULL,
                        FOREIGN KEY (order_id, line_no)
                            REFERENCES order_lines (order_id, line_no)
                    )
                """)
            yield postgres_config
        finally:
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS line_items")
                cur.execute("DROP TABLE IF EXISTS order_lines")
            conn.close()

    def test_composite_fk_emits_one_edge_per_column_pair(
        self,
        composite_schema: PostgresConfig,
    ):
        inferrer = PostgresRelationshipInferrer(composite_schema)
        rels = inferrer.infer_relationships(
            composite_schema.database,
            "public",
            ["order_lines", "line_items"],
        )
        assert len(rels) == 2
        pairs = {(r.source_column, r.target_column) for r in rels}
        assert pairs == {("order_id", "order_id"), ("line_no", "line_no")}
        for rel in rels:
            assert rel.source_table == "order_lines"
            assert rel.target_table == "line_items"
            assert rel.confidence == 1.0
