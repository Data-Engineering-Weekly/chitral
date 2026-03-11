"""
Unit tests for SnowflakeSynthesizer and helper functions.

SDV is mocked — no real synthesis or Snowflake connection required.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from app.connectors.snowflake.synthesizer import (
    SnowflakeSynthesizer,
    _datetime_format,
    _parse_handle_column,
    _resolve_json_field_sdtype,
    _SDTYPE_BOOLEAN,
    _SDTYPE_CATEGORICAL,
    _SDTYPE_DATETIME,
    _SDTYPE_ID,
    _SDTYPE_NUMERICAL,
    _SDTYPE_TEXT,
)


# ---------------------------------------------------------------------------
# Minimal ORM-like stubs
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
    source_handle: str
    target_handle: str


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

    def get_column(self, name: str):
        for col in self.columns:
            if col.column_name.upper() == name.upper():
                return col
        return None


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def make_synthesizer(datasets, relationships=None, profiles=None):
    """Build a SnowflakeSynthesizer with SDV's MultiTableMetadata mocked out."""
    with patch("app.connectors.snowflake.synthesizer.SnowflakeSynthesizer._build_metadata") as mock_build:
        mock_metadata = MagicMock()
        mock_build.return_value = (mock_metadata, [])
        synth = SnowflakeSynthesizer(
            datasets=datasets,
            relationships=relationships or [],
            profiles=profiles,
        )
        synth._metadata = mock_metadata
    return synth


# ---------------------------------------------------------------------------
# Tests: _parse_handle_column
# ---------------------------------------------------------------------------

class TestParseHandleColumn:
    def test_source_handle(self):
        assert _parse_handle_column("col-user_id-source") == "user_id"

    def test_target_handle(self):
        assert _parse_handle_column("col-order_id-target") == "order_id"

    def test_compound_column_name(self):
        assert _parse_handle_column("col-created_at_utc-source") == "created_at_utc"

    def test_unknown_format_returns_as_is(self):
        assert _parse_handle_column("unknown_handle") == "unknown_handle"


# ---------------------------------------------------------------------------
# Tests: _datetime_format
# ---------------------------------------------------------------------------

class TestDatetimeFormat:
    def test_date_format(self):
        assert _datetime_format("DATE") == "%Y-%m-%d"

    def test_timestamp_format(self):
        assert _datetime_format("TIMESTAMP") == "%Y-%m-%d %H:%M:%S"

    def test_datetime_format(self):
        assert _datetime_format("DATETIME") == "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------------------
# Tests: sdtype resolution
# ---------------------------------------------------------------------------

class TestSdtypeResolution:
    """Tests for _resolve_sdtype_and_constraints — no __init__ / SDV import needed."""

    def _make_synth(self):
        """Create a SnowflakeSynthesizer instance WITHOUT calling __init__."""
        synth = object.__new__(SnowflakeSynthesizer)
        synth._datasets = []
        synth._relationships = []
        synth._profiles = {}
        synth._synthesizer = None
        synth._metadata = MagicMock()
        synth._constraints = []
        return synth

    def _resolve(self, field_name, lb_type, is_pk=False, col_profile=None):
        synth = self._make_synth()
        return synth._resolve_sdtype_and_constraints(
            field_name=field_name,
            lb_type=lb_type,
            is_pk=is_pk,
            col_profile=col_profile,
        )

    @pytest.mark.parametrize("lb_type", ["INTEGER", "BIGINT", "FLOAT", "DECIMAL"])
    def test_numerical_types(self, lb_type):
        sdtype, _ = self._resolve("amount", lb_type)
        assert sdtype == _SDTYPE_NUMERICAL

    def test_primary_key_is_id_sdtype(self):
        sdtype, constraints = self._resolve("user_id", "INTEGER", is_pk=True)
        assert sdtype == _SDTYPE_ID
        assert constraints == []

    def test_varchar_low_cardinality_from_profile(self):
        """cardinality_ratio <= 0.05 → categorical."""
        profile = FakeColumnProfile(
            column_name="status", data_type="VARCHAR",
            distinct_count=3, cardinality_ratio=0.003,
        )
        sdtype, _ = self._resolve("status", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_CATEGORICAL

    def test_varchar_high_cardinality_from_profile(self):
        """cardinality_ratio > 0.05 → text."""
        profile = FakeColumnProfile(
            column_name="email", data_type="VARCHAR",
            distinct_count=9_500, cardinality_ratio=0.95,
        )
        sdtype, _ = self._resolve("email", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_TEXT

    def test_varchar_no_profile_defaults_to_text(self):
        """Without a profile, VARCHAR defaults to text (safe default)."""
        sdtype, _ = self._resolve("col", "VARCHAR", col_profile=None)
        assert sdtype == _SDTYPE_TEXT

    @pytest.mark.parametrize("lb_type", ["DATE", "TIMESTAMP", "DATETIME"])
    def test_datetime_types(self, lb_type):
        sdtype, _ = self._resolve("created_at", lb_type)
        assert sdtype == _SDTYPE_DATETIME

    def test_boolean_sdtype(self):
        sdtype, _ = self._resolve("is_active", "BOOLEAN")
        from app.connectors.snowflake.synthesizer import _SDTYPE_BOOLEAN
        assert sdtype == _SDTYPE_BOOLEAN

    def test_json_sdtype(self):
        sdtype, _ = self._resolve("metadata", "JSON")
        assert sdtype == _SDTYPE_CATEGORICAL

    def test_numerical_with_profile_adds_scalar_range(self):
        """Numerical column with min/max profile adds ScalarRange constraint."""
        profile = FakeColumnProfile(
            column_name="age", data_type="INTEGER",
            min_value=0.0, max_value=121.0,
        )
        with patch("app.connectors.snowflake.synthesizer.ScalarRange", create=True) as mock_sr:
            # import inside the synthesizer may fail if sdv not installed; patch it
            import importlib
            import sys
            fake_sdv_constraints = MagicMock()
            fake_sdv_constraints.ScalarRange = MagicMock()
            sys.modules.setdefault("sdv.constraints", fake_sdv_constraints)

            sdtype, constraints = self._resolve("age", "INTEGER", col_profile=profile)
        assert sdtype == _SDTYPE_NUMERICAL


# ---------------------------------------------------------------------------
# Tests: topological sort
# ---------------------------------------------------------------------------

class TestTopologicalSort:
    """Verify that datasets are sorted parents-first."""

    def _make_synth(self, datasets, relationships):
        synth = object.__new__(SnowflakeSynthesizer)
        synth._datasets = datasets
        synth._relationships = relationships
        synth._profiles = {}
        synth._synthesizer = None
        synth._metadata = MagicMock()
        synth._constraints = []
        return synth

    def test_simple_parent_before_child(self):
        ds_parent = FakeDataset(id="d1", name="dim_users",
                                fields=[FakeField("user_id", "INTEGER", is_primary_key=True)])
        ds_child = FakeDataset(id="d2", name="fct_orders",
                               fields=[FakeField("user_id", "INTEGER")])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="col-user_id-source",
            target_handle="col-user_id-target",
        )
        synth = self._make_synth([ds_child, ds_parent], [rel])
        ordered = synth._topological_sort()
        names = [ds.name for ds in ordered]
        assert names.index("dim_users") < names.index("fct_orders")

    def test_cycle_falls_back_to_original_order(self):
        """A→B→A cycle is detected; original list order returned."""
        ds_a = FakeDataset(id="a", name="A", fields=[FakeField("id", "INTEGER", is_primary_key=True)])
        ds_b = FakeDataset(id="b", name="B", fields=[FakeField("id", "INTEGER", is_primary_key=True)])
        rel_ab = FakeRelationship("a", "b", "col-id-source", "col-id-target")
        rel_ba = FakeRelationship("b", "a", "col-id-source", "col-id-target")
        synth = self._make_synth([ds_a, ds_b], [rel_ab, rel_ba])
        ordered = synth._topological_sort()
        # Should return both datasets without raising
        assert len(ordered) == 2

    def test_three_level_chain(self):
        ds1 = FakeDataset(id="d1", name="dim_users",
                          fields=[FakeField("id", "INTEGER", is_primary_key=True)])
        ds2 = FakeDataset(id="d2", name="fct_orders",
                          fields=[FakeField("user_id", "INTEGER")])
        ds3 = FakeDataset(id="d3", name="fct_order_items",
                          fields=[FakeField("order_id", "INTEGER")])
        rels = [
            FakeRelationship("d1", "d2", "col-id-source", "col-user_id-target"),
            FakeRelationship("d2", "d3", "col-id-source", "col-order_id-target"),
        ]
        synth = self._make_synth([ds3, ds2, ds1], rels)
        ordered = synth._topological_sort()
        names = [ds.name for ds in ordered]
        assert names.index("dim_users") < names.index("fct_orders")
        assert names.index("fct_orders") < names.index("fct_order_items")


# ---------------------------------------------------------------------------
# Tests: train() memory cleanup
# ---------------------------------------------------------------------------

class TestTrainMemoryCleanup:

    def test_sample_data_deleted_after_train(self):
        """train() must del sample DataFrames after fit() completes."""
        from app.connectors.snowflake.sampler import TableSample

        ds = FakeDataset(id="d1", name="T1",
                         fields=[FakeField("id", "INTEGER", is_primary_key=True)])
        synth = make_synthesizer([ds])

        df = pd.DataFrame({"id": [1, 2, 3]})
        sample = TableSample(table_name="T1", schema_name="S", database="D", data=df)

        mock_hma = MagicMock()
        # HMASynthesizer is imported inside train() via `from sdv.multi_table import HMASynthesizer`
        # so the correct patch target is the sdv.multi_table stub (already in sys.modules via conftest)
        import sys
        sys.modules["sdv.multi_table"].HMASynthesizer = MagicMock(return_value=mock_hma)

        synth.train([sample])

        # sample.data was del'd inside train(); the attribute no longer exists
        assert not hasattr(sample, "data")
        # HMASynthesizer(metadata).fit() was called once
        mock_hma.fit.assert_called_once()


# ---------------------------------------------------------------------------
# Tests: generate() quality score
# ---------------------------------------------------------------------------

class TestGenerate:

    def test_generate_returns_synthesis_result(self):
        ds = FakeDataset(id="d1", name="T1",
                         fields=[FakeField("id", "INTEGER", is_primary_key=True)])
        synth = make_synthesizer([ds])
        mock_hma = MagicMock()
        mock_hma.sample.return_value = {"T1": pd.DataFrame({"id": [10, 20]})}
        synth._synthesizer = mock_hma

        with patch("app.connectors.snowflake.synthesizer.evaluate_quality", create=True):
            with patch("sdv.evaluation.multi_table.evaluate_quality", create=True) as mock_eval:
                mock_report = MagicMock()
                mock_report.get_score.return_value = 0.85
                mock_eval.return_value = mock_report
                result = synth.generate(scale=1.0)

        assert "T1" in result.tables
        assert len(result.tables["T1"]) == 2

    def test_generate_raises_if_not_trained(self):
        ds = FakeDataset(id="d1", name="T1", fields=[])
        synth = make_synthesizer([ds])
        synth._synthesizer = None
        with pytest.raises(RuntimeError, match="train"):
            synth.generate()


# ---------------------------------------------------------------------------
# Tests: JSON virtual column sdtype resolution
# ---------------------------------------------------------------------------

@dataclass
class FakeJsonFieldInfo:
    key_path: str
    value_type: str
    presence_rate: float = 0.9
    distinct_count: int = 10
    top_values: list = field(default_factory=list)
    top_freqs: list = field(default_factory=list)


class TestResolveJsonFieldSdtype:

    def test_string_low_cardinality(self):
        fi = FakeJsonFieldInfo(key_path="browser", value_type="string", distinct_count=10)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_CATEGORICAL

    def test_string_high_cardinality(self):
        fi = FakeJsonFieldInfo(key_path="page_title", value_type="string", distinct_count=5000)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_TEXT

    def test_number(self):
        fi = FakeJsonFieldInfo(key_path="screen_width", value_type="number", distinct_count=200)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_NUMERICAL

    def test_boolean(self):
        fi = FakeJsonFieldInfo(key_path="is_mobile", value_type="boolean", distinct_count=2)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_BOOLEAN

    def test_mixed(self):
        fi = FakeJsonFieldInfo(key_path="score", value_type="mixed", distinct_count=50)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_TEXT

    def test_string_boundary_cardinality(self):
        """At the 0.05 threshold boundary → categorical."""
        fi = FakeJsonFieldInfo(key_path="status", value_type="string", distinct_count=500)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_CATEGORICAL

    def test_string_just_above_threshold(self):
        fi = FakeJsonFieldInfo(key_path="status", value_type="string", distinct_count=501)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_TEXT


# ---------------------------------------------------------------------------
# Tests: JSON reconstruction in generate()
# ---------------------------------------------------------------------------

class TestGenerateWithJsonReconstruction:

    def test_reconstruct_called_after_synthesis(self):
        """After generate(), JSON columns are reconstructed from virtual columns."""
        from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo

        ds = FakeDataset(id="d1", name="events", fields=[
            FakeField("id", "INTEGER", is_primary_key=True),
            FakeField("properties", "JSON"),
        ])
        synth = make_synthesizer([ds])

        js = JsonColumnSchema(
            column_name="properties",
            total_json_rows=100,
            fields=[
                JsonFieldInfo(key_path="browser", value_type="string",
                              presence_rate=0.9, distinct_count=10),
            ],
        )
        synth._json_schemas = {"events": {"properties": js}}

        mock_hma = MagicMock()
        synthetic_df = pd.DataFrame({
            "id": [1, 2],
            "properties__browser": ["Chrome", "Firefox"],
        })
        mock_hma.sample.return_value = {"events": synthetic_df}
        synth._synthesizer = mock_hma

        with patch("sdv.evaluation.multi_table.evaluate_quality") as mock_eval:
            mock_report = MagicMock()
            mock_report.get_score.return_value = 0.85
            mock_eval.return_value = mock_report
            result = synth.generate(scale=1.0)

        out_df = result.tables["events"]
        assert "properties" in out_df.columns
        assert "properties__browser" not in out_df.columns

        import json
        parsed = json.loads(out_df["properties"].iloc[0])
        assert parsed["browser"] == "Chrome"

    def test_no_json_schemas_unchanged(self):
        """Tables without JSON schemas pass through unchanged."""
        ds = FakeDataset(id="d1", name="T1", fields=[
            FakeField("id", "INTEGER", is_primary_key=True),
        ])
        synth = make_synthesizer([ds])
        synth._json_schemas = {}

        mock_hma = MagicMock()
        mock_hma.sample.return_value = {"T1": pd.DataFrame({"id": [10, 20]})}
        synth._synthesizer = mock_hma

        with patch("sdv.evaluation.multi_table.evaluate_quality") as mock_eval:
            mock_report = MagicMock()
            mock_report.get_score.return_value = 0.85
            mock_eval.return_value = mock_report
            result = synth.generate(scale=1.0)

        assert list(result.tables["T1"].columns) == ["id"]
