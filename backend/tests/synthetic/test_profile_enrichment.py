"""
Phase 1 enrichment tests: quantile sketches, pattern classification,
uniqueness detection, FK fan-out profiling, JSON type_mix, and the
pluggable ProfileProvider — exercised against a real temp SQLite database
(no mocks).
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.connectors.base import ConnectorProfileProvider, ProfileProvider
from app.connectors.snowflake.profiler import (
    PERCENTILE_GRID,
    ColumnProfile,
    classify_pattern,
    derive_generation_hints,
)
from app.connectors.sqlite.client import SQLiteConnector
from app.connectors.sqlite.profiler import SQLiteProfiler

# ---------------------------------------------------------------------------
# Fixture: realistic relational schema with PK/FK skew + JSON polymorphism
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory):
    db_path = str(tmp_path_factory.mktemp("enrich") / "seed.db")
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE users (
            user_id INTEGER PRIMARY KEY,
            email TEXT UNIQUE,
            signup_date TEXT,
            is_active INTEGER
        );
        CREATE TABLE orders (
            order_id INTEGER PRIMARY KEY,
            user_id INTEGER REFERENCES users(user_id),
            amount REAL,
            status TEXT,
            properties TEXT
        );
    """)
    rng_state = 12345

    def lcg():  # deterministic pseudo-random without random module seeding ambiguity
        nonlocal rng_state
        rng_state = (rng_state * 1103515245 + 12345) % (2**31)
        return rng_state / (2**31)

    users = [
        (
            i,
            f"user{i}@example.com",
            f"2023-{(i % 12) + 1:02d}-{(i % 28) + 1:02d} 10:00:00",
            1 if lcg() < 0.7 else 0,
        )
        for i in range(1, 201)
    ]
    conn.executemany("INSERT INTO users VALUES (?,?,?,?)", users)

    # Skewed fan-out: user 1 gets many orders, half of users get none.
    orders = []
    oid = 1
    for i in range(1, 201):
        if i == 1:
            n = 50
        elif i <= 100:
            n = 1 + int(lcg() * 5)
        else:
            n = 0
        for _ in range(n):
            # polymorphic JSON: "code" is int on ~40% of rows, string otherwise
            code = oid * 7 if lcg() < 0.4 else f"C-{oid:05d}"
            props = (
                json.dumps(
                    {
                        "browser": ["Chrome", "Firefox", "Safari"][oid % 3],
                        "code": code,
                    }
                )
                if lcg() < 0.9
                else None
            )
            orders.append(
                (
                    oid,
                    i,
                    round(10 + lcg() * 990, 2),
                    ["open", "shipped", "returned"][oid % 3],
                    props,
                )
            )
            oid += 1
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture(scope="module")
def config(seeded_db):
    class Cfg:
        db_path = seeded_db

    return Cfg()


@pytest.fixture(scope="module")
def profiles(config):
    profiler = SQLiteProfiler(config)
    return {
        p.table_name: p
        for p in profiler.profile_tables(
            "main",
            "main",
            ["users", "orders"],
            column_types_map={
                "users": {"signup_date": "TIMESTAMP", "is_active": "BOOLEAN"},
            },
        )
    }


# ---------------------------------------------------------------------------
# Column enrichment
# ---------------------------------------------------------------------------


class TestQuantileSketch:
    def test_numeric_quantiles_collected(self, profiles):
        amount = profiles["orders"].get_column("amount")
        assert amount.quantiles is not None
        assert len(amount.quantiles) == len(PERCENTILE_GRID)
        assert amount.quantiles == sorted(amount.quantiles)
        assert amount.quantiles[0] == pytest.approx(amount.min_value)
        assert amount.quantiles[-1] == pytest.approx(amount.max_value)

    def test_datetime_quantiles_are_epochs(self, profiles):
        signup = profiles["users"].get_column("signup_date")
        assert signup.quantiles is not None
        assert len(signup.quantiles) == len(PERCENTILE_GRID)
        # 2023 dates → epoch range sanity check
        assert 1.6e9 < signup.quantiles[0] < 1.8e9

    def test_boolean_true_rate(self, profiles):
        active = profiles["users"].get_column("is_active")
        assert active.true_rate is not None
        assert 0.5 < active.true_rate < 0.9


class TestPatternAndUniqueness:
    def test_email_pattern_detected(self, profiles):
        email = profiles["users"].get_column("email")
        assert email.pattern_class == "email"
        assert email.uniqueness == "statistical"
        assert email.pk_strategy == "pattern"
        assert email.avg_length is not None

    def test_sequential_pk_detected(self, profiles):
        pk = profiles["users"].get_column("user_id")
        assert pk.is_integer
        assert pk.uniqueness == "statistical"
        assert pk.pk_strategy == "sequential"

    def test_non_unique_column_has_no_strategy(self, profiles):
        status = profiles["orders"].get_column("status")
        assert status.uniqueness is None
        assert status.pk_strategy is None
        assert status.top_categories  # low cardinality → top-N retained

    def test_declared_unique_in_field_info(self, config):
        connector = SQLiteConnector(config)
        fields = {f.name: f for f in connector.describe_table("main", "main", "users")}
        assert fields["email"].is_unique
        assert not fields["signup_date"].is_unique


class TestDeriveHintsStandalone:
    """derive_generation_hints works on hand-built profiles (custom providers)."""

    def test_uuid_strategy(self):
        p = ColumnProfile(
            column_name="id",
            data_type="VARCHAR",
            total_rows=100,
            null_count=0,
            null_rate=0.0,
            distinct_count=100,
            cardinality_ratio=1.0,
        )
        p.pattern_class = "uuid"
        derive_generation_hints(p)
        assert p.uniqueness == "statistical"
        assert p.pk_strategy == "uuid"

    def test_classify_pattern_threshold(self):
        assert classify_pattern({"uuid": 96, "hex": 100}, 100) == "uuid"
        assert classify_pattern({"uuid": 90, "hex": 100}, 100) == "hex"
        assert classify_pattern({"digits": 50}, 100) is None


# ---------------------------------------------------------------------------
# JSON type_mix
# ---------------------------------------------------------------------------


class TestJsonTypeMix:
    def test_polymorphic_path_records_type_mix(self, profiles):
        schemas = profiles["orders"].json_schemas
        assert "properties" in schemas
        code = next(f for f in schemas["properties"].fields if f.key_path == "code")
        assert set(code.type_mix) == {"string", "number"}
        assert code.type_mix["number"] == pytest.approx(0.4, abs=0.15)
        assert sum(code.type_mix.values()) == pytest.approx(1.0)

    def test_monotype_path(self, profiles):
        schemas = profiles["orders"].json_schemas
        browser = next(f for f in schemas["properties"].fields if f.key_path == "browser")
        assert browser.type_mix == {"string": pytest.approx(1.0)}
        assert browser.top_values  # low cardinality → categorical values kept


# ---------------------------------------------------------------------------
# Relationship fan-out
# ---------------------------------------------------------------------------


class TestRelationshipProfiling:
    def test_fanout_distribution(self, config):
        profiler = SQLiteProfiler(config)
        rels = profiler.profile_relationships(
            "main",
            "main",
            [("users", "user_id", "orders", "user_id")],
        )
        assert len(rels) == 1
        rp = rels[0]
        assert rp.fanout_max == 50.0  # the hot user
        assert rp.fanout_min >= 1.0
        assert len(rp.fanout_quantiles) == len(PERCENTILE_GRID)
        assert rp.fanout_quantiles[-1] == 50.0
        assert len(rp.fanout_counts) == 100  # users 1–100 have orders
        assert rp.fanout_counts[-1] == 50.0
        # half of users have no orders
        assert rp.parents_with_children_ratio == pytest.approx(0.5)
        assert rp.child_null_fk_rate == 0.0
        assert rp.child_total_rows > 200


# ---------------------------------------------------------------------------
# ProfileProvider plumbing
# ---------------------------------------------------------------------------


class TestProfileProvider:
    def test_connector_provider_delegates(self, config):
        provider = ConnectorProfileProvider(SQLiteProfiler(config))
        tables = provider.get_table_profiles("main", "main", ["users"])
        assert tables[0].table_name == "users"
        rels = provider.get_relationship_profiles(
            "main",
            "main",
            [("users", "user_id", "orders", "user_id")],
        )
        assert len(rels) == 1

    def test_provider_without_fanout_support_returns_empty(self):
        class MinimalProfiler:
            def profile_relationships(self, database, schema, rel_specs):
                raise NotImplementedError

        provider = ConnectorProfileProvider(MinimalProfiler())
        assert (
            provider.get_relationship_profiles(
                "main",
                "main",
                [("a", "id", "b", "a_id")],
            )
            == []
        )

    def test_custom_provider_is_pluggable(self):
        """An external profiling system only needs to implement the ABC."""

        class CatalogBackedProvider(ProfileProvider):
            def get_table_profiles(self, database, schema, table_names, column_types_map=None):
                cols = [
                    ColumnProfile(
                        column_name="id",
                        data_type="INTEGER",
                        total_rows=10,
                        null_count=0,
                        null_rate=0.0,
                        distinct_count=10,
                        cardinality_ratio=1.0,
                        min_value=1,
                        max_value=10,
                    )
                ]
                for c in cols:
                    derive_generation_hints(c)
                from app.connectors.snowflake.profiler import TableProfile

                return [
                    TableProfile(
                        table_name=t,
                        schema_name=schema,
                        database=database,
                        total_rows=10,
                        columns=cols,
                    )
                    for t in table_names
                ]

            def get_relationship_profiles(self, database, schema, rel_specs):
                return []

        provider = CatalogBackedProvider()
        [tp] = provider.get_table_profiles("db", "sch", ["t"])
        assert tp.columns[0].pk_strategy == "sequential"
