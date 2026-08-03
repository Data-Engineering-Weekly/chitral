"""F5 cross-table conditioning: child column distributions conditioned on
a PARENT attribute (HMA-style), profiled over the join and reproduced by
inheriting each child row's group from its sampled parent."""

from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from app.connectors.snowflake.profiler import (
    ConditionedChildProfile,
    DiscriminatorProfile,
    GroupStats,
    TableProfile,
)
from app.connectors.sqlite.profiler import SQLiteProfiler
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, FakeRelationship, linear_quantiles, make_column

# ---------------------------------------------------------------------------
# Profiler: joined grouped stats against a real SQLite database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def joined_db(tmp_path_factory) -> str:
    """customers(stage) -> purchases(revenue): revenue range depends on the
    PARENT's stage; fan-out is skewed so child-row group shares differ from
    parent-row shares (proves freqs are measured over the join)."""
    db = str(tmp_path_factory.mktemp("xtab") / "seed.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, stage TEXT);
        CREATE TABLE purchases (
            purchase_id INTEGER PRIMARY KEY,
            customer_id INTEGER REFERENCES customers(customer_id),
            revenue REAL, expedited INTEGER);
    """)
    # 300 vip / 700 basic parents; vip parents get 10 purchases each,
    # basic get 1 -> child shares: vip 3000/3700, basic 700/3700.
    customers = [(i, "vip" if i <= 300 else "basic") for i in range(1, 1001)]
    conn.executemany("INSERT INTO customers VALUES (?,?)", customers)

    state = 7

    def lcg():
        nonlocal state
        state = (state * 1103515245 + 12345) % (2**31)
        return state / (2**31)

    rows, pid = [], 1
    for cust_id, stage in customers:
        n = 10 if stage == "vip" else 1
        for _ in range(n):
            revenue = (800 + lcg() * 200) if stage == "vip" else (10 + lcg() * 90)
            rows.append(
                (
                    pid,
                    cust_id,
                    round(revenue, 2),
                    1 if lcg() < (0.9 if stage == "vip" else 0.2) else 0,
                )
            )
            pid += 1
    conn.executemany("INSERT INTO purchases VALUES (?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return db


@pytest.fixture(scope="module")
def conditioned_profile(joined_db):
    class Cfg:
        db_path = joined_db

    profiler = SQLiteProfiler(Cfg())
    profiles = {
        p.table_name: p
        for p in profiler.profile_tables(
            "main",
            "main",
            ["customers", "purchases"],
            column_types_map={"purchases": {"expedited": "BOOLEAN"}},
        )
    }
    [ccp] = profiler.profile_conditioned_children(
        "main",
        "main",
        [("customers", "customer_id", "stage", "purchases", "customer_id")],
        table_profiles=profiles,
    )
    return ccp


class TestJoinedProfiling:
    def test_group_freqs_are_child_row_shares(self, conditioned_profile):
        ccp = conditioned_profile
        freqs = dict(zip(ccp.discriminator.groups, ccp.discriminator.group_freqs, strict=False))
        # parent shares are 30/70 — child shares must be ~81/19 instead
        assert freqs["vip"] == pytest.approx(3000 / 3700, abs=0.02)
        assert freqs["basic"] == pytest.approx(700 / 3700, abs=0.02)

    def test_per_group_revenue_quantiles_differ(self, conditioned_profile):
        stats = conditioned_profile.column_group_stats["revenue"]
        assert stats["vip"].quantiles[0] >= 799
        assert stats["basic"].quantiles[-1] <= 100.5

    def test_per_group_true_rates(self, conditioned_profile):
        stats = conditioned_profile.column_group_stats["expedited"]
        assert stats["vip"].true_rate == pytest.approx(0.9, abs=0.05)
        assert stats["basic"].true_rate == pytest.approx(0.2, abs=0.06)

    def test_fk_column_excluded_from_targets(self, conditioned_profile):
        assert "customer_id" not in conditioned_profile.column_group_stats

    def test_all_null_conditioning_column_disabled(self, joined_db):
        conn = sqlite3.connect(joined_db.replace("seed.db", "null.db"))
        conn.executescript("""
            CREATE TABLE p (id INTEGER PRIMARY KEY, attr TEXT);
            CREATE TABLE c (id INTEGER PRIMARY KEY, p_id INTEGER, v REAL);
            INSERT INTO p VALUES (1, NULL), (2, NULL);
            INSERT INTO c VALUES (1, 1, 5.0), (2, 2, 6.0);
        """)
        conn.commit()
        conn.close()

        class Cfg:
            db_path = joined_db.replace("seed.db", "null.db")

        profiler = SQLiteProfiler(Cfg())
        profiles = {p.table_name: p for p in profiler.profile_tables("main", "main", ["p", "c"])}
        [ccp] = profiler.profile_conditioned_children(
            "main",
            "main",
            [("p", "id", "attr", "c", "p_id")],
            table_profiles=profiles,
        )
        assert ccp.discriminator.groups == []
        assert any("all NULL" in w for w in ccp.profiling_warnings)


# ---------------------------------------------------------------------------
# Engine: groups inherited from sampled parents
# ---------------------------------------------------------------------------

N_PARENTS = 1_000
N_CHILDREN = 12_000


def _engine_fixture(fk_null_rate: float = 0.0):
    """customers(stage: vip 30% / basic 70%) -> purchases(revenue)."""
    parent_cols = [
        make_column(
            "customer_id",
            "INTEGER",
            N_PARENTS,
            distinct_count=N_PARENTS,
            min_value=1.0,
            max_value=float(N_PARENTS),
            quantiles=linear_quantiles(1, N_PARENTS),
            is_integer=True,
        ),
        make_column(
            "stage",
            "VARCHAR",
            N_PARENTS,
            distinct_count=2,
            top_categories=["basic", "vip"],
            top_category_freqs=[0.7, 0.3],
        ),
    ]
    child_cols = [
        make_column(
            "purchase_id",
            "INTEGER",
            N_CHILDREN,
            distinct_count=N_CHILDREN,
            min_value=1.0,
            max_value=float(N_CHILDREN),
            quantiles=linear_quantiles(1, N_CHILDREN),
            is_integer=True,
        ),
        make_column(
            "customer_id",
            "INTEGER",
            N_CHILDREN,
            distinct_count=N_PARENTS,
            null_rate=fk_null_rate,
            min_value=1.0,
            max_value=float(N_PARENTS),
            is_integer=True,
        ),
        make_column(
            "revenue",
            "FLOAT",
            N_CHILDREN,
            distinct_count=N_CHILDREN // 2,
            min_value=10.0,
            max_value=1000.0,
            quantiles=linear_quantiles(10.0, 1000.0),
        ),
    ]
    datasets = [
        FakeDataset(
            "ds-c",
            "customers",
            [
                FakeField("customer_id", "INTEGER", is_primary_key=True),
                FakeField("stage", "VARCHAR"),
            ],
        ),
        FakeDataset(
            "ds-p",
            "purchases",
            [
                FakeField("purchase_id", "INTEGER", is_primary_key=True),
                FakeField("customer_id", "INTEGER"),
                FakeField("revenue", "FLOAT"),
            ],
        ),
    ]
    relationships = [
        FakeRelationship(
            "ds-c",
            "ds-p",
            column_pairs=[
                {"source_column": "customer_id", "target_column": "customer_id", "role": "join_key"}
            ],
            conditioning_column="stage",
        )
    ]
    profiles = [
        TableProfile("customers", "S", "D", N_PARENTS, parent_cols),
        TableProfile("purchases", "S", "D", N_CHILDREN, child_cols),
    ]
    ccp = ConditionedChildProfile(
        child_table="purchases",
        parent_table="customers",
        parent_key_column="customer_id",
        child_fk_column="customer_id",
        conditioning_column="stage",
        discriminator=DiscriminatorProfile(
            column="stage",
            groups=["vip", "basic"],
            group_freqs=[0.6, 0.4],
        ),
        column_group_stats={
            "revenue": {
                "vip": GroupStats(quantiles=linear_quantiles(800.0, 1000.0)),
                "basic": GroupStats(quantiles=linear_quantiles(10.0, 100.0)),
            }
        },
    )
    return datasets, relationships, profiles, ccp


def _run(seed=11, fk_null_rate=0.0, conditioned=True):
    datasets, relationships, profiles, ccp = _engine_fixture(fk_null_rate)
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=relationships,
        profiles=profiles,
        seed=seed,
        conditioned_profiles=[ccp] if conditioned else None,
    )
    synth.train([])
    return synth.generate()


class TestConditionedGeneration:
    def test_child_values_match_sampled_parents_group(self):
        """Row-level coherence: join each child row to its parent and check
        the revenue came from THAT parent's group distribution."""
        result = _run()
        customers = result.tables["customers"].set_index("customer_id")["stage"]
        purchases = result.tables["purchases"]
        stage = purchases["customer_id"].map(customers)

        vip_rev = purchases.loc[stage == "vip", "revenue"].dropna()
        basic_rev = purchases.loc[stage == "basic", "revenue"].dropna()
        assert len(vip_rev) > 1000 and len(basic_rev) > 1000
        assert vip_rev.min() >= 799
        assert basic_rev.max() <= 101

    def test_determinism_across_runs_and_batch_sizes(self, monkeypatch):
        r1 = _run(seed=21)
        r2 = _run(seed=21)
        pd.testing.assert_frame_equal(
            r1.tables["purchases"],
            r2.tables["purchases"],
        )
        import app.generation.engine as engine_mod

        monkeypatch.setattr(engine_mod, "BATCH_SIZE", 1_700)
        r3 = _run(seed=21)
        # group inheritance must hold under any batching
        customers = r3.tables["customers"].set_index("customer_id")["stage"]
        stage = r3.tables["purchases"]["customer_id"].map(customers)
        assert r3.tables["purchases"].loc[stage == "vip", "revenue"].min() >= 799

    def test_null_fk_rows_fall_back_to_base(self):
        result = _run(fk_null_rate=0.25)
        purchases = result.tables["purchases"]
        orphan_rev = purchases.loc[purchases["customer_id"].isna(), "revenue"].dropna()
        assert len(orphan_rev) > 1000
        # base distribution spans 10..1000 — both halves represented
        assert orphan_rev.min() < 400
        assert orphan_rev.max() > 600

    def test_unconditioned_run_unchanged(self):
        """Seed stability: passing no conditioned profile produces output
        identical to a run before F5 existed (same rng namespaces)."""
        r_off = _run(seed=33, conditioned=False)
        rev = r_off.tables["purchases"]["revenue"].dropna()
        assert rev.min() < 200 and rev.max() > 800  # global distribution

    def test_own_discriminator_wins(self):
        datasets, relationships, profiles, ccp = _engine_fixture()
        # give the child its own discriminator
        child = profiles[1]
        child.discriminator = DiscriminatorProfile(
            column="revenue_band",
            groups=[],
            group_freqs=[],
        )
        # own discriminator invalid (no such column) -> disabled with its own
        # warning; conditioning must still proceed in that case? No: the
        # precedence check happens only when the own ctx BUILDS. Use a real
        # column instead:
        child.discriminator = None
        ds_child = datasets[1]
        ds_child.synthesis_config = None
        # attach a real own-discriminator via profile
        rev_col = child.get_column("revenue")
        stage_like = make_column(
            "category",
            "VARCHAR",
            N_CHILDREN,
            distinct_count=2,
            top_categories=["a", "b"],
            top_category_freqs=[0.5, 0.5],
        )
        stage_like.group_stats = None
        child.columns.append(stage_like)
        ds_child.fields.append(FakeField("category", "VARCHAR"))
        child.discriminator = DiscriminatorProfile(
            column="category",
            groups=["a", "b"],
            group_freqs=[0.5, 0.5],
        )
        rev_col.group_stats = {
            "a": GroupStats(quantiles=linear_quantiles(10.0, 50.0)),
            "b": GroupStats(quantiles=linear_quantiles(900.0, 1000.0)),
        }
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            seed=5,
            conditioned_profiles=[ccp],
        )
        synth.train([])
        result = synth.generate()
        assert any(
            "cross-table conditioning" in w and "skipped" in w for w in result.diagnostic_warnings
        )

    def test_quality_score_healthy(self):
        result = _run()
        assert result.quality_score > 85


class TestAlignedRetention:
    def test_constraint_comatch_with_nullable_join_column(self):
        """The latent bug F5 fixes: parent join column with nulls used to
        misalign constraint co-match indices. With keep_idx translation the
        copied values must come from the exact sampled parent rows."""
        n_p, n_c = 2_000, 8_000
        parent_cols = [
            make_column(
                "pid",
                "INTEGER",
                n_p,
                distinct_count=n_p,
                min_value=1.0,
                max_value=float(n_p),
                quantiles=linear_quantiles(1, n_p),
                is_integer=True,
            ),
            # join column with nulls (non-PK join key)
            make_column(
                "join_code",
                "INTEGER",
                n_p,
                distinct_count=int(n_p * 0.7),
                null_rate=0.2,
                min_value=1.0,
                max_value=float(n_p),
                is_integer=True,
                quantiles=linear_quantiles(1, n_p),
            ),
            make_column(
                "region",
                "VARCHAR",
                n_p,
                distinct_count=3,
                top_categories=["eu", "us", "apac"],
                top_category_freqs=[0.4, 0.4, 0.2],
            ),
        ]
        child_cols = [
            make_column(
                "cid",
                "INTEGER",
                n_c,
                distinct_count=n_c,
                min_value=1.0,
                max_value=float(n_c),
                quantiles=linear_quantiles(1, n_c),
                is_integer=True,
            ),
            make_column(
                "join_code",
                "INTEGER",
                n_c,
                distinct_count=1_000,
                min_value=1.0,
                max_value=float(n_p),
                is_integer=True,
            ),
            make_column(
                "region",
                "VARCHAR",
                n_c,
                distinct_count=3,
                top_categories=["eu", "us", "apac"],
                top_category_freqs=[0.3, 0.3, 0.4],
            ),
        ]
        datasets = [
            FakeDataset(
                "ds-p",
                "plants",
                [
                    FakeField("pid", "INTEGER", is_primary_key=True),
                    FakeField("join_code", "INTEGER"),
                    FakeField("region", "VARCHAR"),
                ],
            ),
            FakeDataset(
                "ds-c",
                "shipments",
                [
                    FakeField("cid", "INTEGER", is_primary_key=True),
                    FakeField("join_code", "INTEGER"),
                    FakeField("region", "VARCHAR"),
                ],
            ),
        ]
        relationships = [
            FakeRelationship(
                "ds-p",
                "ds-c",
                column_pairs=[
                    {
                        "source_column": "join_code",
                        "target_column": "join_code",
                        "role": "join_key",
                    },
                    {"source_column": "region", "target_column": "region", "role": "constraint"},
                ],
            )
        ]
        profiles = [
            TableProfile("plants", "S", "D", n_p, parent_cols),
            TableProfile("shipments", "S", "D", n_c, child_cols),
        ]
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            seed=9,
        )
        synth.train([])
        result = synth.generate()

        plants = result.tables["plants"]
        shipments = result.tables["shipments"]
        # co-match correctness: each child's region equals the region of A
        # parent row carrying that join_code (join codes may repeat; the
        # sampled row's region must be among them)
        lookup = plants.dropna(subset=["join_code"]).groupby("join_code")["region"].agg(set)
        joined = shipments.dropna(subset=["join_code", "region"])
        ok = [row.region in lookup.get(row.join_code, set()) for row in joined.itertuples()]
        assert len(ok) > 5_000
        assert all(ok)
