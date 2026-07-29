"""Structural + LLM-template JSON generator tests."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd
import pytest

from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
from app.generation.json_generators import (
    StructuralJsonGenerator,
    TemplateJsonGenerator,
)
from app.generation.rng import derive_rng

N = 20_000


def make_schema() -> JsonColumnSchema:
    return JsonColumnSchema(
        column_name="properties",
        total_json_rows=10_000,
        fields=[
            JsonFieldInfo(
                key_path="browser",
                value_type="string",
                presence_rate=0.95,
                distinct_count=3,
                top_values=["Chrome", "Firefox", "Safari"],
                top_freqs=[0.6, 0.25, 0.15],
                type_mix={"string": 1.0},
            ),
            JsonFieldInfo(
                key_path="code",
                value_type="mixed",
                presence_rate=0.6,
                distinct_count=5_000,
                type_mix={"string": 0.55, "number": 0.45},
                avg_length=8.0,
                numeric_quantiles=[
                    0.0,
                    100.0,
                    200.0,
                    300.0,
                    400.0,
                    500.0,
                    600.0,
                    700.0,
                    800.0,
                    900.0,
                    1000.0,
                ],
            ),
            JsonFieldInfo(
                key_path="device.os",
                value_type="string",
                presence_rate=0.4,
                distinct_count=2,
                top_values=["ios", "android"],
                top_freqs=[0.5, 0.5],
                type_mix={"string": 1.0},
            ),
        ],
    )


class TestStructuralJsonGenerator:
    @pytest.fixture
    def rows(self):
        gen = StructuralJsonGenerator(make_schema())
        values = gen.generate(N, rng=derive_rng(1, "json", 0))
        return [json.loads(v) for v in values]

    def test_presence_rates_top_level_faithful(self, rows):
        browser_rate = sum("browser" in r for r in rows) / N
        code_rate = sum("code" in r for r in rows) / N
        assert browser_rate == pytest.approx(0.95, abs=0.01)
        assert code_rate == pytest.approx(0.6, abs=0.01)

    def test_nested_presence_is_random_not_profiled(self, rows):
        """device.os has a profiled presence of 0.4, but nested paths are
        random: presence follows the fixed nested rate, not the profile."""
        os_rate = sum("device" in r and "os" in r["device"] for r in rows) / N
        assert os_rate == pytest.approx(0.5, abs=0.02)

    def test_type_polymorphism_reproduced(self, rows):
        """'code' must appear as string on ~55% of rows, number on ~45% —
        the polymorphism observed in real event data, not collapsed."""
        codes = [r["code"] for r in rows if "code" in r]
        str_share = sum(isinstance(c, str) for c in codes) / len(codes)
        num_share = sum(
            isinstance(c, (int, float)) and not isinstance(c, bool) for c in codes
        ) / len(codes)
        assert str_share == pytest.approx(0.55, abs=0.02)
        assert num_share == pytest.approx(0.45, abs=0.02)

    def test_top_value_frequencies(self, rows):
        browsers = [r["browser"] for r in rows if "browser" in r]
        chrome = sum(b == "Chrome" for b in browsers) / len(browsers)
        assert chrome == pytest.approx(0.6, abs=0.02)

    def test_nested_structure_kept_values_random(self, rows):
        """Nested key structure survives; values are random strings (not the
        profiled top_values) of the discovered type."""
        nested_values = {r["device"]["os"] for r in rows if "device" in r}
        assert nested_values  # structure produced
        assert all(isinstance(v, str) for v in nested_values)
        # random generation → far more variety than the 2 profiled values
        assert len(nested_values) > 10

    def test_numeric_path_within_quantile_range(self, rows):
        nums = [r["code"] for r in rows if "code" in r and isinstance(r["code"], (int, float))]
        assert min(nums) >= 0.0
        assert max(nums) <= 1000.0

    def test_deterministic(self):
        gen = StructuralJsonGenerator(make_schema())
        a = gen.generate(500, rng=derive_rng(9, "json", 0))
        b = gen.generate(500, rng=derive_rng(9, "json", 0))
        assert list(a) == list(b)


@dataclass
class _FakeStats:
    total_api_calls: int = 1
    total_prompt_tokens: int = 500
    total_completion_tokens: int = 800
    failed_batches: int = 0
    model: str = "fake"


class _FakeLLM:
    """Stub LLMJsonGenerator: counts calls, returns canned templates."""

    def __init__(self, templates: list[dict] | None = None, fail: bool = False):
        self.calls = 0
        self.fail = fail
        self._templates = templates or [
            {"browser": "Chrome", "code": "C-1", "campaign": "spring-sale"},
            {"browser": "Safari", "code": 42, "device": {"os": "ios"}, "campaign": "retargeting"},
        ]

    def generate_json_column(self, schema, num_rows, context_df=None, few_shot_samples=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("api down")
        out = [json.dumps(self._templates[i % len(self._templates)]) for i in range(num_rows)]
        return pd.Series(out), _FakeStats()


class TestTemplateJsonGenerator:
    def test_single_llm_call_regardless_of_rows(self):
        llm = _FakeLLM()
        gen = TemplateJsonGenerator(make_schema(), llm)
        for batch in range(5):
            gen.generate(10_000, rng=derive_rng(1, "json", batch))
        assert llm.calls == 1  # O(1) per column, not O(rows)

    def test_profiled_slots_mutated_extras_kept(self):
        llm = _FakeLLM()
        gen = TemplateJsonGenerator(make_schema(), llm)
        rows = [json.loads(v) for v in gen.generate(5_000, rng=derive_rng(2, "j", 0))]

        # non-profiled key from the LLM template survives (semantic extras)
        assert all("campaign" in r for r in rows)
        assert {r["campaign"] for r in rows} == {"spring-sale", "retargeting"}

        # profiled slot values are re-sampled from the profile, not frozen:
        # template browsers were only Chrome/Safari, profile includes Firefox
        browsers = {r["browser"] for r in rows}
        assert "Firefox" in browsers

    def test_distributions_preserved_through_templates(self):
        llm = _FakeLLM()
        gen = TemplateJsonGenerator(make_schema(), llm)
        rows = [json.loads(v) for v in gen.generate(N, rng=derive_rng(3, "j", 0))]
        browsers = [r["browser"] for r in rows]
        assert sum(b == "Chrome" for b in browsers) / len(browsers) == pytest.approx(
            0.6,
            abs=0.02,
        )

    def test_fallback_to_structural_on_llm_failure(self):
        llm = _FakeLLM(fail=True)
        gen = TemplateJsonGenerator(make_schema(), llm)
        values = gen.generate(1_000, rng=derive_rng(4, "j", 0))
        rows = [json.loads(v) for v in values]
        rate = sum("browser" in r for r in rows) / len(rows)
        assert rate == pytest.approx(0.95, abs=0.02)

    def test_fallback_on_unparseable_templates(self):
        class _GarbageLLM(_FakeLLM):
            def generate_json_column(self, schema, num_rows, **kw):
                self.calls += 1
                return pd.Series(["not json"] * num_rows), _FakeStats()

        gen = TemplateJsonGenerator(make_schema(), _GarbageLLM())
        values = gen.generate(100, rng=derive_rng(5, "j", 0))
        assert all(json.loads(v) is not None for v in values)
