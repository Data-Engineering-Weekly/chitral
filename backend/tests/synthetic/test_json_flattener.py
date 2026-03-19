"""
Unit tests for JSON flattener — schema discovery, DataFrame flattening,
and post-synthesis reconstruction.

All Snowflake connections are mocked — no real Snowflake instance required.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app.connectors.snowflake.json_flattener import (
    JsonColumnSchema,
    JsonFieldInfo,
    VIRTUAL_COL_SEPARATOR,
    _coerce_for_json,
    _is_na,
    _safe_parse_json,
    _set_nested,
    _to_bool,
    discover_json_schema,
    flatten_json_column,
    reconstruct_json_column,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_schema(
    column_name: str = "properties",
    total_json_rows: int = 10_000,
    fields: list[JsonFieldInfo] | None = None,
) -> JsonColumnSchema:
    if fields is None:
        fields = [
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.95, distinct_count=10),
            JsonFieldInfo(key_path="page_title", value_type="string", presence_rate=0.90, distinct_count=5000),
            JsonFieldInfo(key_path="screen_width", value_type="number", presence_rate=0.80, distinct_count=200),
        ]
    return JsonColumnSchema(column_name=column_name, total_json_rows=total_json_rows, fields=fields)


def _make_conn(fetchall_returns: list) -> MagicMock:
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value = cursor
    cursor.fetchall.side_effect = fetchall_returns
    return conn


# ===========================================================================
# Schema Discovery Tests
# ===========================================================================

class TestDiscoverJsonSchema:

    def test_basic_schema_discovery(self):
        """Discovers key paths with correct types and presence rates."""
        conn = _make_conn([
            # Main LATERAL FLATTEN query
            [
                ("browser", "VARCHAR", 9500, 10),
                ("page_title", "VARCHAR", 9000, 5000),
                ("screen_width", "INTEGER", 8000, 200),
            ],
            # Top values for "browser" (distinct <= 500)
            [("Chrome", 6000), ("Firefox", 2000), ("Safari", 1500)],
            # Top values for "screen_width" (distinct <= 500)
            [("1440", 3000), ("1920", 2500), ("1024", 2500)],
        ])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."EVENTS"',
            json_col="PROPERTIES", total_json_rows=10_000,
        )

        assert schema.column_name == "PROPERTIES"
        assert schema.total_json_rows == 10_000
        assert len(schema.fields) == 3

        browser = next(f for f in schema.fields if f.key_path == "browser")
        assert browser.value_type == "string"
        assert browser.presence_rate == pytest.approx(0.95)
        assert browser.distinct_count == 10
        assert "Chrome" in browser.top_values

        sw = next(f for f in schema.fields if f.key_path == "screen_width")
        assert sw.value_type == "number"

        # page_title has distinct=5000 > 500 threshold → no top values query
        pt = next(f for f in schema.fields if f.key_path == "page_title")
        assert pt.top_values == []

    def test_respects_max_depth(self):
        """Key paths deeper than max_depth are excluded."""
        conn = _make_conn([
            [
                ("browser", "VARCHAR", 9000, 10),
                ("utm.source", "VARCHAR", 7000, 20),
                ("utm.campaign.id", "VARCHAR", 5000, 100),
                ("a.b.c.d", "VARCHAR", 3000, 50),   # depth 4 → excluded
            ],
            # top values for browser
            [("Chrome", 9000)],
            # top values for utm.source
            [("google", 5000)],
            # top values for utm.campaign.id
            [("camp1", 3000)],
        ])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000, max_depth=3,
        )

        paths = {f.key_path for f in schema.fields}
        assert "browser" in paths
        assert "utm.source" in paths
        assert "utm.campaign.id" in paths
        assert "a.b.c.d" not in paths

    def test_respects_min_presence_rate(self):
        """Key paths below min_presence_rate are excluded."""
        conn = _make_conn([
            [
                ("browser", "VARCHAR", 9500, 10),
                ("debug_id", "VARCHAR", 50, 50),   # 50/10000 = 0.005 < 0.01
            ],
            [("Chrome", 9500)],
        ])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000, min_presence_rate=0.01,
        )

        paths = {f.key_path for f in schema.fields}
        assert "browser" in paths
        assert "debug_id" not in paths

    def test_respects_max_virtual_cols(self):
        """Only the top N keys by presence rate are kept."""
        rows = [(f"key_{i}", "VARCHAR", 10_000 - i, 10) for i in range(60)]
        # top-values queries for all 50 kept (all distinct <= 500)
        top_vals = [[(f"val_{i}", 10_000 - i)] for i in range(50)]
        conn = _make_conn([rows] + top_vals)

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000, max_virtual_cols=50,
        )

        assert len(schema.fields) == 50

    def test_mixed_types_merged(self):
        """Same key path with different TYPEOF values → value_type = 'mixed'."""
        conn = _make_conn([
            [
                ("score", "INTEGER", 6000, 100),
                ("score", "VARCHAR", 4000, 50),
            ],
            # top values for merged "score" (distinct=100 <= 500)
            [("42", 3000), ("high", 2000)],
        ])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000,
        )

        assert len(schema.fields) == 1
        assert schema.fields[0].value_type == "mixed"
        assert schema.fields[0].presence_rate == pytest.approx(1.0)

    def test_top_values_high_cardinality_skipped(self):
        """Keys with distinct > 500 don't get a top-values query."""
        conn = _make_conn([
            [
                ("email", "VARCHAR", 9000, 8500),  # high cardinality
            ],
            # No top-values query expected
        ])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000,
        )

        assert len(schema.fields) == 1
        assert schema.fields[0].top_values == []
        # Only 1 cursor call (the main discovery query)
        assert conn.cursor().fetchall.call_count == 1

    def test_empty_result(self):
        """No rows from LATERAL FLATTEN → empty fields."""
        conn = _make_conn([[]])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=10_000,
        )

        assert schema.fields == []

    def test_zero_json_rows(self):
        """total_json_rows=0 returns empty schema immediately."""
        conn = _make_conn([])

        schema = discover_json_schema(
            conn=conn, fqn='"DB"."SCH"."T"',
            json_col="PROPS", total_json_rows=0,
        )

        assert schema.fields == []
        conn.cursor().execute.assert_not_called()

    def test_connector_error_on_failure(self):
        """Snowflake errors wrapped in ConnectorError."""
        from app.connectors.base import ConnectorError

        conn = MagicMock()
        conn.cursor.return_value.execute.side_effect = RuntimeError("connection lost")

        with pytest.raises(ConnectorError, match="JSON schema discovery failed"):
            discover_json_schema(
                conn=conn, fqn='"DB"."SCH"."T"',
                json_col="PROPS", total_json_rows=10_000,
            )


# ===========================================================================
# Flatten Tests
# ===========================================================================

class TestFlattenJsonColumn:

    def test_basic_flatten(self):
        """JSON column replaced by virtual columns, original dropped."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.9, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"browser": "Chrome", "page": "/home"}',
                '{"browser": "Firefox", "page": "/about"}',
            ],
        })

        result = flatten_json_column(df, schema)

        assert "properties" not in result.columns
        assert "properties__browser" in result.columns
        assert "properties__page" in result.columns
        assert list(result["properties__browser"]) == ["Chrome", "Firefox"]
        assert list(result["properties__page"]) == ["/home", "/about"]
        assert list(result["id"]) == [1, 2]

    def test_nested_flatten(self):
        """Nested JSON keys produce double-underscore-separated virtual columns."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="utm.source", value_type="string", presence_rate=0.8, distinct_count=20),
            JsonFieldInfo(key_path="utm.medium", value_type="string", presence_rate=0.8, distinct_count=5),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties": ['{"utm": {"source": "google", "medium": "cpc"}}'],
        })

        result = flatten_json_column(df, schema)

        assert "properties__utm__source" in result.columns
        assert "properties__utm__medium" in result.columns
        assert result["properties__utm__source"].iloc[0] == "google"

    def test_missing_keys_produce_nan(self):
        """Rows missing a key produce NaN in the virtual column."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.5, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"browser": "Chrome"}',
                '{"browser": "Firefox", "page": "/about"}',
            ],
        })

        result = flatten_json_column(df, schema)

        assert pd.isna(result["properties__page"].iloc[0])
        assert result["properties__page"].iloc[1] == "/about"

    def test_null_json_all_nan(self):
        """Rows where JSON column is None produce all-NaN virtual columns."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [None, '{"browser": "Chrome"}'],
        })

        result = flatten_json_column(df, schema)

        assert pd.isna(result["properties__browser"].iloc[0])
        assert result["properties__browser"].iloc[1] == "Chrome"

    def test_numeric_casting(self):
        """Numeric value_type keys are cast to numeric dtype."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="screen_width", value_type="number", presence_rate=0.8, distinct_count=50),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"screen_width": 1440}',
                '{"screen_width": 1920}',
            ],
        })

        result = flatten_json_column(df, schema)

        assert result["properties__screen_width"].dtype in ("float64", "int64")
        assert result["properties__screen_width"].iloc[0] == 1440

    def test_mixed_type_casting(self):
        """Mixed value_type keys are cast to object (string)."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="score", value_type="mixed", presence_rate=0.9, distinct_count=50),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"score": 42}',
                '{"score": "high"}',
            ],
        })

        result = flatten_json_column(df, schema)

        assert result["properties__score"].dtype == object

    def test_undiscovered_keys_dropped(self):
        """Keys not in the schema are not included as virtual columns."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties": ['{"browser": "Chrome", "debug_id": "abc123"}'],
        })

        result = flatten_json_column(df, schema)

        assert "properties__browser" in result.columns
        assert "properties__debug_id" not in result.columns

    def test_missing_schema_keys_added_as_nan(self):
        """Keys in schema but absent from all sample rows → all-NaN column."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="experiment_id", value_type="string", presence_rate=0.02, distinct_count=5),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"browser": "Chrome"}',
                '{"browser": "Firefox"}',
            ],
        })

        result = flatten_json_column(df, schema)

        assert "properties__experiment_id" in result.columns
        assert result["properties__experiment_id"].isna().all()

    def test_dict_input(self):
        """Handles already-parsed dict values (from Snowflake connector)."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties": [{"browser": "Chrome"}],
        })

        result = flatten_json_column(df, schema)

        assert result["properties__browser"].iloc[0] == "Chrome"

    def test_column_not_in_df(self):
        """If the JSON column doesn't exist in the DataFrame, return unchanged."""
        schema = _make_schema(column_name="nonexistent")
        df = pd.DataFrame({"id": [1], "other": ["x"]})

        result = flatten_json_column(df, schema)

        assert list(result.columns) == ["id", "other"]


# ===========================================================================
# Reconstruct Tests
# ===========================================================================

class TestReconstructJsonColumn:

    def test_basic_reconstruct(self):
        """Virtual columns reassembled into JSON string."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.9, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__browser": ["Chrome"],
            "properties__page": ["/home"],
        })

        result = reconstruct_json_column(df, schema)

        assert "properties" in result.columns
        assert "properties__browser" not in result.columns
        assert "properties__page" not in result.columns
        parsed = json.loads(result["properties"].iloc[0])
        assert parsed == {"browser": "Chrome", "page": "/home"}

    def test_nested_reconstruct(self):
        """Virtual columns with nested paths produce nested JSON."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="utm.source", value_type="string", presence_rate=0.8, distinct_count=20),
            JsonFieldInfo(key_path="utm.medium", value_type="string", presence_rate=0.8, distinct_count=5),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__utm__source": ["google"],
            "properties__utm__medium": ["cpc"],
        })

        result = reconstruct_json_column(df, schema)

        parsed = json.loads(result["properties"].iloc[0])
        assert parsed == {"utm": {"source": "google", "medium": "cpc"}}

    def test_nan_omitted(self):
        """NaN virtual column values are omitted from the JSON."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.5, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__browser": ["Chrome"],
            "properties__page": [None],
        })

        result = reconstruct_json_column(df, schema)

        parsed = json.loads(result["properties"].iloc[0])
        assert "browser" in parsed
        assert "page" not in parsed

    def test_numeric_types_preserved(self):
        """Numeric values are serialized as numbers, not strings."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="screen_width", value_type="number", presence_rate=0.8, distinct_count=50),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__screen_width": [1440.0],
        })

        result = reconstruct_json_column(df, schema)

        parsed = json.loads(result["properties"].iloc[0])
        assert parsed["screen_width"] == 1440
        assert isinstance(parsed["screen_width"], int)

    def test_virtual_cols_dropped(self):
        """All virtual columns are removed after reconstruction."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__browser": ["Chrome"],
        })

        result = reconstruct_json_column(df, schema)

        vcols = [c for c in result.columns if c.startswith("properties__")]
        assert vcols == []

    def test_all_nan_row_produces_none(self):
        """Row where all virtual columns are NaN → properties is None."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.9, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1],
            "properties__browser": [None],
            "properties__page": [None],
        })

        result = reconstruct_json_column(df, schema)

        assert result["properties"].iloc[0] is None

    def test_no_virtual_cols_produces_none(self):
        """If no virtual columns exist in the DataFrame, column is None."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({"id": [1]})

        result = reconstruct_json_column(df, schema)

        assert "properties" in result.columns
        assert result["properties"].iloc[0] is None


# ===========================================================================
# Round-Trip Tests
# ===========================================================================

class TestRoundTrip:

    def test_flatten_then_reconstruct(self):
        """Flatten → reconstruct produces structurally equivalent JSON."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="utm.source", value_type="string", presence_rate=0.8, distinct_count=20),
            JsonFieldInfo(key_path="screen_width", value_type="number", presence_rate=0.8, distinct_count=200),
        ])
        original_json = {
            "browser": "Chrome",
            "utm": {"source": "google"},
            "screen_width": 1440,
        }
        df = pd.DataFrame({
            "id": [1],
            "properties": [json.dumps(original_json)],
        })

        flattened = flatten_json_column(df, schema)
        reconstructed = reconstruct_json_column(flattened, schema)

        parsed = json.loads(reconstructed["properties"].iloc[0])
        assert parsed["browser"] == "Chrome"
        assert parsed["utm"]["source"] == "google"
        assert parsed["screen_width"] == 1440

    def test_round_trip_preserves_other_columns(self):
        """Non-JSON columns (id, user_id, site_id) are unchanged through the round trip."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "event_id": ["e1", "e2"],
            "user_id": ["u1", "u2"],
            "site_id": ["s1", "s2"],
            "properties": [
                '{"browser": "Chrome"}',
                '{"browser": "Firefox"}',
            ],
        })

        flattened = flatten_json_column(df, schema)
        reconstructed = reconstruct_json_column(flattened, schema)

        assert list(reconstructed["event_id"]) == ["e1", "e2"]
        assert list(reconstructed["user_id"]) == ["u1", "u2"]
        assert list(reconstructed["site_id"]) == ["s1", "s2"]

    def test_round_trip_with_missing_keys(self):
        """Keys absent in some rows survive the round trip as absent keys."""
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string", presence_rate=0.9, distinct_count=10),
            JsonFieldInfo(key_path="page", value_type="string", presence_rate=0.5, distinct_count=100),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties": [
                '{"browser": "Chrome"}',
                '{"browser": "Firefox", "page": "/about"}',
            ],
        })

        flattened = flatten_json_column(df, schema)
        reconstructed = reconstruct_json_column(flattened, schema)

        row0 = json.loads(reconstructed["properties"].iloc[0])
        row1 = json.loads(reconstructed["properties"].iloc[1])
        assert "page" not in row0
        assert row1["page"] == "/about"


# ===========================================================================
# Internal helper tests
# ===========================================================================

class TestSetNested:

    def test_single_level(self):
        obj: dict = {}
        _set_nested(obj, "browser", "Chrome")
        assert obj == {"browser": "Chrome"}

    def test_two_levels(self):
        obj: dict = {}
        _set_nested(obj, "utm.source", "google")
        assert obj == {"utm": {"source": "google"}}

    def test_three_levels(self):
        obj: dict = {}
        _set_nested(obj, "a.b.c", "val")
        assert obj == {"a": {"b": {"c": "val"}}}

    def test_multiple_keys_same_parent(self):
        obj: dict = {}
        _set_nested(obj, "utm.source", "google")
        _set_nested(obj, "utm.medium", "cpc")
        assert obj == {"utm": {"source": "google", "medium": "cpc"}}


# ===========================================================================
# Type-safety helper tests
# ===========================================================================

class TestIsNa:
    """Tests for the _is_na helper that must handle all NA variants."""

    def test_none(self):
        assert _is_na(None) is True

    def test_pd_na(self):
        assert _is_na(pd.NA) is True

    def test_float_nan(self):
        assert _is_na(float("nan")) is True

    def test_numpy_nan(self):
        import numpy as np
        assert _is_na(np.nan) is True

    def test_zero_is_not_na(self):
        assert _is_na(0) is False

    def test_false_is_not_na(self):
        assert _is_na(False) is False

    def test_empty_string_is_not_na(self):
        assert _is_na("") is False

    def test_empty_dict_is_not_na(self):
        assert _is_na({}) is False

    def test_empty_list_is_not_na(self):
        assert _is_na([]) is False

    def test_list_of_values_is_not_na(self):
        assert _is_na([1, 2, 3]) is False


class TestToBool:
    """Tests for _to_bool with various NA and non-NA inputs."""

    def test_pd_na_returns_pd_na(self):
        assert _to_bool(pd.NA) is pd.NA

    def test_none_returns_pd_na(self):
        assert _to_bool(None) is pd.NA

    def test_float_nan_returns_pd_na(self):
        result = _to_bool(float("nan"))
        assert pd.isna(result)

    def test_true(self):
        assert _to_bool(True) is True

    def test_false(self):
        assert _to_bool(False) is False

    def test_string_true(self):
        assert _to_bool("true") is True

    def test_string_yes(self):
        assert _to_bool("yes") is True

    def test_string_false(self):
        assert _to_bool("false") is False

    def test_string_zero(self):
        assert _to_bool("0") is False

    def test_int_one(self):
        assert _to_bool(1) is True


class TestSafeParseJson:
    """Tests for _safe_parse_json with NA and edge-case inputs."""

    def test_pd_na_returns_empty_dict(self):
        assert _safe_parse_json(pd.NA) == {}

    def test_none_returns_empty_dict(self):
        assert _safe_parse_json(None) == {}

    def test_nan_returns_empty_dict(self):
        assert _safe_parse_json(float("nan")) == {}

    def test_valid_json_object(self):
        assert _safe_parse_json('{"a": 1}') == {"a": 1}

    def test_json_array_returns_empty_dict(self):
        assert _safe_parse_json("[1, 2, 3]") == {}

    def test_invalid_json_returns_empty_dict(self):
        assert _safe_parse_json("not json") == {}

    def test_dict_passthrough(self):
        d = {"key": "value"}
        assert _safe_parse_json(d) is d

    def test_integer_returns_empty_dict(self):
        assert _safe_parse_json(42) == {}


class TestCoerceForJson:
    """Tests for _coerce_for_json with NA and edge-case inputs."""

    def test_pd_na_returns_none(self):
        assert _coerce_for_json(pd.NA, "string") is None
        assert _coerce_for_json(pd.NA, "number") is None
        assert _coerce_for_json(pd.NA, "boolean") is None

    def test_number_integer(self):
        assert _coerce_for_json(42.0, "number") == 42

    def test_number_float(self):
        assert _coerce_for_json(3.14, "number") == 3.14

    def test_number_inf(self):
        import math
        result = _coerce_for_json(float("inf"), "number")
        assert math.isinf(result)

    def test_number_unparseable(self):
        assert _coerce_for_json("not_a_number", "number") == "not_a_number"

    def test_boolean_true(self):
        assert _coerce_for_json(True, "boolean") is True

    def test_boolean_string_true(self):
        assert _coerce_for_json("true", "boolean") is True

    def test_boolean_string_no(self):
        assert _coerce_for_json("no", "boolean") is False

    def test_string_passthrough(self):
        assert _coerce_for_json("hello", "string") == "hello"


class TestFlattenWithNaValues:
    """Verify flatten_json_column handles pd.NA in boolean virtual columns."""

    def test_boolean_column_with_pd_na(self):
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="is_mobile", value_type="boolean",
                          presence_rate=0.5, distinct_count=2),
        ])
        df = pd.DataFrame({
            "id": [1, 2, 3],
            "properties": [
                '{"is_mobile": true}',
                '{}',
                '{"is_mobile": false}',
            ],
        })
        result = flatten_json_column(df, schema)
        assert result["properties__is_mobile"].iloc[0] == True  # noqa: E712
        assert result["properties__is_mobile"].iloc[2] == False  # noqa: E712
        assert pd.isna(result["properties__is_mobile"].iloc[1])


class TestReconstructWithNaValues:
    """Verify reconstruct_json_column handles pd.NA without crashing."""

    def test_na_values_omitted_from_output(self):
        schema = _make_schema(fields=[
            JsonFieldInfo(key_path="browser", value_type="string",
                          presence_rate=0.9, distinct_count=10),
        ])
        df = pd.DataFrame({
            "id": [1, 2],
            "properties__browser": ["Chrome", pd.NA],
        })
        result = reconstruct_json_column(df, schema)
        row0 = json.loads(result["properties"].iloc[0])
        assert row0["browser"] == "Chrome"
        # All-NA rows produce None, which pandas stores as NaN
        assert pd.isna(result["properties"].iloc[1])


class TestVirtualColNaming:

    def test_prefix(self):
        schema = _make_schema()
        assert schema.virtual_col_prefix == "properties__"

    def test_simple_key(self):
        schema = _make_schema()
        assert schema.virtual_col_name("browser") == "properties__browser"

    def test_nested_key(self):
        schema = _make_schema()
        assert schema.virtual_col_name("utm.source") == "properties__utm__source"

    def test_deep_nested_key(self):
        schema = _make_schema()
        assert schema.virtual_col_name("a.b.c") == "properties__a__b__c"
