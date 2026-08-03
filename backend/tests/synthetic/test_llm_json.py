"""
Unit tests for LLMJsonGenerator — prompt building, validation, batch generation.

OpenAI is mocked — no real API calls.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pandas as pd

from app.connectors.snowflake.llm_json import (
    GenerationStats,
    LLMJsonGenerator,
    _build_system_message,
    _build_user_message,
    _compute_batch_ranges,
    _select_context_columns,
    _validate_object,
)

# ---------------------------------------------------------------------------
# Minimal stubs matching JsonColumnSchema / JsonFieldInfo
# ---------------------------------------------------------------------------


@dataclass
class FakeJsonFieldInfo:
    key_path: str
    value_type: str
    presence_rate: float = 1.0
    distinct_count: int = 10
    top_values: list[str] = field(default_factory=list)
    top_freqs: list[float] = field(default_factory=list)


@dataclass
class FakeJsonColumnSchema:
    column_name: str
    total_json_rows: int
    fields: list[FakeJsonFieldInfo]

    @property
    def virtual_col_prefix(self) -> str:
        return f"{self.column_name}__"

    def virtual_col_name(self, key_path: str) -> str:
        return self.virtual_col_prefix + key_path.replace(".", "__")


def _make_properties_schema() -> FakeJsonColumnSchema:
    return FakeJsonColumnSchema(
        column_name="properties",
        total_json_rows=10000,
        fields=[
            FakeJsonFieldInfo(
                key_path="browser",
                value_type="string",
                presence_rate=1.0,
                distinct_count=5,
                top_values=["Chrome", "Safari", "Firefox"],
                top_freqs=[0.45, 0.30, 0.15],
            ),
            FakeJsonFieldInfo(
                key_path="os",
                value_type="string",
                presence_rate=1.0,
                distinct_count=4,
                top_values=["macOS", "Windows", "iOS"],
                top_freqs=[0.40, 0.35, 0.15],
            ),
            FakeJsonFieldInfo(
                key_path="utm.source",
                value_type="string",
                presence_rate=0.85,
                distinct_count=20,
                top_values=["google", "facebook"],
                top_freqs=[0.50, 0.20],
            ),
            FakeJsonFieldInfo(
                key_path="screen_width",
                value_type="number",
                presence_rate=0.95,
                distinct_count=100,
                top_values=["1440", "375", "1920"],
                top_freqs=[0.3, 0.25, 0.2],
            ),
            FakeJsonFieldInfo(
                key_path="is_mobile",
                value_type="boolean",
                presence_rate=0.90,
                distinct_count=2,
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Prompt building tests
# ---------------------------------------------------------------------------


class TestBuildUserMessage:
    def test_basic_schema(self):
        schema = _make_properties_schema()
        msg = _build_user_message(schema, 10, None, None)
        assert "Generate 10 JSON objects" in msg
        assert "browser" in msg
        assert "os" in msg
        assert "utm.source" in msg
        assert "screen_width" in msg
        assert "100% present" in msg
        assert "85% present" in msg

    def test_with_top_values(self):
        schema = _make_properties_schema()
        msg = _build_user_message(schema, 5, None, None)
        assert '"Chrome" (45%)' in msg
        assert '"Safari" (30%)' in msg

    def test_with_few_shot(self):
        schema = _make_properties_schema()
        samples = [
            {"browser": "Chrome", "os": "macOS", "screen_width": 1440},
            {"browser": "Safari", "os": "iOS", "screen_width": 375},
        ]
        msg = _build_user_message(schema, 5, None, samples)
        assert "Examples:" in msg
        assert '"Chrome"' in msg

    def test_without_few_shot(self):
        schema = _make_properties_schema()
        msg = _build_user_message(schema, 5, None, None)
        assert "Examples:" not in msg

    def test_with_context(self):
        schema = _make_properties_schema()
        ctx = pd.DataFrame(
            {
                "country": ["US", "JP", "US", "JP", "US"],
                "plan": ["enterprise", "starter", "enterprise", "starter", "enterprise"],
            }
        )
        msg = _build_user_message(schema, 5, ctx, None)
        assert "Context" in msg
        assert "country=US" in msg
        assert "plan=starter" in msg

    def test_without_context(self):
        schema = _make_properties_schema()
        msg = _build_user_message(schema, 5, None, None)
        assert "Context" not in msg

    def test_nested_keys_use_dot_notation(self):
        schema = _make_properties_schema()
        msg = _build_user_message(schema, 5, None, None)
        assert "utm.source" in msg
        assert "utm__source" not in msg


class TestBuildSystemMessage:
    def test_contains_json_instruction(self):
        msg = _build_system_message()
        assert "rows" in msg
        assert "JSON" in msg


# ---------------------------------------------------------------------------
# Context column selection tests
# ---------------------------------------------------------------------------


class TestSelectContextColumns:
    def test_excludes_id_columns(self):
        df = pd.DataFrame(
            {
                "user_id": list(range(10)),
                "country": ["US", "JP"] * 5,
                "plan": ["a", "b"] * 5,
            }
        )
        cols = _select_context_columns(df)
        assert "user_id" not in cols
        assert "country" in cols

    def test_excludes_high_cardinality(self):
        df = pd.DataFrame(
            {
                "email": [f"user{i}@example.com" for i in range(100)],
                "country": ["US"] * 50 + ["JP"] * 50,
            }
        )
        cols = _select_context_columns(df)
        assert "email" not in cols
        assert "country" in cols

    def test_max_5_columns(self):
        data = {f"col_{i}": ["a", "b"] * 5 for i in range(10)}
        df = pd.DataFrame(data)
        cols = _select_context_columns(df)
        assert len(cols) <= 5

    def test_empty_df(self):
        df = pd.DataFrame()
        cols = _select_context_columns(df)
        assert cols == []

    def test_all_id_columns(self):
        df = pd.DataFrame({"user_id": [1, 2], "event_id": [3, 4], "id": [5, 6]})
        cols = _select_context_columns(df)
        assert cols == []


# ---------------------------------------------------------------------------
# Validation tests
# ---------------------------------------------------------------------------


class TestValidateObject:
    def setup_method(self):
        self.schema = _make_properties_schema()

    def test_valid_object(self):
        obj = {"browser": "Chrome", "os": "macOS", "screen_width": 1440, "is_mobile": False}
        assert _validate_object(obj, self.schema) is True

    def test_non_dict_rejected(self):
        assert _validate_object(["not", "a", "dict"], self.schema) is False

    def test_null_rejected(self):
        assert _validate_object(None, self.schema) is False

    def test_missing_optional_field_accepted(self):
        obj = {"browser": "Chrome"}
        assert _validate_object(obj, self.schema) is True

    def test_wrong_number_type_rejected(self):
        obj = {"browser": "Chrome", "screen_width": "not_a_number"}
        assert _validate_object(obj, self.schema) is False

    def test_valid_number_as_string(self):
        obj = {"browser": "Chrome", "screen_width": "1440"}
        assert _validate_object(obj, self.schema) is True

    def test_boolean_field_valid(self):
        obj = {"is_mobile": True}
        assert _validate_object(obj, self.schema) is True

    def test_boolean_field_wrong_type(self):
        obj = {"is_mobile": "yes"}
        assert _validate_object(obj, self.schema) is False

    def test_nested_key_valid(self):
        obj = {"utm": {"source": "google"}}
        assert _validate_object(obj, self.schema) is True

    def test_empty_dict_accepted(self):
        assert _validate_object({}, self.schema) is True


# ---------------------------------------------------------------------------
# Batch range computation
# ---------------------------------------------------------------------------


class TestComputeBatchRanges:
    def test_exact_division(self):
        ranges = _compute_batch_ranges(100, 50)
        assert ranges == [(0, 50), (50, 100)]

    def test_remainder(self):
        ranges = _compute_batch_ranges(120, 50)
        assert ranges == [(0, 50), (50, 100), (100, 120)]

    def test_smaller_than_batch(self):
        ranges = _compute_batch_ranges(10, 50)
        assert ranges == [(0, 10)]

    def test_zero_rows(self):
        ranges = _compute_batch_ranges(0, 50)
        assert ranges == []


# ---------------------------------------------------------------------------
# Batch generation tests (mocked OpenAI)
# ---------------------------------------------------------------------------


def _make_openai_response(rows: list[dict], prompt_tokens: int = 100, completion_tokens: int = 200):
    """Build a mock OpenAI ChatCompletion response."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = json.dumps({"rows": rows})
    mock_response.usage = MagicMock()
    mock_response.usage.prompt_tokens = prompt_tokens
    mock_response.usage.completion_tokens = completion_tokens
    return mock_response


class TestGenerateBatches:
    @patch("app.connectors.snowflake.llm_json.OpenAI")
    def test_single_batch(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        rows = [{"browser": "Chrome", "os": "macOS"} for _ in range(5)]
        mock_client.chat.completions.create.return_value = _make_openai_response(rows)

        gen = LLMJsonGenerator(api_key="test-key", batch_size=50)
        gen._client = mock_client

        schema = _make_properties_schema()
        series, stats = gen.generate_json_column(schema, num_rows=5)

        assert len(series) == 5
        assert stats.total_api_calls == 1
        assert stats.total_prompt_tokens == 100
        assert stats.total_completion_tokens == 200
        assert stats.failed_batches == 0

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    def test_multiple_batches(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        rows_50 = [{"browser": "Chrome"} for _ in range(50)]
        rows_20 = [{"browser": "Safari"} for _ in range(20)]
        mock_client.chat.completions.create.side_effect = [
            _make_openai_response(rows_50),
            _make_openai_response(rows_50),
            _make_openai_response(rows_20),
        ]

        gen = LLMJsonGenerator(api_key="test-key", batch_size=50)
        gen._client = mock_client

        schema = _make_properties_schema()
        series, stats = gen.generate_json_column(schema, num_rows=120)

        assert len(series) == 120
        assert stats.total_api_calls == 3

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    @patch("app.connectors.snowflake.llm_json.time.sleep")
    def test_retry_on_malformed_response(self, mock_sleep, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        bad_response = MagicMock()
        bad_response.choices = [MagicMock()]
        bad_response.choices[0].message.content = "not valid json"
        bad_response.usage = MagicMock()
        bad_response.usage.prompt_tokens = 50
        bad_response.usage.completion_tokens = 10

        good_rows = [{"browser": "Chrome"} for _ in range(5)]
        good_response = _make_openai_response(good_rows)

        mock_client.chat.completions.create.side_effect = [bad_response, good_response]

        gen = LLMJsonGenerator(api_key="test-key", batch_size=50)
        gen._client = mock_client

        schema = _make_properties_schema()
        series, stats = gen.generate_json_column(schema, num_rows=5)

        assert len(series) == 5
        assert stats.failed_batches == 0
        assert stats.total_api_calls == 2

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    @patch("app.connectors.snowflake.llm_json.time.sleep")
    def test_retry_exhausted(self, mock_sleep, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        bad_response = MagicMock()
        bad_response.choices = [MagicMock()]
        bad_response.choices[0].message.content = "garbage"
        bad_response.usage = MagicMock()
        bad_response.usage.prompt_tokens = 50
        bad_response.usage.completion_tokens = 10

        mock_client.chat.completions.create.return_value = bad_response

        gen = LLMJsonGenerator(api_key="test-key", batch_size=50)
        gen._client = mock_client

        schema = _make_properties_schema()
        series, stats = gen.generate_json_column(schema, num_rows=5)

        assert len(series) == 5
        assert all(v is None for v in series)
        assert stats.failed_batches == 1

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    def test_tracks_token_usage(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        rows = [{"browser": "Chrome"} for _ in range(50)]
        mock_client.chat.completions.create.side_effect = [
            _make_openai_response(rows, prompt_tokens=150, completion_tokens=300),
            _make_openai_response(rows, prompt_tokens=150, completion_tokens=300),
        ]

        gen = LLMJsonGenerator(api_key="test-key", batch_size=50, max_concurrent=1)
        gen._client = mock_client

        schema = _make_properties_schema()
        _series, stats = gen.generate_json_column(schema, num_rows=100)

        assert stats.total_prompt_tokens == 300
        assert stats.total_completion_tokens == 600

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    def test_zero_rows(self, MockOpenAI):
        gen = LLMJsonGenerator(api_key="test-key")
        schema = _make_properties_schema()
        series, stats = gen.generate_json_column(schema, num_rows=0)
        assert len(series) == 0
        assert stats.total_api_calls == 0

    @patch("app.connectors.snowflake.llm_json.OpenAI")
    def test_output_contains_json_strings(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        rows = [{"browser": "Chrome", "os": "macOS"} for _ in range(3)]
        mock_client.chat.completions.create.return_value = _make_openai_response(rows)

        gen = LLMJsonGenerator(api_key="test-key")
        gen._client = mock_client

        schema = _make_properties_schema()
        series, _ = gen.generate_json_column(schema, num_rows=3)

        for val in series:
            assert val is not None
            parsed = json.loads(val)
            assert isinstance(parsed, dict)


# ---------------------------------------------------------------------------
# GenerationStats
# ---------------------------------------------------------------------------


class TestGenerationStats:
    def test_defaults(self):
        stats = GenerationStats()
        assert stats.total_prompt_tokens == 0
        assert stats.total_completion_tokens == 0
        assert stats.total_api_calls == 0
        assert stats.failed_batches == 0
        assert stats.model == ""
