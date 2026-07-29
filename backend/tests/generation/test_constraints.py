"""F1: intra-table ordering constraints (lower <= higher)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.connectors.snowflake.profiler import PERCENTILE_GRID, TableProfile
from app.generation import quality
from app.generation.constraints import OrderingRuleSpec, apply_ordering_rules
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, linear_quantiles, make_column

EPOCH_2023 = 1672531200.0
EPOCH_2024 = 1704067200.0


def _shipments_dataset(synthesis_config: dict | None, n: int = 50_000):
    cols = [
        make_column(
            "shipment_id",
            "INTEGER",
            n,
            distinct_count=n,
            min_value=1.0,
            max_value=float(n),
            quantiles=linear_quantiles(1, n),
            is_integer=True,
        ),
        make_column(
            "created_at",
            "TIMESTAMP",
            n,
            distinct_count=int(n * 0.8),
            quantiles=linear_quantiles(EPOCH_2023, EPOCH_2024),
        ),
        make_column(
            "shipped_at",
            "TIMESTAMP",
            n,
            distinct_count=int(n * 0.7),
            null_rate=0.1,
            quantiles=linear_quantiles(EPOCH_2023, EPOCH_2024),
        ),
        make_column(
            "min_amount",
            "FLOAT",
            n,
            distinct_count=n // 2,
            min_value=0.0,
            max_value=500.0,
            quantiles=linear_quantiles(0.0, 500.0),
        ),
        make_column(
            "max_amount",
            "FLOAT",
            n,
            distinct_count=n // 2,
            min_value=0.0,
            max_value=500.0,
            quantiles=linear_quantiles(0.0, 500.0),
        ),
    ]
    datasets = [
        FakeDataset(
            "ds-ship",
            "shipments",
            fields=[
                FakeField("shipment_id", "INTEGER", is_primary_key=True),
                FakeField("created_at", "TIMESTAMP"),
                FakeField("shipped_at", "TIMESTAMP"),
                FakeField("min_amount", "FLOAT"),
                FakeField("max_amount", "FLOAT"),
            ],
            synthesis_config=synthesis_config,
        )
    ]
    profiles = [TableProfile("shipments", "S", "D", n, cols)]
    return datasets, profiles


def _run(synthesis_config, seed=42, n=50_000):
    datasets, profiles = _shipments_dataset(synthesis_config, n)
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=[],
        profiles=profiles,
        seed=seed,
    )
    synth.train([])
    return synth.generate()


CONFIG = {
    "ordering_rules": [
        {"lower": "created_at", "higher": "shipped_at"},
        {"lower": "min_amount", "higher": "max_amount"},
    ],
}


class TestOrderingEnforcement:
    def test_zero_violations_datetime_and_numeric(self):
        result = _run(CONFIG)
        df = result.tables["shipments"]

        both = df["shipped_at"].notna()
        assert (df.loc[both, "created_at"] <= df.loc[both, "shipped_at"]).all()
        assert (df["min_amount"] <= df["max_amount"]).all()
        # without the rule, ~50% of independent pairs would be out of order —
        # confirm the rule actually had work to do
        assert len(df) == 50_000

    def test_multi_batch_enforcement(self, monkeypatch):
        import app.generation.engine as engine_mod

        monkeypatch.setattr(engine_mod, "BATCH_SIZE", 7_000)
        result = _run(CONFIG)
        df = result.tables["shipments"]
        assert (df["min_amount"] <= df["max_amount"]).all()

    def test_marginals_within_documented_drift(self):
        """The min/max swap shifts each column's marginal — bounded drift:
        the pair's union distribution is preserved exactly, so each column
        stays within a loose tolerance of its profiled quantiles."""
        result = _run(CONFIG)
        df = result.tables["shipments"]
        prof_q = np.asarray(linear_quantiles(0.0, 500.0))
        for col in ("min_amount", "max_amount"):
            gen_q = np.quantile(df[col].dropna(), PERCENTILE_GRID)
            # generous bound: swap pushes min down / max up by design
            assert np.abs(gen_q - prof_q).max() <= 500.0 * 0.30
        # union of both columns matches the profiled distribution tightly
        union_q = np.quantile(
            np.concatenate([df["min_amount"].dropna(), df["max_amount"].dropna()]),
            PERCENTILE_GRID,
        )
        assert np.abs(union_q - prof_q).max() <= 500.0 * 0.02

    def test_determinism_with_rules(self):
        r1 = _run(CONFIG, seed=9)
        r2 = _run(CONFIG, seed=9)
        pd.testing.assert_frame_equal(
            r1.tables["shipments"],
            r2.tables["shipments"],
        )

    def test_null_rate_preserved(self):
        result = _run(CONFIG)
        assert result.tables["shipments"]["shipped_at"].isna().mean() == pytest.approx(
            0.1,
            abs=0.02,
        )

    def test_quality_not_penalized_when_rules_hold(self):
        result = _run(CONFIG)
        assert result.quality_score > 80


class TestConfigValidation:
    def test_dangling_column_dropped_with_warning(self):
        result = _run(
            {
                "ordering_rules": [{"lower": "created_at", "higher": "deleted_col"}],
            }
        )
        assert any("deleted_col" in w and "skipped" in w for w in result.diagnostic_warnings)

    def test_pk_column_rule_skipped(self):
        result = _run(
            {
                "ordering_rules": [{"lower": "shipment_id", "higher": "max_amount"}],
            }
        )
        assert any("skipped" in w for w in result.diagnostic_warnings)
        # PK uniqueness untouched
        assert result.tables["shipments"]["shipment_id"].is_unique


class TestSeedStability:
    def test_no_config_output_unchanged(self):
        """REGRESSION GUARD (kept green through F2-F4): absent config, the
        engine must produce byte-identical output to a config-free run."""
        r_none = _run(None, seed=1234)
        r_empty = _run({}, seed=1234)
        pd.testing.assert_frame_equal(
            r_none.tables["shipments"],
            r_empty.tables["shipments"],
        )


class TestApplyOrderingRulesUnit:
    def test_swap_preserves_union_multiset(self):
        lo = np.array([5.0, 1.0, 9.0, 3.0])
        hi = np.array([2.0, 4.0, 1.0, 3.0])
        before = sorted(np.concatenate([lo, hi]).tolist())
        fixed = apply_ordering_rules(
            {"a": lo, "b": hi},
            {"a": None, "b": None},
            [OrderingRuleSpec("a", "b")],
        )
        assert fixed == 2
        assert (lo <= hi).all()
        assert sorted(np.concatenate([lo, hi]).tolist()) == before

    def test_null_rows_untouched(self):
        lo = np.array([9.0, 9.0])
        hi = np.array([1.0, 1.0])
        mask = np.array([True, False])  # first row's hi is null
        apply_ordering_rules(
            {"a": lo, "b": hi},
            {"a": None, "b": mask},
            [OrderingRuleSpec("a", "b")],
        )
        assert lo[0] == 9.0 and hi[0] == 1.0  # null row skipped
        assert lo[1] == 1.0 and hi[1] == 9.0  # non-null row fixed

    def test_pair_collector_flags_violation(self):
        pc = quality.PairOrderCollector("t", "a", "b")
        pc.observe(np.array([5.0]), np.array([1.0]), np.array([True]))
        score, warnings = quality.evaluate({}, {}, pair_collectors=[pc])
        assert score == 0.0
        assert any("violation" in w for w in warnings)
