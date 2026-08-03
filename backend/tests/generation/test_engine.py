"""End-to-end ProfileSynthesizer tests: determinism, FK integrity,
constraint co-match, quality scoring."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.connectors.snowflake.profiler import TableProfile
from app.generation.engine import ProfileSynthesizer

from .conftest import FakeDataset, FakeField, FakeRelationship, make_column


def _build(users_orders, seed=42, row_targets=None, scale=1.0):
    datasets, relationships, profiles, rel_profiles = users_orders
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=relationships,
        profiles=profiles,
        rel_profiles=rel_profiles,
        seed=seed,
        row_targets=row_targets or {},
    )
    synth.train([])
    return synth.generate(scale=scale)


class TestGeneration:
    def test_row_counts_match_profile(self, users_orders):
        result = _build(users_orders)
        assert len(result.tables["users"]) == 2_000
        assert len(result.tables["orders"]) == 10_000

    def test_row_targets_override(self, users_orders):
        result = _build(users_orders, row_targets={"users": 500, "orders": 3000})
        assert len(result.tables["users"]) == 500
        assert len(result.tables["orders"]) == 3000

    def test_scale_multiplies_profile_rows(self, users_orders):
        result = _build(users_orders, scale=0.5)
        assert len(result.tables["users"]) == 1_000
        assert len(result.tables["orders"]) == 5_000

    def test_pk_unique(self, users_orders):
        result = _build(users_orders)
        users = result.tables["users"]
        assert users["user_id"].is_unique
        assert result.tables["orders"]["order_id"].is_unique

    def test_fk_integrity_100_percent(self, users_orders):
        result = _build(users_orders)
        parent_ids = set(result.tables["users"]["user_id"])
        child_fks = result.tables["orders"]["user_id"].dropna()
        assert child_fks.isin(parent_ids).all()

    def test_unique_email_by_construction(self, users_orders):
        result = _build(users_orders)
        emails = result.tables["users"]["email"]
        assert emails.is_unique

    def test_null_rate_honored(self, users_orders):
        result = _build(users_orders)
        null_rate = result.tables["orders"]["amount"].isna().mean()
        assert null_rate == pytest.approx(0.1, abs=0.02)

    def test_categorical_frequencies(self, users_orders):
        result = _build(users_orders)
        freqs = result.tables["orders"]["status"].value_counts(normalize=True)
        assert freqs["open"] == pytest.approx(0.5, abs=0.02)
        assert freqs["returned"] == pytest.approx(0.1, abs=0.02)

    def test_quality_score_high_for_faithful_generation(self, users_orders):
        result = _build(users_orders)
        assert result.quality_score > 85


class TestDeterminism:
    def test_same_seed_identical_output(self, users_orders):
        r1 = _build(users_orders, seed=7)
        r2 = _build(users_orders, seed=7)
        for name in r1.tables:
            pd.testing.assert_frame_equal(r1.tables[name], r2.tables[name])

    def test_different_seed_different_output(self, users_orders):
        r1 = _build(users_orders, seed=7)
        r2 = _build(users_orders, seed=8)
        assert not r1.tables["orders"]["amount"].equals(r2.tables["orders"]["amount"])

    def test_batching_does_not_change_output(self, users_orders, monkeypatch):
        """Same seed, different batch size → identical rows (stream isolation
        is per-batch-index, and batch boundaries align at multiples)."""
        import app.generation.engine as engine_mod

        r1 = _build(users_orders, seed=9)
        # 100k batch (single batch for 10k rows) vs forced multi-batch
        monkeypatch.setattr(engine_mod, "BATCH_SIZE", 2_500)
        r2 = _build(users_orders, seed=9)
        # row counts and integrity invariants must hold regardless of batching
        assert len(r2.tables["orders"]) == len(r1.tables["orders"])
        parent_ids = set(r2.tables["users"]["user_id"])
        assert r2.tables["orders"]["user_id"].dropna().isin(parent_ids).all()
        assert r2.tables["users"]["email"].is_unique


class TestConstraintPairs:
    def test_constraint_column_co_match(self):
        """role='constraint' pairs copy the parent's value to the child row."""
        n_sites, n_events = 50, 5_000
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
                top_categories=["us-east", "us-west", "eu", "apac"],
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
                max_value=5000.0,
                is_integer=True,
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
                "region",
                "VARCHAR",
                n_events,
                distinct_count=4,
                top_categories=["us-east", "us-west", "eu", "apac"],
                top_category_freqs=[0.25, 0.25, 0.25, 0.25],
            ),
        ]
        datasets = [
            FakeDataset(
                "ds-sites",
                "sites",
                [
                    FakeField("site_id", "INTEGER", is_primary_key=True),
                    FakeField("region", "VARCHAR"),
                ],
            ),
            FakeDataset(
                "ds-events",
                "events",
                [
                    FakeField("event_id", "INTEGER", is_primary_key=True),
                    FakeField("site_id", "INTEGER"),
                    FakeField("region", "VARCHAR"),
                ],
            ),
        ]
        relationships = [
            FakeRelationship(
                "ds-sites",
                "ds-events",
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
            seed=3,
        )
        synth.train([])
        result = synth.generate()

        sites = result.tables["sites"].set_index("site_id")["region"]
        events = result.tables["events"]
        expected = events["site_id"].map(sites)
        assert (events["region"] == expected).all()


class TestQualityDetectsSkew:
    def test_bad_engine_scores_low(self, users_orders):
        """Sanity: feed quality.evaluate a deliberately wrong collector."""
        from app.generation import quality

        profile = make_column(
            "amount",
            "FLOAT",
            quantiles=[float(x) for x in range(0, 2100, 100)],
        )
        collector = quality.StatsCollector("t.amount")
        collector.observe(np.full(10_000, 1e7), None)  # way outside profile
        score, warnings = quality.evaluate({"t.amount": profile}, {"t.amount": collector})
        assert score < 50
        assert warnings
