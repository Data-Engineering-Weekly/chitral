"""F2: composite unique keys — exact by construction (mixed-radix)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.connectors.base import ConnectorError
from app.connectors.snowflake.profiler import PERCENTILE_GRID, TableProfile
from app.generation import quality
from app.generation.composite import CompositeUniqueGenerator
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, FakeRelationship, linear_quantiles, make_column


def _profiles_for(cols: dict) -> dict:
    return cols


class TestCompositeUniqueGenerator:
    def _gen(self, total_rows: int, regions: int = 4, codes: int = 5000):
        profiles = {
            "region": make_column(
                "region",
                "VARCHAR",
                total_rows,
                distinct_count=regions,
                top_categories=[f"r{i}" for i in range(regions)],
                top_category_freqs=[1 / regions] * regions,
            ),
            "code": make_column(
                "code",
                "INTEGER",
                total_rows,
                distinct_count=codes,
                min_value=1.0,
                max_value=float(codes * 2),
                quantiles=linear_quantiles(1, codes * 2),
                is_integer=True,
            ),
        }
        # avoid columns registering as statistically unique
        profiles["region"].uniqueness = None
        profiles["code"].uniqueness = None
        return CompositeUniqueGenerator(
            table="T",
            group_idx=0,
            columns=["region", "code"],
            profiles=profiles,
            total_rows=total_rows,
            seed=7,
        )

    def test_exact_uniqueness_across_batches(self):
        gen = self._gen(total_rows=18_000)
        tuples = set()
        for start in range(0, 18_000, 5_000):
            n = min(5_000, 18_000 - start)
            out = gen.generate(n, batch_start=start)
            tuples.update(zip(out["region"], out["code"], strict=False))
        assert len(tuples) == 18_000

    def test_batch_order_independent(self):
        gen = self._gen(total_rows=10_000)
        late_first = gen.generate(100, batch_start=9_000)
        _ = gen.generate(100, batch_start=0)
        late_again = gen.generate(100, batch_start=9_000)
        np.testing.assert_array_equal(late_first["code"], late_again["code"])
        np.testing.assert_array_equal(late_first["region"], late_again["region"])

    def test_near_capacity(self):
        """total_rows close to prod(m_j) still yields distinct tuples."""
        gen = self._gen(total_rows=19_500, regions=4, codes=5000)
        out = gen.generate(19_500, batch_start=0)
        assert len(set(zip(out["region"], out["code"], strict=False))) == 19_500

    def test_impossible_request_raises_clear_error(self):
        profiles = {
            "flag": make_column(
                "flag",
                "BOOLEAN",
                100,
                distinct_count=2,
                true_rate=0.5,
            ),
            "other": make_column(
                "other",
                "BOOLEAN",
                100,
                distinct_count=2,
                true_rate=0.5,
            ),
        }
        with pytest.raises(ConnectorError, match="cannot produce"):
            CompositeUniqueGenerator(
                table="T",
                group_idx=0,
                columns=["flag", "other"],
                profiles=profiles,
                total_rows=100,
                seed=7,
            )

    def test_pool_growth_warns(self):
        warnings: list[str] = []
        profiles = {
            "region": make_column(
                "region",
                "VARCHAR",
                50_000,
                distinct_count=3,
                top_categories=["a", "b", "c"],
                top_category_freqs=[0.5, 0.3, 0.2],
            ),
            "code": make_column(
                "code",
                "INTEGER",
                50_000,
                distinct_count=100,
                min_value=1.0,
                max_value=100.0,
                quantiles=linear_quantiles(1, 100),
                is_integer=True,
            ),
        }
        for p in profiles.values():
            p.uniqueness = None
        gen = CompositeUniqueGenerator(
            table="T",
            group_idx=0,
            columns=["region", "code"],
            profiles=profiles,
            total_rows=50_000,
            seed=7,
            warnings=warnings,
        )
        out = gen.generate(50_000, batch_start=0)
        assert len(set(zip(out["region"], out["code"], strict=False))) == 50_000
        assert any("expanded" in w for w in warnings)

    def test_numeric_member_roughly_distribution_shaped(self):
        gen = self._gen(total_rows=18_000)
        out = gen.generate(18_000, batch_start=0)
        codes = np.array([int(c) for c in out["code"]], dtype=np.float64)
        prof_q = np.asarray(linear_quantiles(1, 10_000))
        gen_q = np.quantile(codes, PERCENTILE_GRID)
        # quantile-spaced pools keep the marginal loosely profile-shaped
        assert np.abs(gen_q - prof_q).max() <= 10_000 * 0.15

    def test_categorical_member_covers_all_categories(self):
        gen = self._gen(total_rows=18_000)
        out = gen.generate(18_000, batch_start=0)
        assert set(out["region"]) == {"r0", "r1", "r2", "r3"}

    def test_date_member_deduped_at_day_precision(self):
        """REGRESSION (marketing seed): a DATE member's pool must be
        distinct at the rendered-day level — distinct epoch-seconds that
        format to the same date previously produced duplicate tuples."""
        epoch_lo, epoch_hi = 1735689600.0, 1743465600.0  # ~90 days in 2025
        profiles = {
            "campaign_id": make_column(
                "campaign_id",
                "INTEGER",
                4_200,
                distinct_count=60,
                min_value=1.0,
                max_value=60.0,
                is_integer=True,
                quantiles=linear_quantiles(1, 60),
            ),
            "spend_date": make_column(
                "spend_date",
                "DATE",
                4_200,
                distinct_count=90,
                quantiles=linear_quantiles(epoch_lo, epoch_hi),
            ),
        }
        for p in profiles.values():
            p.uniqueness = None
        gen = CompositeUniqueGenerator(
            table="T",
            group_idx=0,
            columns=["campaign_id", "spend_date"],
            profiles=profiles,
            total_rows=4_200,
            seed=7,
        )
        out = gen.generate(4_200, batch_start=0)
        tuples = set(zip(out["campaign_id"], out["spend_date"], strict=False))
        assert len(tuples) == 4_200
        # values render as plain dates
        assert all(len(str(d)) == 10 for d in out["spend_date"][:50])


class TestEngineIntegration:
    def _run(self, n_events=20_000, seed=5, config=None):
        n_sites = 50
        site_cols = [
            make_column(
                "site_id",
                "INTEGER",
                n_sites,
                distinct_count=n_sites,
                min_value=1.0,
                max_value=50.0,
                is_integer=True,
            ),
            make_column(
                "region",
                "VARCHAR",
                n_sites,
                distinct_count=4,
                top_categories=["us", "eu", "ap", "sa"],
                top_category_freqs=[0.4, 0.3, 0.2, 0.1],
            ),
        ]
        event_cols = [
            make_column(
                "event_id",
                "INTEGER",
                n_events,
                distinct_count=n_events,
                min_value=1.0,
                max_value=float(n_events),
                is_integer=True,
                quantiles=linear_quantiles(1, n_events),
            ),
            make_column(
                "site_id",
                "INTEGER",
                n_events,
                distinct_count=50,
                min_value=1.0,
                max_value=50.0,
                is_integer=True,
            ),
            make_column(
                "slot",
                "INTEGER",
                n_events,
                distinct_count=600,
                min_value=1.0,
                max_value=600.0,
                is_integer=True,
                quantiles=linear_quantiles(1, 600),
            ),
            make_column(
                "region",
                "VARCHAR",
                n_events,
                distinct_count=4,
                top_categories=["us", "eu", "ap", "sa"],
                top_category_freqs=[0.25, 0.25, 0.25, 0.25],
            ),
        ]
        datasets = [
            FakeDataset(
                "ds-s",
                "sites",
                [
                    FakeField("site_id", "INTEGER", is_primary_key=True),
                    FakeField("region", "VARCHAR"),
                ],
            ),
            FakeDataset(
                "ds-e",
                "events",
                [
                    FakeField("event_id", "INTEGER", is_primary_key=True),
                    FakeField("site_id", "INTEGER"),
                    FakeField("slot", "INTEGER"),
                    FakeField("region", "VARCHAR"),
                ],
                synthesis_config=config
                or {
                    "composite_unique_keys": [["site_id", "slot"]],
                },
            ),
        ]
        relationships = [
            FakeRelationship(
                "ds-s",
                "ds-e",
                column_pairs=[
                    {"source_column": "site_id", "target_column": "site_id", "role": "join_key"},
                    {"source_column": "region", "target_column": "region", "role": "constraint"},
                ],
            )
        ]
        profiles = [
            TableProfile("sites", "S", "D", n_sites, site_cols),
            TableProfile("events", "S", "D", n_events, event_cols),
        ]
        synth = ProfileSynthesizer(
            datasets=datasets,
            relationships=relationships,
            profiles=profiles,
            seed=seed,
        )
        synth.train([])
        return synth.generate()

    def test_fk_member_tuple_uniqueness_and_integrity(self):
        result = self._run()
        events = result.tables["events"]
        # tuple uniqueness across the whole table
        assert not events.duplicated(subset=["site_id", "slot"]).any()
        # FK member still references generated parents
        parent_ids = set(result.tables["sites"]["site_id"])
        assert events["site_id"].isin(parent_ids).all()

    def test_constraint_pair_comatch_via_composite_fk_member(self):
        result = self._run()
        sites = result.tables["sites"].set_index("site_id")["region"]
        events = result.tables["events"]
        assert (events["region"] == events["site_id"].map(sites)).all()

    def test_deterministic(self):
        r1 = self._run(seed=11)
        r2 = self._run(seed=11)
        pd.testing.assert_frame_equal(r1.tables["events"], r2.tables["events"])

    def test_quality_not_penalized(self):
        result = self._run()
        assert result.quality_score > 80
        assert any("fan-out shape" in w for w in result.diagnostic_warnings)

    def test_group_with_unique_member_skipped(self):
        result = self._run(
            config={
                "composite_unique_keys": [["event_id", "slot"]],
            }
        )
        assert any("already unique" in w for w in result.diagnostic_warnings)


class TestTupleCollector:
    def test_duplicate_scores_zero(self):
        tc = quality.TupleUniqueCollector("t", ["a", "b"])
        tc.observe([np.array(["x", "x"]), np.array([1, 1])])
        score, warnings = quality.evaluate({}, {}, tuple_collectors=[tc])
        assert score == 0.0
        assert any("duplicate" in w for w in warnings)

    def test_hard_violation_caps_overall_score(self):
        """Many healthy columns must not average a hard violation away."""
        tc = quality.TupleUniqueCollector("t", ["a", "b"])
        tc.observe([np.array(["x", "x"]), np.array([1, 1])])
        healthy_profiles = {}
        healthy_collectors = {}
        for i in range(30):
            key = f"t.col{i}"
            profile = make_column(f"col{i}", "BOOLEAN", true_rate=0.5, distinct_count=2)
            collector = quality.StatsCollector(key)
            collector.observe(np.array([True, False] * 500), None)
            healthy_profiles[key] = profile
            healthy_collectors[key] = collector
        score, _ = quality.evaluate(
            healthy_profiles,
            healthy_collectors,
            tuple_collectors=[tc],
        )
        assert score <= 25.0

    def test_cap_switches_to_construction_trust(self):
        tc = quality.TupleUniqueCollector("t", ["a"], cap=10)
        tc.observe([np.arange(100)])
        assert tc.verified_by_construction
        assert tc.duplicates == 0
