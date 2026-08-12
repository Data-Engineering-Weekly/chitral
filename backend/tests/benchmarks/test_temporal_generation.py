"""Phase 3 four-table temporal generation performance evidence.

Set ``TEMPORAL_BENCHMARK_ROWS=1000000`` for the required release evidence.
The default 200K-row equivalent remains release-blocking in normal CI.
"""

from __future__ import annotations

import json
import os
import resource
import sys
from pathlib import Path
from time import perf_counter

import pyarrow.parquet as pq

from app.connectors.snowflake.profiler import TableProfile
from app.core.artifacts import ParquetArtifactWriter
from app.generation.engine import ProfileSynthesizer
from app.generation.specs.compiler import (
    CompiledDataset,
    CompiledRelationship,
    CompiledTemporalConstraint,
    DependencyView,
    GenerationPlan,
    TemporalDependencyEdge,
    TemporalStatePlan,
)
from app.generation.specs.domain import GenerationMode, RelationalCycleStrategy
from app.generation.temporal.executor import execute_temporal_dataset
from tests.generation.conftest import (
    FakeDataset,
    FakeField,
    FakeRelationship,
    linear_quantiles,
    make_column,
)


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def _fixture(total_rows: int):
    counts = [total_rows // 10, total_rows * 2 // 10, total_rows * 3 // 10]
    counts.append(total_rows - sum(counts))
    names = ("customers", "accounts", "orders", "transactions")
    pk_names = ("customer_id", "account_id", "order_id", "transaction_id")
    fk_names = (None, "customer_id", "account_id", "order_id")
    datasets = []
    profiles = []
    compiled_datasets = []
    for name, pk, fk, count in zip(names, pk_names, fk_names, counts, strict=True):
        fields = [FakeField(pk, "INTEGER", is_primary_key=True)]
        columns = [
            make_column(
                pk,
                "INTEGER",
                count,
                distinct_count=count,
                min_value=1.0,
                max_value=float(max(count, 1)),
                quantiles=linear_quantiles(1, max(count, 1)),
                is_integer=True,
            )
        ]
        if fk is not None:
            fields.append(FakeField(fk, "INTEGER"))
            columns.append(make_column(fk, "INTEGER", count, distinct_count=max(count // 2, 1)))
        fields.append(FakeField("created_at", "TIMESTAMP"))
        columns.append(
            make_column(
                "created_at",
                "TIMESTAMP",
                count,
                distinct_count=max(count // 2, 1),
                min_datetime="2024-01-01T00:00:00Z",
                max_datetime="2024-02-01T00:00:00Z",
                quantiles=linear_quantiles(1_704_067_200, 1_706_745_600),
            )
        )
        dataset_id = f"ds-{name}"
        datasets.append(FakeDataset(dataset_id, name, fields))
        profiles.append(TableProfile(name, "fixture", "fixture", count, columns))
        compiled_datasets.append(
            CompiledDataset(
                dataset_id=dataset_id,
                source_name=name,
                table_name=name,
                field_names=tuple(field.name for field in fields),
                output_rows=count,
            )
        )

    relationships = []
    compiled_relationships = []
    for index in range(1, len(datasets)):
        parent = datasets[index - 1]
        child = datasets[index]
        parent_pk = pk_names[index - 1]
        child_fk = fk_names[index]
        assert child_fk is not None
        pair = {"source_column": parent_pk, "target_column": child_fk, "role": "join_key"}
        relationships.append(FakeRelationship(parent.id, child.id, column_pairs=[pair]))
        compiled_relationships.append(
            CompiledRelationship(
                relationship_id=f"rel-{index}",
                source_dataset_id=parent.id,
                target_dataset_id=child.id,
                column_pairs=((parent_pk, child_fk, "join_key"),),
            )
        )

    rules = []
    temporal_edges = []
    temporal_order = []
    for index in range(1, len(datasets)):
        anchor = f"field:{datasets[index - 1].id}:created_at"
        target = f"field:{datasets[index].id}:created_at"
        temporal_order.extend([anchor, target])
        rule = CompiledTemporalConstraint(
            constraint_id=f"time-{index}",
            rule_type="within",
            anchor_ref=anchor,
            target_ref=target,
            minimum_delay_ms=0,
            maximum_delay_ms=86_400_000,
            null_behavior="reject",
        )
        rules.append(rule)
        temporal_edges.append(
            TemporalDependencyEdge(
                edge_id=rule.constraint_id,
                source_node_id=anchor,
                target_node_id=target,
                rule_type=rule.rule_type,
            )
        )
    stable_temporal_order = tuple(dict.fromkeys(temporal_order))
    plan = GenerationPlan(
        spec_hash="b" * 64,
        mode=GenerationMode.TEMPORAL_DATASET,
        profile_id="fixture",
        profile_version="1",
        datasets=tuple(compiled_datasets),
        relationships=tuple(compiled_relationships),
        relational_order=tuple(item.id for item in datasets),
        events=(),
        temporal_constraints=tuple(rules),
        dependency_view=DependencyView(
            temporal_nodes=stable_temporal_order,
            temporal_edges=tuple(temporal_edges),
            temporal_order=stable_temporal_order,
        ),
        temporal_state=TemporalStatePlan(
            estimated_anchor_rows=sum(counts[:-1]),
            estimated_anchor_bytes=sum(counts[:-1]) * 56,
            strategy="memory",
        ),
        event_ids=(),
        temporal_rule_ids=tuple(item.constraint_id for item in rules),
        transition_ids=(),
        output_ids=(),
        estimated_rows=total_rows,
        graph_nodes=4,
        graph_edges=6,
        cycle_strategy=RelationalCycleStrategy.REJECT,
    )
    row_targets = dict(zip(names, counts, strict=True))
    return datasets, relationships, profiles, row_targets, plan


def _synthesizer(total_rows: int):
    datasets, relationships, profiles, row_targets, plan = _fixture(total_rows)
    synth = ProfileSynthesizer(
        datasets=datasets,
        relationships=relationships,
        profiles=profiles,
        seed=20260811,
        row_targets=row_targets,
    )
    synth.train([])
    return synth, plan


def test_four_table_temporal_performance(tmp_path: Path) -> None:
    total_rows = int(os.getenv("TEMPORAL_BENCHMARK_ROWS", "200000"))
    baseline_synth, _ = _synthesizer(total_rows)
    started = perf_counter()
    with ParquetArtifactWriter(tmp_path / "baseline") as writer:
        baseline_synth.generate_to_sink(writer.write_batch)
    baseline_seconds = perf_counter() - started

    temporal_synth, plan = _synthesizer(total_rows)
    started = perf_counter()
    result = execute_temporal_dataset(
        temporal_synth,
        plan,
        tmp_path / "temporal",
        seed=20260811,
    )
    temporal_seconds = perf_counter() - started
    generated_rows = sum(
        pq.ParquetFile(path).metadata.num_rows for path in result.artifact_paths.values()
    )
    metrics = {
        "baseline_seconds": round(baseline_seconds, 6),
        "overhead_percent": round((temporal_seconds / baseline_seconds - 1) * 100, 2),
        "peak_rss_bytes": _peak_rss_bytes(),
        "rows": generated_rows,
        "rows_per_second": round(generated_rows / temporal_seconds, 2),
        "tables": len(result.artifact_paths),
        "temporal_seconds": round(temporal_seconds, 6),
    }
    print(json.dumps(metrics, sort_keys=True))
    assert generated_rows == total_rows
    assert all(item["violated"] == 0 for item in result.temporal_quality)
    assert temporal_seconds <= baseline_seconds * 1.25
