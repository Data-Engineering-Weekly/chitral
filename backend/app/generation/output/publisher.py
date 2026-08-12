"""Streaming output coordinator that guarantees abort on every failed boundary."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import pyarrow as pa

from app.generation.contracts import CancellationSignal
from app.generation.output.types import OutputAdapter, OutputManifest, OutputPlan
from app.generation.quality_gates import QualityAttestation


@dataclass(frozen=True, slots=True)
class OutputBatch:
    dataset_id: str
    batch_index: int
    record_batch: pa.RecordBatch


class OutputPublisher:
    """Drive one adapter transaction without materializing the batch iterable."""

    def publish(
        self,
        adapter: OutputAdapter,
        plan: OutputPlan,
        batches: Iterable[OutputBatch],
        attestation: QualityAttestation,
        *,
        cancellation: CancellationSignal,
    ) -> OutputManifest:
        try:
            for batch in batches:
                cancellation.checkpoint()
                adapter.stage_batch(
                    plan,
                    batch.dataset_id,
                    batch.record_batch,
                    batch_index=batch.batch_index,
                    cancellation=cancellation,
                )
            adapter.finalize_stage(plan, cancellation=cancellation)
            adapter.validate(plan, attestation, cancellation=cancellation)
            return adapter.publish(plan, cancellation=cancellation)
        except BaseException:
            adapter.abort(plan)
            raise
