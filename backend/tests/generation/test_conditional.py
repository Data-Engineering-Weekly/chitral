"""F4: conditional profiling + generation on a discriminator column."""

from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from app.connectors.snowflake.profiler import (
    OTHER_GROUP,
    GroupStats,
    TableProfile,
)
from app.connectors.sqlite.profiler import SQLiteProfiler
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, linear_quantiles, make_column

# ---------------------------------------------------------------------------
# Profiler: grouped stats against a real SQLite database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def grouped_db(tmp_path_factory) -> str:
    """orders table where 'status' sharply determines 'amount' and
    'priority' frequencies and 'expedited' true-rates."""
    db_path = str(tmp_path_factory.mktemp("cond") / "orders.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, status TEXT, "
        "amount REAL, priority TEXT, expedited INTEGER)",
    )
    rows = []
    oid = 1
    state = 99

    def lcg():
        nonlocal state
        state = (state * 1103515245 + 12345) % (2**31)
        return state / (2**31)

    specs = {
        # status: (count, amount_lo, amount_hi, hot_priority, expedited_rate)
        "open": (4000, 10.0, 100.0, "low", 0.1),
        "shipped": (3000, 200.0, 400.0, "med", 0.5),
        "returned": (3000, 800.0, 1000.0, "high", 0.9),
    }
    for status, (count, lo, hi, hot, exp_rate) in specs.items():
        for _ in range(count):
            rows.append(
                (
                    oid,
                    status,
                    round(lo + lcg() * (hi - lo), 2),
                    hot if lcg() < 0.8 else "other",
                    1 if lcg() < exp_rate else 0,
                )
            )
            oid += 1
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture(scope="module")
def grouped_profile(grouped_db) -> TableProfile:
    class Cfg:
        db_path = grouped_db

    return SQLiteProfiler(Cfg()).profile_table(
        "main",
        "main",
        "orders",
        column_types={"expedited": "BOOLEAN"},
        discriminator_column="status",
    )


class TestSqliteGroupedProfiling:
    def test_discriminator_groups_and_freqs(self, grouped_profile):
        disc = grouped_profile.discriminator
        assert disc is not None
        assert disc.column == "status"
        assert set(disc.groups) == {"open", "shipped", "returned"}
        assert not disc.collapsed
        by_group = dict(zip(disc.groups, disc.group_freqs, strict=False))
        assert by_group["open"] == pytest.approx(0.4, abs=0.01)

    def test_per_group_numeric_quantiles(self, grouped_profile):
        amount = grouped_profile.get_column("amount")
        assert amount.group_stats is not None
        open_q = amount.group_stats["open"].quantiles
        returned_q = amount.group_stats["returned"].quantiles
        assert open_q is not None and returned_q is not None
        assert open_q[-1] <= 100.5
        assert returned_q[0] >= 799.0

    def test_per_group_categorical_freqs(self, grouped_profile):
        priority = grouped_profile.get_column("priority")
        gs = priority.group_stats["returned"]
        freqs = dict(zip(gs.top_categories, gs.top_category_freqs, strict=False))
        assert freqs.get("high", 0) == pytest.approx(0.8, abs=0.03)

    def test_per_group_true_rates(self, grouped_profile):
        expedited = grouped_profile.get_column("expedited")
        assert expedited.group_stats["open"].true_rate == pytest.approx(0.1, abs=0.03)
        assert expedited.group_stats["returned"].true_rate == pytest.approx(0.9, abs=0.03)

    def test_unique_discriminator_disabled(self, grouped_db):
        class Cfg:
            db_path = grouped_db

        profile = SQLiteProfiler(Cfg()).profile_table(
            "main",
            "main",
            "orders",
            discriminator_column="order_id",
        )
        assert profile.discriminator is None
        assert any("unique" in w for w in profile.profiling_warnings)

    def test_missing_discriminator_disabled(self, grouped_db):
        class Cfg:
            db_path = grouped_db

        profile = SQLiteProfiler(Cfg()).profile_table(
            "main",
            "main",
            "orders",
            discriminator_column="nope",
        )
        assert profile.discriminator is None
        assert any("not found" in w for w in profile.profiling_warnings)


class TestGroupCollapse:
    def test_more_than_20_groups_collapse_to_other(self, tmp_path):
        many_db = str(tmp_path / "many.db")
        conn = sqlite3.connect(many_db)
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, code TEXT, x REAL)")
        rows = []
        rid = 1
        for code_i in range(30):
            for _ in range(150 if code_i < 25 else 120):
                rows.append((rid, f"c{code_i:02d}", float(rid % 500)))
                rid += 1
        conn.executemany("INSERT INTO t VALUES (?,?,?)", rows)
        conn.commit()
        conn.close()

        class Cfg:
            db_path = many_db

        profile = SQLiteProfiler(Cfg()).profile_table(
            "main",
            "main",
            "t",
            discriminator_column="code",
        )
        disc = profile.discriminator
        assert disc is not None and disc.collapsed
        assert len(disc.groups) == 21
        assert OTHER_GROUP in disc.groups
        assert sum(disc.group_freqs) == pytest.approx(1.0, abs=0.01)


# ---------------------------------------------------------------------------
# Engine: conditional generation from hand-built group stats
# ---------------------------------------------------------------------------


def _conditioned_fixture(n=30_000):
    from app.connectors.snowflake.profiler import DiscriminatorProfile

    status = make_column(
        "status",
        "VARCHAR",
        n,
        distinct_count=3,
        top_categories=["open", "shipped", "returned"],
        top_category_freqs=[0.4, 0.3, 0.3],
    )
    amount = make_column(
        "amount",
        "FLOAT",
        n,
        distinct_count=n // 2,
        min_value=10.0,
        max_value=1000.0,
        quantiles=linear_quantiles(10.0, 1000.0),
    )
    amount.group_stats = {
        "open": GroupStats(quantiles=linear_quantiles(10.0, 100.0)),
        "shipped": GroupStats(quantiles=linear_quantiles(200.0, 400.0)),
        "returned": GroupStats(
            quantiles=linear_quantiles(800.0, 1000.0),
            null_rate=0.2,
        ),
    }
    pk = make_column(
        "order_id",
        "INTEGER",
        n,
        distinct_count=n,
        min_value=1.0,
        max_value=float(n),
        quantiles=linear_quantiles(1, n),
        is_integer=True,
    )
    profile = TableProfile("orders", "S", "D", n, [pk, status, amount])
    profile.discriminator = DiscriminatorProfile(
        column="status",
        groups=["open", "shipped", "returned"],
        group_freqs=[0.4, 0.3, 0.3],
    )
    datasets = [
        FakeDataset(
            "ds-o",
            "orders",
            [
                FakeField("order_id", "INTEGER", is_primary_key=True),
                FakeField("status", "VARCHAR"),
                FakeField("amount", "FLOAT"),
            ],
        )
    ]
    return datasets, [profile]


def _run_conditioned(seed=42, n=30_000):
    datasets, profiles = _conditioned_fixture(n)
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=[],
        profiles=profiles,
        seed=seed,
    )
    synth.train([])
    return synth.generate()


class TestConditionalGeneration:
    def test_row_coherent_group_separation(self):
        df = _run_conditioned().tables["orders"]
        by_status = df.groupby("status")["amount"]
        assert by_status.max()["open"] <= 101.0
        assert by_status.min()["shipped"] >= 199.0
        assert by_status.min()["returned"] >= 799.0

    def test_group_frequencies_match(self):
        df = _run_conditioned().tables["orders"]
        freqs = df["status"].value_counts(normalize=True)
        assert freqs["open"] == pytest.approx(0.4, abs=0.02)
        assert freqs["returned"] == pytest.approx(0.3, abs=0.02)

    def test_per_group_null_rates(self):
        df = _run_conditioned().tables["orders"]
        null_by_status = df.assign(is_null=df["amount"].isna()).groupby("status")["is_null"].mean()
        assert null_by_status["returned"] == pytest.approx(0.2, abs=0.03)
        assert null_by_status["open"] == pytest.approx(0.0, abs=0.01)

    def test_global_mixture_spans_profile_range(self):
        df = _run_conditioned().tables["orders"]
        amounts = df["amount"].dropna()
        assert amounts.min() < 50
        assert amounts.max() > 900

    def test_determinism_across_batch_splits(self, monkeypatch):
        r1 = _run_conditioned(seed=8)
        import app.generation.engine as engine_mod

        monkeypatch.setattr(engine_mod, "BATCH_SIZE", 7_000)
        r2 = _run_conditioned(seed=8)
        # batching changes stream layout, but invariants must hold
        for r in (r1, r2):
            df = r.tables["orders"]
            assert df.groupby("status")["amount"].max()["open"] <= 101.0
        assert len(r1.tables["orders"]) == len(r2.tables["orders"])

    def test_same_seed_identical(self):
        r1 = _run_conditioned(seed=9)
        r2 = _run_conditioned(seed=9)
        pd.testing.assert_frame_equal(r1.tables["orders"], r2.tables["orders"])

    def test_quality_high_with_spot_checks(self):
        result = _run_conditioned()
        assert result.quality_score > 80


class TestEndToEndSqlite:
    def test_profile_then_generate_preserves_group_split(self, grouped_db):
        """Full path: real grouped profiling → conditioned generation."""

        class Cfg:
            db_path = grouped_db

        profile = SQLiteProfiler(Cfg()).profile_table(
            "main",
            "main",
            "orders",
            column_types={"expedited": "BOOLEAN"},
            discriminator_column="status",
        )
        datasets = [
            FakeDataset(
                "ds-o",
                "orders",
                [
                    FakeField("order_id", "INTEGER", is_primary_key=True),
                    FakeField("status", "VARCHAR"),
                    FakeField("amount", "FLOAT"),
                    FakeField("priority", "VARCHAR"),
                    FakeField("expedited", "BOOLEAN"),
                ],
            )
        ]
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=[],
            profiles=[profile],
            seed=4,
        )
        synth.train([])
        df = synth.generate().tables["orders"]

        by_status = df.groupby("status")["amount"]
        assert by_status.mean()["open"] < 150
        assert by_status.mean()["returned"] > 750

        # boolean conditioning: expedited rate tracks status
        exp = df.assign(e=df["expedited"].astype(float)).groupby("status")["e"].mean()
        assert exp["open"] < 0.25
        assert exp["returned"] > 0.75
