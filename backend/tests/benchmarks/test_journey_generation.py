"""Phase 4 deterministic journey allocation performance evidence.

Set ``JOURNEY_BENCHMARK_ROOT_ROWS=1000000`` for release-scale evidence. The
default 200K-root equivalent remains part of normal CI.
"""

from __future__ import annotations

import json
import os
import resource
import sys
from time import perf_counter

from app.generation.journey.engine import JourneyScenarioEngine
from tests.generation.journey.test_journey_engine import (
    _campaign_payload,
    _Cancellation,
    _compile,
    _root,
)


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def test_campaign_journey_performance() -> None:
    root_rows = int(os.getenv("JOURNEY_BENCHMARK_ROOT_ROWS", "200000"))
    plan = _compile(_campaign_payload(rows=root_rows))
    root = _root(root_rows)
    started = perf_counter()
    result = JourneyScenarioEngine(
        job_seed=7,
        maximum_batch_rows=max(root_rows * 3, 1_000_000),
    ).execute(
        plan,
        {"impression": (root,)},
        cancellation=_Cancellation(),
    )
    elapsed = perf_counter() - started
    metrics = {
        "elapsed_seconds": round(elapsed, 6),
        "logical_rows": result.total_rows,
        "peak_rss_bytes": _peak_rss_bytes(),
        "root_rows": root_rows,
        "rows_per_second": round(result.total_rows / elapsed, 2),
        "transitions": len(result.transitions),
    }
    print(json.dumps(metrics, sort_keys=True))
    assert result.total_rows >= root_rows
    assert all(item.delay_violations == 0 for item in result.transitions)
    assert result.total_rows / elapsed >= 100_000
    assert _peak_rss_bytes() < 2_000_000_000
