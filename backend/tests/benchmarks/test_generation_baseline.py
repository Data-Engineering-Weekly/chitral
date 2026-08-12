"""Repeatable Phase 0 generation baselines using synthetic profiles only.

Run with:
    uv run pytest tests/benchmarks/test_generation_baseline.py -v -s

The printed JSON is evidence, not a hardware-independent performance limit.
"""

from __future__ import annotations

import hashlib
import json
import resource
import sys
from time import perf_counter

import pandas as pd
import pytest

from app.connectors.snowflake.profiler import RelationshipProfile, TableProfile
from app.generation.engine import ProfileSynthesizer
from tests.generation.conftest import (
    FakeDataset,
    FakeField,
    FakeRelationship,
    linear_quantiles,
    make_column,
)

pytestmark = [pytest.mark.slow, pytest.mark.benchmark]

ONE_TABLE_LOGICAL_HASH = "b53f691280adf8e69ae5aa7f632dbc8875014bf62388a189488b6a148cdc0401"
THREE_TABLE_LOGICAL_HASH = "25359778fe8cbd0e62be6be3148d43bf9621a04ad44bef3b9163e165855d2dc4"


def _logical_hash(tables: dict[str, pd.DataFrame]) -> str:
    digest = hashlib.sha256()
    for table_name in sorted(tables):
        frame = tables[table_name]
        digest.update(table_name.encode())
        digest.update("|".join(frame.columns).encode())
        digest.update(pd.util.hash_pandas_object(frame, index=True).values.tobytes())
    return digest.hexdigest()


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def _run(datasets, relationships, profiles, rel_profiles, row_targets):
    started = perf_counter()
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=relationships,
        profiles=profiles,
        rel_profiles=rel_profiles,
        seed=20260811,
        row_targets=row_targets,
    )
    synth.train([])
    result = synth.generate(scale=1.0)
    elapsed = perf_counter() - started
    rows = sum(len(frame) for frame in result.tables.values())
    logical_output_bytes = sum(
        int(frame.memory_usage(index=True, deep=True).sum()) for frame in result.tables.values()
    )
    metrics = {
        "elapsed_seconds": round(elapsed, 6),
        "logical_hash": _logical_hash(result.tables),
        "logical_output_bytes": logical_output_bytes,
        "peak_rss_bytes": _peak_rss_bytes(),
        "rows": rows,
        "rows_per_second": round(rows / elapsed, 2),
        "tables": len(result.tables),
    }
    print(json.dumps(metrics, sort_keys=True))
    return result, metrics


def test_one_table_generation_baseline(users_orders) -> None:
    datasets, _, profiles, _ = users_orders
    result, metrics = _run(
        datasets[:1],
        [],
        profiles[:1],
        [],
        {"users": 20_000},
    )

    assert len(result.tables["users"]) == 20_000
    assert result.tables["users"]["user_id"].is_unique
    assert metrics["logical_hash"] == ONE_TABLE_LOGICAL_HASH


def test_maximum_supported_three_table_baseline(users_orders) -> None:
    datasets, relationships, profiles, rel_profiles = users_orders
    n_events = 30_000
    events = FakeDataset(
        "ds-events",
        "events",
        [
            FakeField("event_id", "INTEGER", is_primary_key=True),
            FakeField("order_id", "INTEGER"),
            FakeField("event_type", "VARCHAR"),
        ],
    )
    event_profile = TableProfile(
        "events",
        "SCH",
        "DB",
        n_events,
        [
            make_column(
                "event_id",
                "INTEGER",
                n_events,
                distinct_count=n_events,
                min_value=1.0,
                max_value=float(n_events),
                quantiles=linear_quantiles(1, n_events),
                is_integer=True,
            ),
            make_column(
                "order_id",
                "INTEGER",
                n_events,
                distinct_count=10_000,
                min_value=1.0,
                max_value=10_000.0,
                is_integer=True,
            ),
            make_column(
                "event_type",
                "VARCHAR",
                n_events,
                distinct_count=3,
                top_categories=["created", "paid", "shipped"],
                top_category_freqs=[0.34, 0.33, 0.33],
            ),
        ],
    )
    event_relationship = FakeRelationship(
        "ds-orders",
        "ds-events",
        column_pairs=[
            {
                "source_column": "order_id",
                "target_column": "order_id",
                "role": "join_key",
            }
        ],
    )
    event_rel_profile = RelationshipProfile(
        parent_table="orders",
        parent_column="order_id",
        child_table="events",
        child_column="order_id",
        child_total_rows=n_events,
        child_null_fk_rate=0.0,
        fanout_min=1.0,
        fanout_max=5.0,
        fanout_avg=3.0,
        fanout_quantiles=linear_quantiles(1.0, 5.0),
        parents_with_children_ratio=1.0,
    )

    result, metrics = _run(
        [*datasets, events],
        [*relationships, event_relationship],
        [*profiles, event_profile],
        [*rel_profiles, event_rel_profile],
        {"users": 20_000, "orders": 50_000, "events": n_events},
    )

    assert len(result.tables) == 3
    assert sum(len(frame) for frame in result.tables.values()) == 100_000
    assert result.tables["orders"]["user_id"].isin(result.tables["users"]["user_id"]).all()
    assert result.tables["events"]["order_id"].isin(result.tables["orders"]["order_id"]).all()
    assert metrics["logical_hash"] == THREE_TABLE_LOGICAL_HASH
