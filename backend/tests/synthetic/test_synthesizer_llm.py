"""
Integration tests for SDVSynthesizer with LLM JSON generation.

Verifies that the LLM generator is properly integrated: virtual columns are
skipped in metadata, few-shot samples are preserved, and LLM-generated JSON
is merged into the final DataFrames.

SDV and OpenAI are both mocked.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from app.connectors.base import ConnectorError
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
from app.connectors.snowflake.synthesizer import SDVSynthesizer


# ---------------------------------------------------------------------------
# ORM-like stubs (same as test_synthesizer.py)
# ---------------------------------------------------------------------------

@dataclass
class FakeField:
    name: str
    data_type: str
    is_primary_key: bool = False
    ai_synonyms: list = field(default_factory=list)


@dataclass
class FakeDataset:
    id: str
    name: str
    fields: list


@dataclass
class FakeRelationship:
    source_id: str
    target_id: str
    source_handle: str = ""
    target_handle: str = ""
    column_pairs: list = field(default_factory=list)
    source_column: str = ""
    target_column: str = ""


@dataclass
class FakeColumnProfile:
    column_name: str
    data_type: str
    total_rows: int = 1000
    null_count: int = 0
    null_rate: float = 0.0
    distinct_count: int = 10
    cardinality_ratio: float = 0.01
    min_value: float | None = None
    max_value: float | None = None
    mean_value: float | None = None
    stddev_value: float | None = None
    top_categories: list = field(default_factory=list)
    top_category_freqs: list = field(default_factory=list)
    min_datetime: str | None = None
    max_datetime: str | None = None


@dataclass
class FakeTableProfile:
    table_name: str
    schema_name: str = "SCH"
    database: str = "DB"
    total_rows: int = 1000
    columns: list = field(default_factory=list)
    json_schemas: dict = field(default_factory=dict)

    def get_column(self, name: str):
        for col in self.columns:
            if col.column_name.upper() == name.upper():
                return col
        return None


@dataclass
class FakeTableSample:
    table_name: str
    schema_name: str = "SCH"
    database: str = "DB"
    data: pd.DataFrame = field(default_factory=pd.DataFrame)
    json_schemas: dict = field(default_factory=dict)
    json_samples: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_json_schema() -> JsonColumnSchema:
    return JsonColumnSchema(
        column_name="properties",
        total_json_rows=1000,
        fields=[
            JsonFieldInfo(
                key_path="browser",
                value_type="string",
                presence_rate=1.0,
                distinct_count=5,
                top_values=["Chrome", "Safari"],
                top_freqs=[0.6, 0.4],
            ),
            JsonFieldInfo(
                key_path="screen_width",
                value_type="number",
                presence_rate=0.95,
                distinct_count=100,
            ),
        ],
    )


def _make_dataset_with_json():
    return FakeDataset(
        id="ds1",
        name="events",
        fields=[
            FakeField(name="event_id", data_type="VARCHAR", is_primary_key=True),
            FakeField(name="user_id", data_type="VARCHAR"),
            FakeField(name="properties", data_type="VARIANT"),
        ],
    )


def _make_profile_with_json():
    js = _make_json_schema()
    return FakeTableProfile(
        table_name="events",
        columns=[
            FakeColumnProfile(column_name="event_id", data_type="VARCHAR"),
            FakeColumnProfile(column_name="user_id", data_type="VARCHAR"),
            FakeColumnProfile(
                column_name="properties",
                data_type="VARIANT",
                distinct_count=500,
                cardinality_ratio=0.5,
            ),
        ],
        json_schemas={"properties": js},
    )


def _make_mock_llm_generator():
    gen = MagicMock()
    gen._model = "gpt-4o-mini"

    from app.connectors.snowflake.llm_json import GenerationStats
    stats = GenerationStats(
        total_prompt_tokens=200,
        total_completion_tokens=400,
        total_api_calls=1,
        failed_batches=0,
        model="gpt-4o-mini",
    )

    def generate_side_effect(schema, num_rows, context_df=None, few_shot_samples=None):
        rows = [
            json.dumps({"browser": "Chrome", "screen_width": 1440})
            for _ in range(num_rows)
        ]
        return pd.Series(rows, dtype=object), stats

    gen.generate_json_column.side_effect = generate_side_effect
    return gen


def _build_synthesizer_with_mocked_metadata(datasets, relationships=None, profiles=None, llm_generator=None):
    with patch("app.connectors.snowflake.synthesizer.SDVSynthesizer._build_metadata") as mock_build:
        mock_metadata = MagicMock()
        mock_build.return_value = (mock_metadata, [])
        synth = SDVSynthesizer(
            datasets=datasets,
            relationships=relationships or [],
            profiles=profiles or [],
            llm_generator=llm_generator,
        )
    return synth


# ---------------------------------------------------------------------------
# Tests: Metadata skip behavior
# ---------------------------------------------------------------------------

class TestLLMSkipsVirtualColumns:

    def test_llm_generator_skips_virtual_columns(self):
        """When LLM generator is present, no virtual columns are registered."""
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()
        llm = _make_mock_llm_generator()

        synth = SDVSynthesizer(
            datasets=[ds],
            relationships=[],
            profiles=[profile],
            llm_generator=llm,
        )

        metadata = synth._metadata
        # add_column should NOT have been called with properties__browser or properties__screen_width
        add_column_calls = metadata.add_column.call_args_list
        col_names = [call.kwargs.get("column_name", call.args[1] if len(call.args) > 1 else None)
                     for call in add_column_calls]

        assert "properties__browser" not in col_names
        assert "properties__screen_width" not in col_names


# ---------------------------------------------------------------------------
# Tests: API key validation
# ---------------------------------------------------------------------------

class TestAPIKeyValidation:

    def test_no_llm_raises_when_json_schemas_exist(self):
        """ConnectorError raised if JSON schemas exist but no LLM generator."""
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()

        with pytest.raises(ConnectorError, match="OPENAI_API_KEY"):
            SDVSynthesizer(
                datasets=[ds],
                relationships=[],
                profiles=[profile],
                llm_generator=None,
            )

    def test_no_llm_no_error_without_json_schemas(self):
        """No error when there are no JSON columns."""
        ds = FakeDataset(
            id="ds1",
            name="users",
            fields=[
                FakeField(name="user_id", data_type="VARCHAR", is_primary_key=True),
                FakeField(name="name", data_type="VARCHAR"),
            ],
        )
        profile = FakeTableProfile(
            table_name="users",
            columns=[
                FakeColumnProfile(column_name="user_id", data_type="VARCHAR"),
                FakeColumnProfile(column_name="name", data_type="VARCHAR"),
            ],
        )

        synth = SDVSynthesizer(
            datasets=[ds],
            relationships=[],
            profiles=[profile],
            llm_generator=None,
        )
        assert synth is not None

    def test_low_cardinality_json_no_llm_no_error(self):
        """Low-cardinality JSON (no discovered schema) doesn't require LLM."""
        ds = FakeDataset(
            id="ds1",
            name="events",
            fields=[
                FakeField(name="event_id", data_type="VARCHAR", is_primary_key=True),
                FakeField(name="meta", data_type="VARIANT"),
            ],
        )
        profile = FakeTableProfile(
            table_name="events",
            columns=[
                FakeColumnProfile(column_name="event_id", data_type="VARCHAR"),
                FakeColumnProfile(
                    column_name="meta",
                    data_type="VARIANT",
                    distinct_count=10,
                    cardinality_ratio=0.01,
                ),
            ],
            json_schemas={},
        )

        synth = SDVSynthesizer(
            datasets=[ds],
            relationships=[],
            profiles=[profile],
            llm_generator=None,
        )
        assert synth is not None


# ---------------------------------------------------------------------------
# Tests: Train preserves few-shot samples
# ---------------------------------------------------------------------------

class TestTrainPreservesFewShot:

    def test_train_stores_few_shot_samples(self):
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()
        llm = _make_mock_llm_generator()

        synth = _build_synthesizer_with_mocked_metadata(
            datasets=[ds], profiles=[profile], llm_generator=llm,
        )

        sample_data = pd.DataFrame({
            "event_id": ["e1", "e2"],
            "user_id": ["u1", "u2"],
        })
        few_shot = {"properties": [{"browser": "Chrome"}, {"browser": "Safari"}]}

        sample = FakeTableSample(
            table_name="events",
            data=sample_data,
            json_samples=few_shot,
        )

        import sys
        mock_hma = MagicMock()
        sys.modules["sdv.multi_table"].HMASynthesizer = MagicMock(return_value=mock_hma)
        synth.train([sample])

        assert "events" in synth._json_few_shot
        assert len(synth._json_few_shot["events"]["properties"]) == 2


# ---------------------------------------------------------------------------
# Tests: Generate merges LLM JSON with flat data
# ---------------------------------------------------------------------------

class TestGenerateMergesLLMJson:

    def test_generate_calls_llm_and_merges(self):
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()
        llm = _make_mock_llm_generator()

        synth = _build_synthesizer_with_mocked_metadata(
            datasets=[ds], profiles=[profile], llm_generator=llm,
        )
        # Set up the json_schemas manually since we bypassed _build_metadata
        synth._json_schemas = {"events": {"properties": _make_json_schema()}}

        mock_hma = MagicMock()
        synthetic_df = pd.DataFrame({
            "event_id": ["e1", "e2", "e3"],
            "user_id": ["u1", "u2", "u3"],
        })
        mock_hma.sample.return_value = {"events": synthetic_df}
        synth._synthesizer = mock_hma

        result = synth.generate(scale=1.0)

        # Verify LLM was called
        llm.generate_json_column.assert_called_once()
        call_kwargs = llm.generate_json_column.call_args
        assert call_kwargs.kwargs["num_rows"] == 3

        # Verify output has the properties column
        out_df = result.tables["events"]
        assert "properties" in out_df.columns
        for val in out_df["properties"]:
            parsed = json.loads(val)
            assert "browser" in parsed

    def test_generate_diagnostic_warnings_include_token_usage(self):
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()
        llm = _make_mock_llm_generator()

        synth = _build_synthesizer_with_mocked_metadata(
            datasets=[ds], profiles=[profile], llm_generator=llm,
        )
        synth._json_schemas = {"events": {"properties": _make_json_schema()}}

        mock_hma = MagicMock()
        mock_hma.sample.return_value = {
            "events": pd.DataFrame({"event_id": ["e1"], "user_id": ["u1"]}),
        }
        synth._synthesizer = mock_hma

        result = synth.generate(scale=1.0)

        token_warnings = [w for w in result.diagnostic_warnings if "token" in w.lower()]
        assert len(token_warnings) >= 1
        assert "gpt-4o-mini" in token_warnings[0]

    def test_generate_drops_virtual_columns(self):
        ds = _make_dataset_with_json()
        profile = _make_profile_with_json()
        llm = _make_mock_llm_generator()

        synth = _build_synthesizer_with_mocked_metadata(
            datasets=[ds], profiles=[profile], llm_generator=llm,
        )
        synth._json_schemas = {"events": {"properties": _make_json_schema()}}

        mock_hma = MagicMock()
        synthetic_df = pd.DataFrame({
            "event_id": ["e1"],
            "user_id": ["u1"],
            "properties__browser": ["Chrome"],
            "properties__screen_width": [1440],
        })
        mock_hma.sample.return_value = {"events": synthetic_df}
        synth._synthesizer = mock_hma

        result = synth.generate(scale=1.0)
        out_df = result.tables["events"]

        assert "properties__browser" not in out_df.columns
        assert "properties__screen_width" not in out_df.columns
        assert "properties" in out_df.columns
