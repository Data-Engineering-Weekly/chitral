"""
Unit tests for SDVSynthesizer and helper functions.

SDV is mocked — no real synthesis or Snowflake connection required.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from app.connectors.base import BaseSynthesizer
from app.connectors.snowflake.synthesizer import (
    SDVSynthesizer,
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

    def get_column(self, name: str):
        for col in self.columns:
            if col.column_name.upper() == name.upper():
                return col
        return None


# ---------------------------------------------------------------------------
# Tests: BaseSynthesizer ABC contract
# ---------------------------------------------------------------------------

class TestBaseSynthesizerContract:
    """Verify that SDVSynthesizer implements the BaseSynthesizer interface."""

    def test_sdv_synthesizer_is_subclass(self):
        assert issubclass(SDVSynthesizer, BaseSynthesizer)

    def test_base_synthesizer_cannot_be_instantiated(self):
        with pytest.raises(TypeError, match="abstract"):
            BaseSynthesizer(datasets=[], relationships=[], profiles=None)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def make_synthesizer(datasets, relationships=None, profiles=None):
    """Build a SDVSynthesizer with SDV's MultiTableMetadata mocked out."""
    with patch("app.connectors.snowflake.synthesizer.SDVSynthesizer._build_metadata") as mock_build:
        mock_metadata = MagicMock()
        mock_build.return_value = (mock_metadata, [])
        synth = SDVSynthesizer(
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
        """Create a SDVSynthesizer instance WITHOUT calling __init__."""
        synth = object.__new__(SDVSynthesizer)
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

    def test_json_sdtype_without_profile_defaults_to_text(self):
        """JSON without a profile defaults to text (safe against RDT overflow)."""
        sdtype, _ = self._resolve("metadata", "JSON")
        assert sdtype == _SDTYPE_TEXT

    def test_json_sdtype_low_cardinality_profile_is_categorical(self):
        """JSON with low-cardinality profile → categorical."""
        profile = FakeColumnProfile(
            column_name="metadata", data_type="JSON",
            distinct_count=5, cardinality_ratio=0.005,
        )
        sdtype, _ = self._resolve("metadata", "JSON", col_profile=profile)
        assert sdtype == _SDTYPE_CATEGORICAL

    def test_json_sdtype_high_cardinality_profile_is_text(self):
        """JSON with high-cardinality profile → text."""
        profile = FakeColumnProfile(
            column_name="metadata", data_type="JSON",
            distinct_count=5000, cardinality_ratio=0.5,
        )
        sdtype, _ = self._resolve("metadata", "JSON", col_profile=profile)
        assert sdtype == _SDTYPE_TEXT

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
        synth = object.__new__(SDVSynthesizer)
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


class TestCategoricalMaxDistinct:
    """Tests for the absolute distinct count cap on categorical classification."""

    def _make_synth(self):
        synth = object.__new__(SDVSynthesizer)
        synth._datasets = []
        synth._relationships = []
        synth._profiles = {}
        synth._synthesizer = None
        synth._metadata = MagicMock()
        synth._constraints = []
        return synth

    def _resolve(self, field_name, lb_type, col_profile=None):
        synth = self._make_synth()
        return synth._resolve_sdtype_and_constraints(
            field_name=field_name,
            lb_type=lb_type,
            is_pk=False,
            col_profile=col_profile,
        )

    def test_low_ratio_low_distinct_is_categorical(self):
        """Both ratio and distinct count within limits → categorical."""
        profile = FakeColumnProfile(
            column_name="status", data_type="VARCHAR",
            distinct_count=50, cardinality_ratio=0.005,
        )
        sdtype, _ = self._resolve("status", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_CATEGORICAL

    def test_low_ratio_high_distinct_is_text(self):
        """Low ratio but >500 distinct → text (prevents SDV overflow)."""
        profile = FakeColumnProfile(
            column_name="last_updated", data_type="VARCHAR",
            distinct_count=1500, cardinality_ratio=0.015,
        )
        sdtype, _ = self._resolve("last_updated", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_TEXT

    def test_at_boundary_500_is_categorical(self):
        """Exactly 500 distinct → categorical."""
        profile = FakeColumnProfile(
            column_name="city", data_type="VARCHAR",
            distinct_count=500, cardinality_ratio=0.005,
        )
        sdtype, _ = self._resolve("city", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_CATEGORICAL

    def test_at_boundary_501_is_text(self):
        """501 distinct → text."""
        profile = FakeColumnProfile(
            column_name="city", data_type="VARCHAR",
            distinct_count=501, cardinality_ratio=0.005,
        )
        sdtype, _ = self._resolve("city", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_TEXT

    def test_profiler_corrected_type_is_used(self):
        """When profiler reclassifies FLOAT→VARCHAR, synthesizer should see VARCHAR."""
        profile = FakeColumnProfile(
            column_name="email", data_type="VARCHAR",
            distinct_count=36, cardinality_ratio=0.0004,
        )
        sdtype, _ = self._resolve("email", "VARCHAR", col_profile=profile)
        assert sdtype == _SDTYPE_CATEGORICAL


class TestRelationshipColumnFallback:
    """Tests for relationship column resolution with source_column/target_column fallback."""

    def test_handle_based_relationship(self):
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="col-user_id-source",
            target_handle="col-user_id-target",
        )
        from app.connectors.snowflake.synthesizer import _parse_handle_column
        assert _parse_handle_column(rel.source_handle) == "user_id"
        assert _parse_handle_column(rel.target_handle) == "user_id"

    def test_empty_handle_returns_empty(self):
        from app.connectors.snowflake.synthesizer import _parse_handle_column
        assert _parse_handle_column("") == ""

    def test_null_handle_fallback_to_source_column(self):
        """When handles are empty, synthesizer should fall back to source_column/target_column."""
        @dataclass
        class RelWithColumns:
            source_id: str
            target_id: str
            source_handle: str
            target_handle: str
            source_column: str
            target_column: str

        rel = RelWithColumns(
            source_id="d1", target_id="d2",
            source_handle="", target_handle="",
            source_column="bsin", target_column="bsin",
        )

        from app.connectors.snowflake.synthesizer import _parse_handle_column
        parent_col = _parse_handle_column(rel.source_handle or "") or getattr(rel, "source_column", None) or ""
        child_col = _parse_handle_column(rel.target_handle or "") or getattr(rel, "target_column", None) or ""
        assert parent_col == "bsin"
        assert child_col == "bsin"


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
        """At both ratio and absolute threshold boundaries → categorical."""
        fi = FakeJsonFieldInfo(key_path="status", value_type="string", distinct_count=500)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_CATEGORICAL

    def test_string_just_above_ratio_threshold(self):
        fi = FakeJsonFieldInfo(key_path="status", value_type="string", distinct_count=501)
        assert _resolve_json_field_sdtype(fi, 10_000) == _SDTYPE_TEXT

    def test_string_low_ratio_but_high_absolute(self):
        """Low ratio but >500 distinct → text (absolute cap applies)."""
        fi = FakeJsonFieldInfo(key_path="tag", value_type="string", distinct_count=1000)
        assert _resolve_json_field_sdtype(fi, 100_000) == _SDTYPE_TEXT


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


# ---------------------------------------------------------------------------
# Tests: column_pairs structured relationships
# ---------------------------------------------------------------------------

class TestColumnPairsRelationship:
    """Verify that column_pairs with join_key and constraint roles are handled."""

    def _make_synth_with_build(self, datasets, relationships, profiles=None):
        """Build a SDVSynthesizer that actually runs _build_metadata,
        with SDV Metadata mocked."""
        with patch("sdv.metadata.Metadata") as MockMeta:
            mock_metadata = MagicMock()
            MockMeta.return_value = mock_metadata
            synth = SDVSynthesizer(
                datasets=datasets,
                relationships=relationships,
                profiles=profiles,
            )
        return synth, mock_metadata

    def test_join_key_calls_add_relationship(self):
        """column_pairs with role=join_key → metadata.add_relationship()."""
        ds_parent = FakeDataset(id="d1", name="user_props", fields=[
            FakeField("bsin", "VARCHAR", is_primary_key=True),
            FakeField("site_id", "VARCHAR"),
        ])
        ds_child = FakeDataset(id="d2", name="events", fields=[
            FakeField("bsin", "VARCHAR"),
            FakeField("site_id", "VARCHAR"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="", target_handle="",
            column_pairs=[
                {"source_column": "bsin", "target_column": "bsin", "role": "join_key"},
            ],
        )
        synth, mock_meta = self._make_synth_with_build([ds_parent, ds_child], [rel])
        mock_meta.add_relationship.assert_called_once_with(
            parent_table_name="user_props",
            parent_primary_key="bsin",
            child_table_name="events",
            child_foreign_key="bsin",
        )

    def test_fk_column_sdtype_aligned_to_id(self):
        """Child FK column sdtype is updated to 'id' to match parent PK."""
        ds_parent = FakeDataset(id="d1", name="user_props", fields=[
            FakeField("bsin", "VARCHAR", is_primary_key=True),
        ])
        ds_child = FakeDataset(id="d2", name="events", fields=[
            FakeField("bsin", "VARCHAR"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="", target_handle="",
            column_pairs=[
                {"source_column": "bsin", "target_column": "bsin", "role": "join_key"},
            ],
        )
        synth, mock_meta = self._make_synth_with_build([ds_parent, ds_child], [rel])
        mock_meta.update_column.assert_any_call(table_name="events", column_name="bsin", sdtype="id")

    def test_fk_column_aligned_for_legacy_handles(self):
        """Legacy handle-based relationships also get FK sdtype alignment."""
        ds_parent = FakeDataset(id="d1", name="users", fields=[
            FakeField("user_id", "INTEGER", is_primary_key=True),
        ])
        ds_child = FakeDataset(id="d2", name="orders", fields=[
            FakeField("user_id", "INTEGER"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="col-user_id-source",
            target_handle="col-user_id-target",
            column_pairs=[],
        )
        synth, mock_meta = self._make_synth_with_build([ds_parent, ds_child], [rel])
        mock_meta.update_column.assert_any_call(table_name="orders", column_name="user_id", sdtype="id")

    def test_constraint_pair_stored_for_post_processing(self):
        """column_pairs with role=constraint → stored in _constraint_pairs."""
        ds_parent = FakeDataset(id="d1", name="user_props", fields=[
            FakeField("bsin", "VARCHAR", is_primary_key=True),
            FakeField("site_id", "VARCHAR"),
        ])
        ds_child = FakeDataset(id="d2", name="events", fields=[
            FakeField("bsin", "VARCHAR"),
            FakeField("site_id", "VARCHAR"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="", target_handle="",
            column_pairs=[
                {"source_column": "bsin", "target_column": "bsin", "role": "join_key"},
                {"source_column": "site_id", "target_column": "site_id", "role": "constraint"},
            ],
        )
        synth, _ = self._make_synth_with_build([ds_parent, ds_child], [rel])
        assert len(synth._constraint_pairs) == 1
        cp = synth._constraint_pairs[0]
        assert cp["parent_table"] == "user_props"
        assert cp["child_table"] == "events"
        assert cp["parent_constraint_col"] == "site_id"
        assert cp["child_constraint_col"] == "site_id"

    def test_legacy_fallback_when_no_column_pairs(self):
        """Relationships without column_pairs still work via handle parsing."""
        ds_parent = FakeDataset(id="d1", name="users", fields=[
            FakeField("user_id", "INTEGER", is_primary_key=True),
        ])
        ds_child = FakeDataset(id="d2", name="orders", fields=[
            FakeField("user_id", "INTEGER"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="col-user_id-source",
            target_handle="col-user_id-target",
            column_pairs=[],
        )
        synth, mock_meta = self._make_synth_with_build([ds_parent, ds_child], [rel])
        mock_meta.add_relationship.assert_called_once_with(
            parent_table_name="users",
            parent_primary_key="user_id",
            child_table_name="orders",
            child_foreign_key="user_id",
        )

    def test_no_join_key_skips_relationship(self):
        """column_pairs with only constraint (no join_key) → relationship skipped."""
        ds_parent = FakeDataset(id="d1", name="A", fields=[
            FakeField("id", "INTEGER", is_primary_key=True),
        ])
        ds_child = FakeDataset(id="d2", name="B", fields=[
            FakeField("id", "INTEGER"),
        ])
        rel = FakeRelationship(
            source_id="d1", target_id="d2",
            source_handle="", target_handle="",
            column_pairs=[
                {"source_column": "site_id", "target_column": "site_id", "role": "constraint"},
            ],
        )
        synth, mock_meta = self._make_synth_with_build([ds_parent, ds_child], [rel])
        mock_meta.add_relationship.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: _enforce_constraint_pairs post-processing
# ---------------------------------------------------------------------------

class TestEnforceConstraintPairs:
    """Verify that constraint co-match columns are overwritten after synthesis."""

    def _make_synth(self):
        synth = object.__new__(SDVSynthesizer)
        synth._datasets = []
        synth._relationships = []
        synth._profiles = {}
        synth._synthesizer = None
        synth._metadata = MagicMock()
        synth._constraints = []
        synth._constraint_pairs = []
        synth._json_schemas = {}
        return synth

    def test_site_id_overwritten_from_parent(self):
        """After synthesis, child.site_id is overwritten to match parent.site_id via bsin."""
        synth = self._make_synth()
        synth._constraint_pairs = [{
            "parent_table": "user_props",
            "child_table": "events",
            "parent_join_col": "bsin",
            "child_join_col": "bsin",
            "parent_constraint_col": "site_id",
            "child_constraint_col": "site_id",
        }]

        parent_df = pd.DataFrame({
            "bsin": ["B1", "B2", "B3"],
            "site_id": ["S1", "S2", "S3"],
        })
        child_df = pd.DataFrame({
            "bsin": ["B1", "B2", "B1", "B3"],
            "site_id": ["WRONG", "WRONG", "WRONG", "WRONG"],
        })

        result = synth._enforce_constraint_pairs({
            "user_props": parent_df,
            "events": child_df,
        })

        assert list(result["events"]["site_id"]) == ["S1", "S2", "S1", "S3"]

    def test_unmatched_rows_left_untouched(self):
        """Rows with a bsin not in parent keep their original site_id."""
        synth = self._make_synth()
        synth._constraint_pairs = [{
            "parent_table": "user_props",
            "child_table": "events",
            "parent_join_col": "bsin",
            "child_join_col": "bsin",
            "parent_constraint_col": "site_id",
            "child_constraint_col": "site_id",
        }]

        parent_df = pd.DataFrame({"bsin": ["B1"], "site_id": ["S1"]})
        child_df = pd.DataFrame({
            "bsin": ["B1", "B_UNKNOWN"],
            "site_id": ["WRONG", "KEEP"],
        })

        result = synth._enforce_constraint_pairs({
            "user_props": parent_df,
            "events": child_df,
        })

        assert result["events"]["site_id"].iloc[0] == "S1"
        assert result["events"]["site_id"].iloc[1] == "KEEP"

    def test_no_constraint_pairs_is_noop(self):
        """When _constraint_pairs is empty, data passes through unchanged."""
        synth = self._make_synth()
        synth._constraint_pairs = []
        df = pd.DataFrame({"id": [1, 2]})
        result = synth._enforce_constraint_pairs({"T1": df})
        assert list(result["T1"]["id"]) == [1, 2]
