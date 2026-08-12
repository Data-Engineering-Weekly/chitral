from __future__ import annotations

from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.generation.journey.executor import execute_journey_scenario
from tests.generation.journey.test_journey_engine import _campaign_payload, _compile


class _Cancellation:
    deadline = None

    def checkpoint(self) -> None:
        return


class _Synthesizer:
    def generate_to_sink(self, write_batch, *, scale: float):
        del scale
        rows = 200
        write_batch(
            "customers",
            pa.record_batch([pa.array(np.arange(rows))], names=["customer_id"]),
        )
        for ordinal, table in enumerate(("impressions", "clicks", "conversions")):
            write_batch(
                table,
                pa.record_batch(
                    [
                        pa.array(np.arange(rows)),
                        pa.array(np.arange(rows)),
                        pa.array(
                            np.arange(rows, dtype=np.int64) * 1_000 + ordinal * 100,
                            type=pa.timestamp("ms", tz="UTC"),
                        ),
                        pa.array([table] * rows),
                        pa.array([f"session-{index}" for index in range(rows)]),
                        pa.array([f"campaign-{index % 5}" for index in range(rows)]),
                    ],
                    names=[
                        "event_id",
                        "customer_id",
                        "event_at",
                        "event_type",
                        "session_id",
                        "campaign_id",
                    ],
                ),
            )
        return 99.0, []


def test_journey_executor_materializes_correlated_temporal_parquet(tmp_path: Path) -> None:
    plan = _compile(_campaign_payload(rows=200))
    output = tmp_path / "accepted"

    result = execute_journey_scenario(
        _Synthesizer(),
        plan,
        output,
        seed=7,
        maximum_rows=10_000,
        cancellation=_Cancellation(),
        batch_size=64,
    )

    assert result.profile_quality_score == 99.0
    assert set(result.artifact_paths) == {"customers", "impressions", "clicks", "conversions"}
    impression = pq.read_table(output / "impressions.parquet")
    click = pq.read_table(output / "clicks.parquet")
    conversion = pq.read_table(output / "conversions.parquet")
    assert impression.num_rows == 200
    assert 0 < click.num_rows < impression.num_rows
    assert 0 < conversion.num_rows < click.num_rows
    assert len(set(click["event_id"].to_pylist())) == click.num_rows
    assert set(click["customer_id"].to_pylist()).issubset(
        set(impression["customer_id"].to_pylist())
    )
    assert min(click["event_at"].to_pylist()) >= min(impression["event_at"].to_pylist())
    assert all(item.delay_violations == 0 for item in result.journey.transitions)
