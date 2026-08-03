"""Shared fixtures for generation-engine tests.

The profile engine has no heavy dependencies — these tests run the real
code with statistical assertions, no mocking.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field

import pytest

from app.connectors.snowflake.profiler import (
    ColumnProfile,
    RelationshipProfile,
    TableProfile,
    derive_generation_hints,
)

# Lightweight ORM stand-ins (engine duck-types Dataset/Field/Relationship)


@dataclass
class FakeField:
    name: str
    data_type: str
    is_primary_key: bool = False


@dataclass
class FakeDataset:
    id: str
    name: str
    fields: list = dc_field(default_factory=list)
    synthesis_config: dict | None = None


@dataclass
class FakeRelationship:
    source_id: str
    target_id: str
    column_pairs: list = dc_field(default_factory=list)
    source_handle: str = ""
    target_handle: str = ""
    correlated_fanout: bool = False
    conditioning_column: str | None = None


def make_column(
    name: str,
    data_type: str = "VARCHAR",
    total_rows: int = 10_000,
    null_rate: float = 0.0,
    distinct_count: int = 100,
    **overrides,
) -> ColumnProfile:
    null_count = round(null_rate * total_rows)
    p = ColumnProfile(
        column_name=name,
        data_type=data_type,
        total_rows=total_rows,
        null_count=null_count,
        null_rate=null_count / total_rows if total_rows else 0.0,
        distinct_count=distinct_count,
        cardinality_ratio=distinct_count / total_rows if total_rows else 0.0,
    )
    for k, v in overrides.items():
        setattr(p, k, v)
    derive_generation_hints(p)
    return p


def linear_quantiles(lo: float, hi: float, n: int = 21) -> list[float]:
    return [lo + i * (hi - lo) / (n - 1) for i in range(n)]


@pytest.fixture
def users_orders():
    """Two-table parent/child schema with profiles + fan-out."""
    n_users, n_orders = 2_000, 10_000

    user_cols = [
        make_column(
            "user_id",
            "INTEGER",
            n_users,
            distinct_count=n_users,
            min_value=1.0,
            max_value=float(n_users),
            quantiles=linear_quantiles(1, n_users),
            is_integer=True,
        ),
        make_column(
            "email",
            "VARCHAR",
            n_users,
            distinct_count=n_users,
            min_length=10,
            max_length=30,
            avg_length=18.0,
            pattern_class="email",
        ),
        make_column(
            "country",
            "VARCHAR",
            n_users,
            distinct_count=3,
            top_categories=["US", "DE", "IN"],
            top_category_freqs=[0.6, 0.3, 0.1],
        ),
    ]
    order_cols = [
        make_column(
            "order_id",
            "INTEGER",
            n_orders,
            distinct_count=n_orders,
            min_value=1.0,
            max_value=float(n_orders),
            quantiles=linear_quantiles(1, n_orders),
            is_integer=True,
        ),
        make_column(
            "user_id",
            "INTEGER",
            n_orders,
            distinct_count=1_500,
            min_value=1.0,
            max_value=float(n_users),
            is_integer=True,
        ),
        make_column(
            "amount",
            "FLOAT",
            n_orders,
            distinct_count=9_000,
            null_rate=0.1,
            min_value=5.0,
            max_value=995.0,
            mean_value=500.0,
            stddev_value=200.0,
            quantiles=linear_quantiles(5.0, 995.0),
        ),
        make_column(
            "status",
            "VARCHAR",
            n_orders,
            distinct_count=3,
            top_categories=["open", "shipped", "returned"],
            top_category_freqs=[0.5, 0.4, 0.1],
        ),
        make_column(
            "created_at",
            "TIMESTAMP",
            n_orders,
            distinct_count=8_000,
            min_datetime="2023-01-01 00:00:00",
            max_datetime="2024-01-01 00:00:00",
            quantiles=linear_quantiles(1672531200.0, 1704067200.0),
        ),
    ]

    profiles = [
        TableProfile("users", "SCH", "DB", n_users, user_cols),
        TableProfile("orders", "SCH", "DB", n_orders, order_cols),
    ]
    datasets = [
        FakeDataset(
            "ds-users",
            "users",
            [
                FakeField("user_id", "INTEGER", is_primary_key=True),
                FakeField("email", "VARCHAR"),
                FakeField("country", "VARCHAR"),
            ],
        ),
        FakeDataset(
            "ds-orders",
            "orders",
            [
                FakeField("order_id", "INTEGER", is_primary_key=True),
                FakeField("user_id", "INTEGER"),
                FakeField("amount", "FLOAT"),
                FakeField("status", "VARCHAR"),
                FakeField("created_at", "TIMESTAMP"),
            ],
        ),
    ]
    relationships = [
        FakeRelationship(
            "ds-users",
            "ds-orders",
            column_pairs=[
                {
                    "source_column": "user_id",
                    "target_column": "user_id",
                    "role": "join_key",
                }
            ],
        ),
    ]
    rel_profiles = [
        RelationshipProfile(
            parent_table="users",
            parent_column="user_id",
            child_table="orders",
            child_column="user_id",
            child_total_rows=n_orders,
            child_null_fk_rate=0.0,
            fanout_min=1.0,
            fanout_max=40.0,
            fanout_avg=6.7,
            fanout_quantiles=linear_quantiles(1.0, 40.0),
            parents_with_children_ratio=0.75,
        ),
    ]
    return datasets, relationships, profiles, rel_profiles
