"""Unit tests for SnowflakeTransformer cardinality inference."""
from __future__ import annotations

from app.connectors.base import FieldInfo, InferredRelationship, TableInfo
from app.connectors.snowflake.transformer import SnowflakeTransformer


def _field(name: str, *, pk: bool = False) -> FieldInfo:
    return FieldInfo(
        name=name,
        data_type="INTEGER",
        is_nullable=False,
        is_primary_key=pk,
        is_unique=pk,
    )


def _table(name: str) -> TableInfo:
    return TableInfo(name=name, schema="public", database="db")


def _rel(
    source_table: str,
    source_column: str,
    target_table: str,
    target_column: str,
) -> InferredRelationship:
    return InferredRelationship(
        source_table=source_table,
        source_column=source_column,
        target_table=target_table,
        target_column=target_column,
        confidence=1.0,
        sample_query_count=1,
    )


class TestInferCardinality:
    def test_same_named_fk_pk_columns_one_to_many(self):
        """users.user_id (PK) ← orders.user_id (FK) must not become one_to_one."""
        tables = [
            (_table("users"), [_field("user_id", pk=True), _field("email")]),
            (_table("orders"), [_field("order_id", pk=True), _field("user_id")]),
        ]
        rel = _rel("users", "user_id", "orders", "user_id")

        _, rels = SnowflakeTransformer.transform_import(tables, [rel])

        assert len(rels) == 1
        assert rels[0].relationship_type == "one_to_many"

    def test_differently_named_fk_pk_columns_one_to_many(self):
        """users.id (PK) ← orders.customer_id (FK)."""
        tables = [
            (_table("users"), [_field("id", pk=True), _field("email")]),
            (_table("orders"), [_field("order_id", pk=True), _field("customer_id")]),
        ]
        rel = _rel("users", "id", "orders", "customer_id")

        _, rels = SnowflakeTransformer.transform_import(tables, [rel])

        assert len(rels) == 1
        assert rels[0].relationship_type == "one_to_many"

    def test_both_sides_genuinely_pk_one_to_one(self):
        """users.user_id (PK) ↔ profiles.user_id (PK) — true one-to-one."""
        tables = [
            (_table("users"), [_field("user_id", pk=True), _field("email")]),
            (_table("profiles"), [_field("user_id", pk=True), _field("bio")]),
        ]
        rel = _rel("users", "user_id", "profiles", "user_id")

        _, rels = SnowflakeTransformer.transform_import(tables, [rel])

        assert len(rels) == 1
        assert rels[0].relationship_type == "one_to_one"

    def test_no_pk_match_falls_back_to_many_to_many(self):
        tables = [
            (_table("a"), [_field("x"), _field("y")]),
            (_table("b"), [_field("p"), _field("q")]),
        ]
        rel = _rel("a", "x", "b", "p")

        _, rels = SnowflakeTransformer.transform_import(tables, [rel])

        assert rels[0].relationship_type == "many_to_many"
