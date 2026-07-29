"""Statistical assertions on column generators (100k samples)."""

from __future__ import annotations

import re

import numpy as np
import pytest

from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.generation.column_generators import (
    BooleanGenerator,
    CategoricalGenerator,
    DatetimeGenerator,
    NumericQuantileGenerator,
    StratifiedUniqueNumericGenerator,
    StringPatternGenerator,
    build_value_generator,
)
from app.generation.rng import derive_rng

from .conftest import linear_quantiles, make_column

N = 100_000


@pytest.fixture
def rng():
    return derive_rng(1, "test")


class TestNumericQuantile:
    def test_quantiles_within_tolerance(self, rng):
        quantiles = linear_quantiles(0.0, 1000.0)
        gen = NumericQuantileGenerator(quantiles, is_integer=False)
        values = gen.generate(N, rng=rng)
        gen_q = np.quantile(values, PERCENTILE_GRID)
        # uniform-grid inverse CDF → generated quantiles track input within 2%
        np.testing.assert_allclose(gen_q, quantiles, atol=1000 * 0.02)
        assert values.min() >= 0.0
        assert values.max() <= 1000.0

    def test_integer_output(self, rng):
        gen = NumericQuantileGenerator(linear_quantiles(1, 100), is_integer=True)
        values = gen.generate(N, rng=rng)
        assert values.dtype == np.int64
        assert values.min() >= 1
        assert values.max() <= 100

    def test_skewed_distribution_preserved(self, rng):
        # heavy right skew: p95 jump
        quantiles = [float(i) for i in range(20)] + [10_000.0]
        gen = NumericQuantileGenerator(quantiles, is_integer=False)
        values = gen.generate(N, rng=rng)
        assert np.median(values) < 15
        assert values.max() > 1_000


class TestDatetime:
    def test_timestamp_format_and_range(self, rng):
        gen = DatetimeGenerator(
            linear_quantiles(1672531200.0, 1704067200.0),
            "TIMESTAMP",
        )
        values = gen.generate(1000, rng=rng)
        assert all(re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", v) for v in values)
        assert all("2023-01-01" <= v <= "2024-01-01 00:00:00" for v in values)

    def test_date_format(self, rng):
        gen = DatetimeGenerator(
            linear_quantiles(1672531200.0, 1704067200.0),
            "DATE",
        )
        values = gen.generate(1000, rng=rng)
        assert all(re.match(r"^\d{4}-\d{2}-\d{2}$", v) for v in values)


class TestBooleanAndCategorical:
    def test_true_rate(self, rng):
        values = BooleanGenerator(0.7).generate(N, rng=rng)
        assert values.mean() == pytest.approx(0.7, abs=0.01)

    def test_categorical_frequencies(self, rng):
        gen = CategoricalGenerator(
            top_values=["a", "b", "c"],
            top_freqs=[0.5, 0.3, 0.2],
            distinct_count=3,
            tail_generator=None,
            pool_rng=derive_rng(1, "pool"),
        )
        values = gen.generate(N, rng=rng)
        freqs = {v: np.mean(values == v) for v in ("a", "b", "c")}
        assert freqs["a"] == pytest.approx(0.5, abs=0.01)
        assert freqs["b"] == pytest.approx(0.3, abs=0.01)
        assert freqs["c"] == pytest.approx(0.2, abs=0.01)

    def test_categorical_tail_synthesis(self, rng):
        """Residual mass beyond top-N goes to synthesized tail values."""
        tail_gen = StringPatternGenerator(None, 5, 10, 7.0)
        gen = CategoricalGenerator(
            top_values=["x", "y"],
            top_freqs=[0.4, 0.3],  # 30% residual mass
            distinct_count=500,
            tail_generator=tail_gen,
            pool_rng=derive_rng(1, "pool"),
        )
        values = gen.generate(N, rng=rng)
        tail_share = np.mean(~np.isin(values.astype(str), ["x", "y"]))
        assert tail_share == pytest.approx(0.3, abs=0.01)
        # tail pool bounded by distinct_count
        assert len(np.unique(values.astype(str))) <= 500

    def test_factory_free_text_categorical_uses_known_value_tail(self, rng):
        """No pattern_class + incomplete freqs → residual stays in the
        profiled name pool (never alphanumeric gibberish)."""
        names = [f"Name{i}" for i in range(50)]
        # Only first 10 carry explicit mass; rest of distinct_count is residual.
        profile = make_column(
            "full_name",
            "VARCHAR",
            total_rows=5_000,
            distinct_count=50,
            top_categories=names,
            top_category_freqs=[0.01] * 10,  # 10% head, 90% residual
            min_length=5,
            max_length=12,
            avg_length=8.0,
        )
        assert profile.pattern_class is None
        assert profile.uniqueness is None
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        values = gen.generate(5_000, rng=rng, batch_start=0)
        assert set(values).issubset(set(names))
        # Head names still appear; residual draws from the same pool.
        assert "Name0" in set(values)

    def test_factory_pattern_categorical_keeps_pattern_tail(self, rng):
        """Recognized pattern_class still synthesizes a pattern-shaped tail."""
        profile = make_column(
            "sku",
            "VARCHAR",
            total_rows=1_000,
            distinct_count=100,
            pattern_class="digits",
            top_categories=["10001", "10002"],
            top_category_freqs=[0.2, 0.2],
            min_length=5,
            max_length=5,
            avg_length=5.0,
        )
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        values = gen.generate(2_000, rng=rng, batch_start=0)
        # Residual values are digit strings, not drawn only from top-2.
        tail = [v for v in values if v not in ("10001", "10002")]
        assert len(tail) > 0
        assert all(isinstance(v, str) and v.isdigit() for v in tail)

    def test_factory_full_categorical_pool_no_gibberish(self, rng):
        """When the profiler supplies the full distinct set with freqs
        summing to ~1, every draw is a real profiled value."""
        names = [f"Person {i}" for i in range(224)]
        freqs = [1.0 / 224] * 224
        profile = make_column(
            "full_name",
            "VARCHAR",
            total_rows=5_000,
            distinct_count=224,
            top_categories=names,
            top_category_freqs=freqs,
            min_length=7,
            max_length=14,
            avg_length=10.5,
        )
        gen = build_value_generator(profile, derive_rng(42, "pool"))
        values = gen.generate(2_000, rng=rng, batch_start=0)
        assert set(values).issubset(set(names))
        assert not any(re.fullmatch(r"[a-z0-9]{5,}", v) for v in values)


class TestStringPatterns:
    def test_uuid_shape(self, rng):
        gen = StringPatternGenerator("uuid", 36, 36, 36.0)
        values = gen.generate(1000, rng=rng)
        pat = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
        assert all(pat.match(v) for v in values)

    def test_email_shape(self, rng):
        values = StringPatternGenerator("email", 10, 30, 18.0).generate(1000, rng=rng)
        assert all("@" in v and "." in v.split("@")[1] for v in values)

    def test_digits_and_lengths(self, rng):
        gen = StringPatternGenerator("digits", 5, 9, 7.0)
        values = gen.generate(5000, rng=rng)
        assert all(v.isdigit() for v in values)
        lengths = np.array([len(v) for v in values])
        assert lengths.min() >= 5
        assert lengths.max() <= 9
        assert lengths.mean() == pytest.approx(7.0, abs=0.5)

    def test_fallback_alnum_lengths(self, rng):
        gen = StringPatternGenerator(None, 3, 15, 9.0)
        values = gen.generate(5000, rng=rng)
        lengths = np.array([len(v) for v in values])
        assert lengths.min() >= 3
        assert lengths.max() <= 15


class TestUniqueByConstruction:
    def test_stratified_unique_floats(self):
        gen = StratifiedUniqueNumericGenerator(
            linear_quantiles(0.0, 1000.0),
            total_rows=50_000,
        )
        parts = []
        for batch_idx, start in enumerate(range(0, 50_000, 10_000)):
            rng = derive_rng(1, "col", "T", "C", batch_idx)
            parts.append(gen.generate(10_000, rng=rng, batch_start=start))
        values = np.concatenate(parts)
        assert len(np.unique(values)) == len(values)
        # distribution shape preserved
        gen_q = np.quantile(values, PERCENTILE_GRID)
        np.testing.assert_allclose(
            gen_q,
            linear_quantiles(0.0, 1000.0),
            atol=1000 * 0.02,
        )

    def test_small_unique_pool_keeps_real_values(self):
        """Tiny fully-profiled unique dimension columns (e.g. 8 channel
        names) emit a permutation of the REAL values, not alnum noise."""
        names = [
            "Paid Search",
            "Paid Social",
            "Display",
            "Email",
            "Organic Social",
            "Affiliate",
            "Content / SEO",
            "Retargeting",
        ]
        profile = make_column(
            "channel_name",
            "VARCHAR",
            total_rows=8,
            distinct_count=8,
            top_categories=list(names),
            top_category_freqs=[1 / 8] * 8,
        )
        assert profile.uniqueness == "statistical"
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        values = gen.generate(8, rng=derive_rng(1, "c", 0), batch_start=0)
        assert sorted(values) == sorted(names)
        # beyond the pool: still unique, derived from real values
        extra = gen.generate(4, rng=derive_rng(1, "c", 1), batch_start=8)
        assert len(set(values) | set(extra)) == 12

    def test_unique_string_column_via_factory(self):
        profile = make_column(
            "code",
            "VARCHAR",
            total_rows=20_000,
            distinct_count=20_000,
            min_length=8,
            max_length=12,
            avg_length=10.0,
        )
        assert profile.uniqueness == "statistical"
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        a = gen.generate(10_000, rng=derive_rng(1, "c", 0), batch_start=0)
        b = gen.generate(10_000, rng=derive_rng(1, "c", 1), batch_start=10_000)
        combined = np.concatenate([a, b])
        assert len(set(combined)) == 20_000


class TestFactory:
    def test_null_free_generators(self, rng):
        """Generators never emit nulls — null injection is the engine's job."""
        profile = make_column(
            "amount",
            "FLOAT",
            null_rate=0.5,
            quantiles=linear_quantiles(0, 100),
        )
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        values = gen.generate(1000, rng=rng)
        assert not np.isnan(values.astype(np.float64)).any()

    def test_boolean_routing(self, rng):
        profile = make_column("flag", "BOOLEAN", true_rate=0.25, distinct_count=2)
        gen = build_value_generator(profile, derive_rng(1, "pool"))
        assert gen.generate(N, rng=rng).mean() == pytest.approx(0.25, abs=0.01)
