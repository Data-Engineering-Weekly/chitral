"""PK uniqueness and FK fan-out fidelity."""

from __future__ import annotations

import re

import numpy as np
import pytest

from app.connectors.snowflake.profiler import RelationshipProfile
from app.generation.keys import (
    ForeignKeyGenerator,
    PatternPkGenerator,
    SequentialPkGenerator,
    UuidPkGenerator,
    _fanout_weights,
    build_pk_generator,
)
from app.generation.rng import derive_rng

from .conftest import linear_quantiles, make_column


class TestPrimaryKeys:
    def test_sequential_unique_across_batches(self):
        gen = SequentialPkGenerator(start=100)
        parts = [
            gen.generate(10_000, rng=derive_rng(1, b), batch_start=b * 10_000) for b in range(5)
        ]
        values = np.concatenate(parts)
        assert len(np.unique(values)) == 50_000
        assert values.min() == 100
        assert values.max() == 100 + 50_000 - 1

    def test_uuid_unique_and_shaped(self):
        gen = UuidPkGenerator()
        values = np.concatenate([gen.generate(20_000, rng=derive_rng(1, "u", b)) for b in range(3)])
        assert len(set(values)) == 60_000
        pat = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
        assert pat.match(values[0])

    def test_pattern_pk_unique(self):
        profile = make_column(
            "sku",
            "VARCHAR",
            total_rows=30_000,
            distinct_count=30_000,
            min_length=8,
            max_length=12,
            avg_length=10.0,
        )
        gen = PatternPkGenerator(profile)
        values = np.concatenate(
            [
                gen.generate(15_000, rng=derive_rng(1, "p", b), batch_start=b * 15_000)
                for b in range(2)
            ]
        )
        assert len(set(values)) == 30_000

    def test_factory_uses_pk_strategy(self):
        seq_profile = make_column(
            "id",
            "INTEGER",
            total_rows=1000,
            distinct_count=1000,
            min_value=1.0,
            max_value=1000.0,
            is_integer=True,
        )
        assert seq_profile.pk_strategy == "sequential"
        assert isinstance(build_pk_generator(seq_profile), SequentialPkGenerator)

        uuid_profile = make_column(
            "id",
            "VARCHAR",
            total_rows=1000,
            distinct_count=1000,
            pattern_class="uuid",
        )
        assert isinstance(build_pk_generator(uuid_profile), UuidPkGenerator)


class TestForeignKeys:
    def _rel_profile(self, **overrides) -> RelationshipProfile:
        base = dict(
            parent_table="users",
            parent_column="user_id",
            child_table="orders",
            child_column="user_id",
            child_total_rows=100_000,
            child_null_fk_rate=0.0,
            fanout_min=1.0,
            fanout_max=100.0,
            fanout_avg=10.0,
            fanout_quantiles=linear_quantiles(1.0, 100.0),
            parents_with_children_ratio=1.0,
        )
        base.update(overrides)
        return RelationshipProfile(**base)

    def test_referential_integrity_total(self):
        parent_keys = np.arange(1, 5001, dtype=np.int64)
        gen = ForeignKeyGenerator(
            parent_keys,
            self._rel_profile(),
            derive_rng(1, "fanout"),
        )
        values = gen.generate(100_000, rng=derive_rng(1, "fk", 0))
        assert np.isin(values, parent_keys).all()

    def test_childless_parent_ratio(self):
        parent_keys = np.arange(1, 2001, dtype=np.int64)
        gen = ForeignKeyGenerator(
            parent_keys,
            self._rel_profile(parents_with_children_ratio=0.5),
            derive_rng(1, "fanout"),
        )
        values = gen.generate(200_000, rng=derive_rng(1, "fk", 0))
        referenced = len(np.unique(values))
        assert referenced == pytest.approx(1000, rel=0.05)

    def test_fanout_skew_preserved(self):
        """Heavy-tailed fan-out → top parent gets far more children than median."""
        parent_keys = np.arange(1, 1001, dtype=np.int64)
        gen = ForeignKeyGenerator(
            parent_keys,
            self._rel_profile(fanout_quantiles=[1.0] * 20 + [500.0]),  # p95 jump
            derive_rng(1, "fanout"),
        )
        values = gen.generate(100_000, rng=derive_rng(1, "fk", 0))
        counts = np.bincount(values)[1:]
        assert counts.max() > np.median(counts[counts > 0]) * 20

    def test_fanout_skew_small_cardinality(self):
        """Low parent count + exact histogram preserves heavy-tail skew."""
        parent_keys = np.arange(1, 21, dtype=np.int64)
        fanout_counts = [1.0] * 15 + [2.0] * 3 + [80.0]
        gen = ForeignKeyGenerator(
            parent_keys,
            self._rel_profile(
                fanout_counts=fanout_counts,
                fanout_quantiles=[1.0] * 20 + [80.0],
                parents_with_children_ratio=1.0,
            ),
            derive_rng(42, "fanout", "USERS", "ORDERS", "USER_ID"),
        )
        values = gen.generate(
            100,
            rng=derive_rng(42, "col", "ORDERS", "USER_ID", 0),
        )
        counts = np.bincount(values, minlength=21)[1:]
        top_share = counts.max() / len(values)
        assert top_share >= 0.60

    def test_uniform_fallback_without_rel_profile(self):
        parent_keys = np.arange(1, 101, dtype=np.int64)
        gen = ForeignKeyGenerator(parent_keys, None, derive_rng(1, "fanout"))
        values = gen.generate(100_000, rng=derive_rng(1, "fk", 0))
        counts = np.bincount(values)[1:]
        assert counts.min() > 700  # ~1000 expected per parent
        assert counts.max() < 1300

    def test_last_indices_track_sampled_parents(self):
        parent_keys = np.array([10, 20, 30], dtype=np.int64)
        gen = ForeignKeyGenerator(parent_keys, None, derive_rng(1, "fanout"))
        values = gen.generate(1000, rng=derive_rng(1, "fk", 0))
        np.testing.assert_array_equal(parent_keys[gen.last_indices], values)


class TestFanoutWeights:
    def test_empty_profile_returns_uniform(self):
        uniforms = np.array([0.1, 0.5, 0.9])
        np.testing.assert_array_equal(
            _fanout_weights(None, uniforms),
            np.ones(3),
        )

    def test_quantiles_only_uses_interp(self):
        rp = RelationshipProfile(
            parent_table="u",
            parent_column="id",
            child_table="o",
            child_column="uid",
            child_total_rows=100,
            child_null_fk_rate=0.0,
            fanout_min=1.0,
            fanout_max=10.0,
            fanout_avg=5.0,
            fanout_quantiles=linear_quantiles(1.0, 10.0),
        )
        uniforms = np.array([0.0, 0.5, 1.0])
        weights = _fanout_weights(rp, uniforms)
        assert weights[0] == pytest.approx(1.0)
        assert weights[-1] == pytest.approx(10.0)

    def test_counts_use_empirical_quantile(self):
        rp = RelationshipProfile(
            parent_table="u",
            parent_column="id",
            child_table="o",
            child_column="uid",
            child_total_rows=100,
            child_null_fk_rate=0.0,
            fanout_min=1.0,
            fanout_max=80.0,
            fanout_avg=5.0,
            fanout_counts=[1.0] * 15 + [2.0] * 3 + [80.0],
        )
        # Rank-based: highest uniform among many parents → tail weight
        rng = derive_rng(7, "fanout")
        uniforms = rng.random(20)
        weights = _fanout_weights(rp, uniforms)
        top_idx = int(np.argmax(uniforms))
        assert weights[top_idx] > 10.0
        assert weights[top_idx] > weights.min()
