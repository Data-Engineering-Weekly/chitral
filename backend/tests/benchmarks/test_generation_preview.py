"""Phase 5 bounded campaign preview performance and response-size evidence."""

from __future__ import annotations

import json
import resource
import sys
from time import perf_counter

from app.generation.preview import GenerationPreviewService
from app.generation.specs.domain import GenerationSpec
from tests.generation.journey.test_journey_engine import _campaign_payload, _compile


def _peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def test_campaign_preview_performance_and_caps() -> None:
    payload = _campaign_payload(discriminator=True, rows=1_000_000)
    specification = GenerationSpec.model_validate(payload)
    plan = _compile(payload, discriminator=True)
    started = perf_counter()
    response = GenerationPreviewService(signing_key="benchmark-quality-signing-key").preview(
        spec_id="benchmark-campaign",
        version=1,
        specification=specification,
        plan=plan,
        rows_per_table=100,
    )
    elapsed = perf_counter() - started
    metrics = {
        "elapsed_seconds": round(elapsed, 6),
        "histograms": len(response.timestamp_histograms),
        "peak_rss_bytes": _peak_rss_bytes(),
        "serialized_bytes": response.serialized_bytes,
        "tables": len(response.tables),
        "transitions": len(response.transitions),
    }
    print(json.dumps(metrics, sort_keys=True))
    assert elapsed < 30
    assert response.serialized_bytes <= 10 * 1024 * 1024
    assert all(len(table.sample_rows) <= 100 for table in response.tables)
    assert response.quality.report.accepted
