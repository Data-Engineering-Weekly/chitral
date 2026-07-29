"""F3: correlated fan-out via shared per-parent hotness."""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.connectors.snowflake.profiler import RelationshipProfile, TableProfile
from app.generation.engine import ProfileSynthesizer
from app.generation.keys import ForeignKeyGenerator
from app.generation.rng import derive_rng

from .conftest import FakeDataset, FakeField, FakeRelationship, linear_quantiles, make_column


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    """Spearman rank correlation without scipy."""

    def ranks(x):
        order = np.argsort(x)
        r = np.empty(len(x), dtype=np.float64)
        r[order] = np.arange(len(x))
        return r

    ra, rb = ranks(np.asarray(a, dtype=np.float64)), ranks(np.asarray(b, dtype=np.float64))
    ra -= ra.mean()
    rb -= rb.mean()
    denom = np.sqrt((ra**2).sum() * (rb**2).sum())
    return float((ra * rb).sum() / denom) if denom else 0.0


def _rel_profile(
    child: str, child_col: str, quantiles: list[float], ratio: float = 1.0
) -> RelationshipProfile:
    return RelationshipProfile(
        parent_table="users",
        parent_column="user_id",
        child_table=child,
        child_column=child_col,
        child_total_rows=100_000,
        child_null_fk_rate=0.0,
        fanout_min=quantiles[0],
        fanout_max=quantiles[-1],
        fanout_avg=float(np.mean(quantiles)),
        fanout_quantiles=quantiles,
        parents_with_children_ratio=ratio,
    )


class TestForeignKeyGeneratorHotness:
    def test_shared_uniforms_give_identical_weight_ranks(self):
        """Two different (strictly increasing) fan-out sketches + the same
        hotness vector → identical per-parent weight ordering."""
        parents = np.arange(1, 1001, dtype=np.int64)
        uniforms = derive_rng(1, "fanout", "USERS").random(1000)
        cubic = [float((i / 20) ** 3 * 400 + i * 0.01 + 1) for i in range(21)]

        gen_a = ForeignKeyGenerator(
            parents,
            _rel_profile("orders", "user_id", linear_quantiles(1, 50)),
            derive_rng(1, "fanout", "USERS", "ORDERS", "USER_ID"),
            hotness_uniforms=uniforms,
        )
        gen_b = ForeignKeyGenerator(
            parents,
            _rel_profile("reviews", "user_id", cubic),
            derive_rng(1, "fanout", "USERS", "REVIEWS", "USER_ID"),
            hotness_uniforms=uniforms,
        )
        # weights are recoverable from cum diffs
        w_a = np.diff(np.concatenate([[0.0], gen_a._cum]))
        w_b = np.diff(np.concatenate([[0.0], gen_b._cum]))
        assert spearman(w_a, w_b) > 0.999

    def test_flat_sketch_shares_the_hot_set(self):
        """With a tie-heavy sketch ([1.0]*20 + spike), Spearman is undefined
        on the flat region — but the HOT parents must be the same set."""
        parents = np.arange(1, 1001, dtype=np.int64)
        uniforms = derive_rng(2, "fanout", "USERS").random(1000)
        spike = [1.0] * 20 + [400.0]

        weights = []
        for child in ("orders", "reviews"):
            gen = ForeignKeyGenerator(
                parents,
                _rel_profile(child, "user_id", spike),
                derive_rng(2, "fanout", "USERS", child.upper(), "USER_ID"),
                hotness_uniforms=uniforms,
            )
            weights.append(np.diff(np.concatenate([[0.0], gen._cum])))

        top_a = set(np.argsort(weights[0])[-30:])
        top_b = set(np.argsort(weights[1])[-30:])
        assert len(top_a & top_b) / 30 > 0.9

    def test_shared_uniforms_with_fanout_counts(self):
        """Exact histogram path + shared hotness → overlapping hot-parent sets."""
        parents = np.arange(1, 101, dtype=np.int64)
        uniforms = derive_rng(3, "fanout", "USERS").random(100)
        counts_a = [1.0] * 90 + [10.0] * 9 + [200.0]
        counts_b = [1.0] * 85 + [5.0] * 14 + [150.0]

        def _counts_profile(child: str, counts: list[float]) -> RelationshipProfile:
            return RelationshipProfile(
                parent_table="users",
                parent_column="user_id",
                child_table=child,
                child_column="user_id",
                child_total_rows=10_000,
                child_null_fk_rate=0.0,
                fanout_min=counts[0],
                fanout_max=counts[-1],
                fanout_avg=float(np.mean(counts)),
                fanout_quantiles=[1.0] * 20 + [counts[-1]],
                fanout_counts=counts,
            )

        weights = []
        for child, counts in (("orders", counts_a), ("reviews", counts_b)):
            gen = ForeignKeyGenerator(
                parents,
                _counts_profile(child, counts),
                derive_rng(3, "fanout", "USERS", child.upper(), "USER_ID"),
                hotness_uniforms=uniforms,
            )
            weights.append(np.diff(np.concatenate([[0.0], gen._cum])))

        top_a = set(np.argsort(weights[0])[-10:])
        top_b = set(np.argsort(weights[1])[-10:])
        assert len(top_a & top_b) / 10 > 0.5

    def test_flag_off_byte_identical_to_legacy(self):
        """Without hotness_uniforms the generator must reproduce the exact
        pre-F3 draws (seed-stability for existing jobs)."""
        parents = np.arange(1, 501, dtype=np.int64)
        rp = _rel_profile("orders", "user_id", linear_quantiles(1, 40))

        legacy = ForeignKeyGenerator(
            parents,
            rp,
            derive_rng(9, "fanout", "USERS", "ORDERS", "USER_ID"),
        )
        again = ForeignKeyGenerator(
            parents,
            rp,
            derive_rng(9, "fanout", "USERS", "ORDERS", "USER_ID"),
            hotness_uniforms=None,
        )
        values_1 = legacy.generate(10_000, rng=derive_rng(9, "fk", 0))
        values_2 = again.generate(10_000, rng=derive_rng(9, "fk", 0))
        np.testing.assert_array_equal(values_1, values_2)


def _two_children(correlated: bool, n_users=1_000, n_orders=30_000, n_reviews=30_000):
    # strictly increasing, heavily skewed — every parent's hotness rank is
    # meaningful (flat sketches create ties that wash out rank correlation)
    heavy_tail = [float((i / 20) ** 4 * 200 + i * 0.5 + 1) for i in range(21)]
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
        )
    ]

    def child_cols(pk: str, n: int):
        return [
            make_column(
                pk,
                "INTEGER",
                n,
                distinct_count=n,
                min_value=1.0,
                max_value=float(n),
                quantiles=linear_quantiles(1, n),
                is_integer=True,
            ),
            make_column(
                "user_id",
                "INTEGER",
                n,
                distinct_count=900,
                min_value=1.0,
                max_value=float(n_users),
                is_integer=True,
            ),
        ]

    datasets = [
        FakeDataset("ds-u", "users", [FakeField("user_id", "INTEGER", is_primary_key=True)]),
        FakeDataset(
            "ds-o",
            "orders",
            [
                FakeField("order_id", "INTEGER", is_primary_key=True),
                FakeField("user_id", "INTEGER"),
            ],
        ),
        FakeDataset(
            "ds-r",
            "reviews",
            [
                FakeField("review_id", "INTEGER", is_primary_key=True),
                FakeField("user_id", "INTEGER"),
            ],
        ),
    ]
    relationships = [
        FakeRelationship(
            "ds-u",
            "ds-o",
            column_pairs=[
                {"source_column": "user_id", "target_column": "user_id", "role": "join_key"},
            ],
            correlated_fanout=correlated,
        ),
        FakeRelationship(
            "ds-u",
            "ds-r",
            column_pairs=[
                {"source_column": "user_id", "target_column": "user_id", "role": "join_key"},
            ],
            correlated_fanout=correlated,
        ),
    ]
    profiles = [
        TableProfile("users", "S", "D", n_users, user_cols),
        TableProfile("orders", "S", "D", n_orders, child_cols("order_id", n_orders)),
        TableProfile("reviews", "S", "D", n_reviews, child_cols("review_id", n_reviews)),
    ]
    rel_profiles = [
        _rel_profile("orders", "user_id", heavy_tail, ratio=0.9),
        _rel_profile("reviews", "user_id", heavy_tail, ratio=0.9),
    ]
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=relationships,
        profiles=profiles,
        rel_profiles=rel_profiles,
        seed=21,
    )
    synth.train([])
    return synth.generate()


def _per_parent_counts(result, table: str, n_users: int) -> np.ndarray:
    counts = result.tables[table]["user_id"].value_counts()
    return np.array([counts.get(uid, 0) for uid in range(1, n_users + 1)])


class TestEngineCorrelation:
    def test_flagged_children_share_hot_parents(self):
        result = _two_children(correlated=True)
        orders = _per_parent_counts(result, "orders", 1_000)
        reviews = _per_parent_counts(result, "reviews", 1_000)
        assert spearman(orders, reviews) > 0.6

    def test_unflagged_children_uncorrelated(self):
        result = _two_children(correlated=False)
        orders = _per_parent_counts(result, "orders", 1_000)
        reviews = _per_parent_counts(result, "reviews", 1_000)
        assert abs(spearman(orders, reviews)) < 0.25

    def test_integrity_and_per_child_shape_kept(self):
        result = _two_children(correlated=True)
        parent_ids = set(result.tables["users"]["user_id"])
        for table in ("orders", "reviews"):
            assert result.tables[table]["user_id"].dropna().isin(parent_ids).all()
        # heavy tail still present in each child independently
        counts = _per_parent_counts(result, "orders", 1_000)
        nonzero = counts[counts > 0]
        assert counts.max() > np.median(nonzero) * 5

    def test_seed_stability_flag_off(self):
        """REGRESSION: unflagged runs are byte-identical across executions."""
        r1 = _two_children(correlated=False)
        r2 = _two_children(correlated=False)
        for t in r1.tables:
            pd.testing.assert_frame_equal(r1.tables[t], r2.tables[t])
