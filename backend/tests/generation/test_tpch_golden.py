"""Golden end-to-end test: real TPC-H data → SQLite → enriched profiling →
ProfileSynthesizer → statistical + integrity assertions.

Uses DuckDB's tpch extension to generate TPC-H at sf=0.01 (1.5k customers,
15k orders, ~60k lineitems), loads customer/orders/lineitem into a temp
SQLite database with the _synthlayer_column_types metadata table (the same
shape import_csv_to_sqlite.py produces), then runs the full profile-driven
pipeline: ConnectorProfileProvider → ProfileSynthesizer.
"""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd
import pytest

duckdb = pytest.importorskip("duckdb")

from app.connectors.base import ConnectorProfileProvider
from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.connectors.sqlite.profiler import SQLiteProfiler
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, FakeRelationship

pytestmark = pytest.mark.slow

_TABLES = {
    "customer": {
        "cols": ["c_custkey", "c_name", "c_acctbal", "c_mktsegment", "c_nationkey"],
        "types": {
            "c_custkey": "INTEGER",
            "c_name": "VARCHAR",
            "c_acctbal": "FLOAT",
            "c_mktsegment": "VARCHAR",
            "c_nationkey": "INTEGER",
        },
    },
    "orders": {
        "cols": ["o_orderkey", "o_custkey", "o_totalprice", "o_orderstatus", "o_orderdate"],
        "types": {
            "o_orderkey": "INTEGER",
            "o_custkey": "INTEGER",
            "o_totalprice": "FLOAT",
            "o_orderstatus": "VARCHAR",
            "o_orderdate": "DATE",
        },
    },
    "lineitem": {
        "cols": [
            "l_orderkey",
            "l_linenumber",
            "l_quantity",
            "l_extendedprice",
            "l_returnflag",
            "l_shipdate",
        ],
        "types": {
            "l_orderkey": "INTEGER",
            "l_linenumber": "INTEGER",
            "l_quantity": "FLOAT",
            "l_extendedprice": "FLOAT",
            "l_returnflag": "VARCHAR",
            "l_shipdate": "DATE",
        },
    },
}


@pytest.fixture(scope="module")
def tpch_sqlite(tmp_path_factory) -> str:
    """TPC-H sf=0.01 loaded into a temp SQLite database."""
    duck = duckdb.connect()
    try:
        duck.execute("CALL dbgen(sf=0.01)")
    except Exception as exc:
        pytest.skip(f"duckdb tpch extension unavailable: {exc}")

    db_path = str(tmp_path_factory.mktemp("tpch") / "tpch.db")
    lite = sqlite3.connect(db_path)
    lite.execute(
        "CREATE TABLE _synthlayer_column_types (table_name TEXT, column_name TEXT, data_type TEXT)",
    )
    for table, spec in _TABLES.items():
        col_list = ", ".join(spec["cols"])
        rows = duck.execute(f"SELECT {col_list} FROM {table}").fetchall()

        def _adapt(v):
            if hasattr(v, "isoformat"):  # date/datetime → ISO text
                return str(v)
            if type(v).__name__ == "Decimal":
                return float(v)
            return v

        rows = [tuple(_adapt(v) for v in row) for row in rows]
        ddl_cols = ", ".join(
            f'"{c}" {"INTEGER" if spec["types"][c] == "INTEGER" else "REAL" if spec["types"][c] == "FLOAT" else "TEXT"}'
            for c in spec["cols"]
        )
        lite.execute(f'CREATE TABLE "{table}" ({ddl_cols})')
        placeholders = ", ".join("?" * len(spec["cols"]))
        lite.executemany(
            f'INSERT INTO "{table}" VALUES ({placeholders})',
            rows,
        )
        lite.executemany(
            "INSERT INTO _synthlayer_column_types VALUES (?, ?, ?)",
            [(table, c, t) for c, t in spec["types"].items()],
        )
    lite.commit()
    lite.close()
    duck.close()
    return db_path


@pytest.fixture(scope="module")
def pipeline_output(tpch_sqlite):
    """Run profiling + generation once; share across assertions."""

    class Cfg:
        db_path = tpch_sqlite

    provider = ConnectorProfileProvider(SQLiteProfiler(Cfg()))
    profiles = provider.get_table_profiles(
        "main",
        "main",
        list(_TABLES),
    )
    rel_specs = [
        ("customer", "c_custkey", "orders", "o_custkey"),
        ("orders", "o_orderkey", "lineitem", "l_orderkey"),
    ]
    rel_profiles = provider.get_relationship_profiles("main", "main", rel_specs)

    datasets = [
        FakeDataset(
            "ds-c",
            "customer",
            [
                FakeField("c_custkey", "INTEGER", is_primary_key=True),
                FakeField("c_name", "VARCHAR"),
                FakeField("c_acctbal", "FLOAT"),
                FakeField("c_mktsegment", "VARCHAR"),
                FakeField("c_nationkey", "INTEGER"),
            ],
        ),
        FakeDataset(
            "ds-o",
            "orders",
            [
                FakeField("o_orderkey", "INTEGER", is_primary_key=True),
                FakeField("o_custkey", "INTEGER"),
                FakeField("o_totalprice", "FLOAT"),
                FakeField("o_orderstatus", "VARCHAR"),
                FakeField("o_orderdate", "DATE"),
            ],
        ),
        FakeDataset(
            "ds-l",
            "lineitem",
            [
                FakeField("l_orderkey", "INTEGER"),
                FakeField("l_linenumber", "INTEGER"),
                FakeField("l_quantity", "FLOAT"),
                FakeField("l_extendedprice", "FLOAT"),
                FakeField("l_returnflag", "VARCHAR"),
                FakeField("l_shipdate", "DATE"),
            ],
        ),
    ]
    relationships = [
        FakeRelationship(
            "ds-c",
            "ds-o",
            column_pairs=[
                {"source_column": "c_custkey", "target_column": "o_custkey", "role": "join_key"},
            ],
        ),
        FakeRelationship(
            "ds-o",
            "ds-l",
            column_pairs=[
                {"source_column": "o_orderkey", "target_column": "l_orderkey", "role": "join_key"},
            ],
        ),
    ]

    def run(seed: int):
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            rel_profiles=rel_profiles,
            seed=seed,
        )
        synth.train([])
        return synth.generate()

    return profiles, run, run(42)


class TestTpchGolden:
    def test_row_counts_match_source(self, pipeline_output):
        profiles, _, result = pipeline_output
        by_name = {p.table_name: p for p in profiles}
        for table in _TABLES:
            assert len(result.tables[table]) == by_name[table].total_rows

    def test_pk_uniqueness(self, pipeline_output):
        _, _, result = pipeline_output
        assert result.tables["customer"]["c_custkey"].is_unique
        assert result.tables["orders"]["o_orderkey"].is_unique

    def test_fk_integrity_both_levels(self, pipeline_output):
        _, _, result = pipeline_output
        custkeys = set(result.tables["customer"]["c_custkey"])
        orderkeys = set(result.tables["orders"]["o_orderkey"])
        assert result.tables["orders"]["o_custkey"].dropna().isin(custkeys).all()
        assert result.tables["lineitem"]["l_orderkey"].dropna().isin(orderkeys).all()

    def test_numeric_quantiles_within_tolerance(self, pipeline_output):
        profiles, _, result = pipeline_output
        orders_profile = next(p for p in profiles if p.table_name == "orders")
        prof_q = np.asarray(orders_profile.get_column("o_totalprice").quantiles)
        gen_q = np.quantile(
            result.tables["orders"]["o_totalprice"].dropna(),
            PERCENTILE_GRID,
        )
        value_range = prof_q[-1] - prof_q[0]
        assert np.abs(gen_q - prof_q).max() <= value_range * 0.05

    def test_categorical_frequencies_within_tolerance(self, pipeline_output):
        profiles, _, result = pipeline_output
        orders_profile = next(p for p in profiles if p.table_name == "orders")
        col = orders_profile.get_column("o_orderstatus")
        gen_freqs = result.tables["orders"]["o_orderstatus"].value_counts(
            normalize=True,
        )
        for cat, freq in zip(col.top_categories, col.top_category_freqs, strict=False):
            assert gen_freqs.get(cat, 0.0) == pytest.approx(freq, abs=0.02)

    def test_dates_within_profiled_range(self, pipeline_output):
        profiles, _, result = pipeline_output
        orders_profile = next(p for p in profiles if p.table_name == "orders")
        col = orders_profile.get_column("o_orderdate")
        dates = result.tables["orders"]["o_orderdate"]
        assert dates.str.match(r"^\d{4}-\d{2}-\d{2}$").all()
        assert (dates >= col.min_datetime[:10]).all()
        assert (dates <= col.max_datetime[:10]).all()

    def test_fanout_shape(self, pipeline_output):
        """Orders-per-customer skew should be in the right ballpark of the
        real TPC-H fan-out (avg ~10 orders per ordering customer)."""
        _, _, result = pipeline_output
        counts = result.tables["orders"]["o_custkey"].value_counts()
        assert 5 < counts.mean() < 25

    def test_quality_score(self, pipeline_output):
        _, _, result = pipeline_output
        assert result.quality_score > 85

    def test_determinism_across_runs(self, pipeline_output):
        _, run, first = pipeline_output
        second = run(42)
        for name in first.tables:
            pd.testing.assert_frame_equal(first.tables[name], second.tables[name])

    def test_different_seed_differs(self, pipeline_output):
        _, run, first = pipeline_output
        other = run(43)
        assert not first.tables["orders"]["o_totalprice"].equals(
            other.tables["orders"]["o_totalprice"],
        )


class TestTpchConditioned:
    """F4 golden variant: o_orderstatus conditions o_totalprice."""

    def test_discriminated_run_scores_well_and_separates_groups(self, tpch_sqlite):
        class Cfg:
            db_path = tpch_sqlite

        from app.connectors.sqlite.profiler import SQLiteProfiler

        profile = SQLiteProfiler(Cfg()).profile_table(
            "main",
            "main",
            "orders",
            column_types=_TABLES["orders"]["types"],
            discriminator_column="o_orderstatus",
        )
        assert profile.discriminator is not None
        totalprice = profile.get_column("o_totalprice")
        assert totalprice.group_stats  # per-status quantiles collected

        datasets = [
            FakeDataset(
                "ds-o",
                "orders",
                [
                    FakeField("o_orderkey", "INTEGER", is_primary_key=True),
                    FakeField("o_custkey", "INTEGER"),
                    FakeField("o_totalprice", "FLOAT"),
                    FakeField("o_orderstatus", "VARCHAR"),
                    FakeField("o_orderdate", "DATE"),
                ],
            )
        ]
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=[],
            profiles=[profile],
            seed=7,
        )
        synth.train([])
        result = synth.generate()
        df = result.tables["orders"]

        # group frequencies track the real TPC-H status split
        real_freqs = dict(
            zip(
                profile.discriminator.groups,
                profile.discriminator.group_freqs,
                strict=False,
            )
        )
        gen_freqs = df["o_orderstatus"].value_counts(normalize=True)
        for status, freq in real_freqs.items():
            assert gen_freqs.get(status, 0.0) == pytest.approx(freq, abs=0.02)

        # conditioned per-group means track the per-group profiles
        for status, gs in totalprice.group_stats.items():
            if gs.quantiles:
                gen_mean = df.loc[df["o_orderstatus"] == status, "o_totalprice"].mean()
                prof_mid = gs.quantiles[10]  # median of the 21-point grid
                spread = gs.quantiles[-1] - gs.quantiles[0]
                assert abs(gen_mean - prof_mid) < spread * 0.25

        assert result.quality_score > 80
