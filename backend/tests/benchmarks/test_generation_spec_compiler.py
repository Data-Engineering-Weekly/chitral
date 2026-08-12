"""Phase 1 compiler capacity baseline using metadata-only synthetic fixtures."""

from __future__ import annotations

import json
import resource
import sys
from time import perf_counter

import pytest

from app.generation.specs.canonical import canonical_bytes
from app.generation.specs.compiler import (
    CompilerContext,
    DatasetSnapshot,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec

pytestmark = [pytest.mark.slow, pytest.mark.benchmark]


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def test_generation_spec_compiler_capacity_baseline() -> None:
    """Compile the configured 50-dataset/200-relationship limit repeatedly."""
    dataset_ids = [f"dataset-{index:02d}" for index in range(50)]
    possible_edges = [
        (source, target)
        for source in range(len(dataset_ids))
        for target in range(source + 1, len(dataset_ids))
    ]
    edges = possible_edges[:200]
    specification = GenerationSpec.model_validate(
        {
            "schema_version": 1,
            "name": "phase-1-capacity-baseline",
            "mode": "relational_snapshot",
            "profile_ref": {"id": "canvas", "version": "current"},
            "datasets": [
                {"dataset_id": dataset_id, "table_name": dataset_id} for dataset_id in dataset_ids
            ],
            "relationships": [
                {
                    "id": f"edge-{source}-{target}",
                    "source_dataset_id": dataset_ids[source],
                    "target_dataset_id": dataset_ids[target],
                }
                for source, target in edges
            ],
            "privacy_policy_ref": "synthetic-benchmark",
        }
    )
    context = CompilerContext(
        datasets=tuple(DatasetSnapshot(item, item, ()) for item in dataset_ids),
        relationships=tuple(
            RelationshipSnapshot(
                id=f"edge-{source}-{target}",
                source_dataset_id=dataset_ids[source],
                target_dataset_id=dataset_ids[target],
                column_pairs=(),
            )
            for source, target in edges
        ),
        profile_refs=frozenset({("canvas", "current")}),
    )

    iterations = 100
    started = perf_counter()
    results = [compile_spec(specification, context) for _ in range(iterations)]
    elapsed = perf_counter() - started
    metrics = {
        "canonical_payload_bytes": len(canonical_bytes(specification)),
        "compiles_per_second": round(iterations / elapsed, 2),
        "datasets": len(dataset_ids),
        "elapsed_seconds": round(elapsed, 6),
        "iterations": iterations,
        "peak_rss_bytes": _peak_rss_bytes(),
        "relationships": len(edges),
    }
    print(json.dumps(metrics, sort_keys=True))

    assert all(result.valid and result.plan is not None for result in results)
    assert len({result.plan.spec_hash for result in results if result.plan is not None}) == 1
    assert elapsed < 5.0
