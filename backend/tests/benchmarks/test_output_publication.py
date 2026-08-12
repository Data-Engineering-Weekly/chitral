from __future__ import annotations

import json
import resource
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import numpy as np
import pyarrow as pa

from app.generation.output.parquet import ParquetOutputAdapter
from app.generation.quality_gates import QualityReport, QualitySigner
from app.generation.specs.compiler import (
    CompiledDataset,
    CompiledOutput,
    CompiledOutputTable,
)
from app.generation.specs.domain import GenerationMode, WritePolicy
from tests.generation.journey.test_journey_engine import _campaign_payload, _compile


class _NeverCancelled:
    deadline = None

    def checkpoint(self) -> None:
        return


def _rss_bytes() -> int:
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(value if sys.platform == "darwin" else value * 1024)


def test_million_row_output_publication_is_streamed_and_part_bounded(tmp_path: Path) -> None:
    base = _compile(_campaign_payload(discriminator=True, rows=10), discriminator=True)
    dataset = CompiledDataset(
        dataset_id="facts",
        source_name="facts",
        table_name="facts",
        field_names=("id", "value"),
        field_types=(("id", "INTEGER"), ("value", "FLOAT")),
        primary_key_fields=("id",),
        output_rows=1_000_000,
    )
    output = CompiledOutput(
        output_type="parquet",
        output_id="download",
        write_policy=WritePolicy.CREATE,
        tables=(CompiledOutputTable(dataset_id="facts", table_name="facts"),),
    )
    generation_plan = base.model_copy(
        update={
            "mode": GenerationMode.RELATIONAL_SNAPSHOT,
            "datasets": (dataset,),
            "relationships": (),
            "relational_order": ("facts",),
            "events": (),
            "temporal_constraints": (),
            "transitions": (),
            "outputs": (output,),
            "event_ids": (),
            "temporal_rule_ids": (),
            "transition_ids": (),
            "output_ids": ("download",),
            "estimated_rows": 1_000_000,
        }
    )
    signer = QualitySigner("phase-6-benchmark-signing-key")
    adapter = ParquetOutputAdapter(
        tmp_path,
        signer=signer,
        target_part_bytes=8 * 1024 * 1024,
        maximum_parts_per_table=8,
        clock=lambda: datetime(2026, 8, 11, tzinfo=UTC),
    )
    plan = adapter.plan(
        generation_plan,
        output,
        execution_id="benchmark-output",
        effective_seed=7,
    )
    signal = _NeverCancelled()
    started = perf_counter()
    batch_rows = 100_000
    for batch_index, start in enumerate(range(0, 1_000_000, batch_rows)):
        batch = pa.RecordBatch.from_arrays(
            [
                pa.array(np.arange(start + 1, start + batch_rows + 1, dtype=np.int64)),
                pa.array(np.arange(start, start + batch_rows, dtype=np.float64) / 10),
            ],
            names=["id", "value"],
        )
        adapter.stage_batch(
            plan,
            "facts",
            batch,
            batch_index=batch_index,
            cancellation=signal,
        )
    attestation = signer.issue(
        QualityReport(
            spec_hash=plan.spec_hash,
            execution_id=plan.execution_id,
            accepted=True,
            results=(),
        )
    )
    adapter.validate(plan, attestation, cancellation=signal)
    manifest = adapter.publish(plan, cancellation=signal)
    elapsed = perf_counter() - started
    table = manifest.tables[0]
    result = {
        "elapsed_seconds": round(elapsed, 6),
        "rows": table.rows,
        "parts": len(table.parts),
        "artifact_bytes": table.bytes,
        "peak_rss_bytes": _rss_bytes(),
    }
    print(json.dumps(result, sort_keys=True))

    assert table.rows == 1_000_000
    assert 1 < len(table.parts) <= 8
    assert elapsed < 30
    assert _rss_bytes() < 1_000_000_000
