"""
Unit tests for JSON schema discovery.

All Snowflake connections are mocked — no real Snowflake instance required.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.connectors.snowflake.json_flattener import (
    JsonColumnSchema,
    JsonFieldInfo,
    discover_json_schema,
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
            JsonFieldInfo(
                key_path="browser", value_type="string", presence_rate=0.95, distinct_count=10
            ),
            JsonFieldInfo(
                key_path="page_title", value_type="string", presence_rate=0.90, distinct_count=5000
            ),
            JsonFieldInfo(
                key_path="screen_width", value_type="number", presence_rate=0.80, distinct_count=200
            ),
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
        conn = _make_conn(
            [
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
            ]
        )

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."EVENTS"',
            json_col="PROPERTIES",
            total_json_rows=10_000,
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
        conn = _make_conn(
            [
                [
                    ("browser", "VARCHAR", 9000, 10),
                    ("utm.source", "VARCHAR", 7000, 20),
                    ("utm.campaign.id", "VARCHAR", 5000, 100),
                    ("a.b.c.d", "VARCHAR", 3000, 50),  # depth 4 → excluded
                ],
                # top values for browser — the only top-level low-cardinality
                # path; nested paths get random values at generation time so no
                # top-values queries are issued for them
                [("Chrome", 9000)],
                # batched per-path value stats (top-level "browser" avg length)
                [(6.5,)],
            ]
        )

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
            max_depth=3,
        )

        paths = {f.key_path for f in schema.fields}
        assert "browser" in paths
        assert "utm.source" in paths
        assert "utm.campaign.id" in paths
        assert "a.b.c.d" not in paths

    def test_respects_min_presence_rate(self):
        """Key paths below min_presence_rate are excluded."""
        conn = _make_conn(
            [
                [
                    ("browser", "VARCHAR", 9500, 10),
                    ("debug_id", "VARCHAR", 50, 50),  # 50/10000 = 0.005 < 0.01
                ],
                [("Chrome", 9500)],
            ]
        )

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
            min_presence_rate=0.01,
        )

        paths = {f.key_path for f in schema.fields}
        assert "browser" in paths
        assert "debug_id" not in paths

    def test_respects_max_virtual_cols(self):
        """Only the top N keys by presence rate are kept."""
        rows = [(f"key_{i}", "VARCHAR", 10_000 - i, 10) for i in range(60)]
        # top-values queries for all 50 kept (all distinct <= 500)
        top_vals = [[(f"val_{i}", 10_000 - i)] for i in range(50)]
        conn = _make_conn([rows, *top_vals])

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
            max_virtual_cols=50,
        )

        assert len(schema.fields) == 50

    def test_mixed_types_merged(self):
        """Same key path with different TYPEOF values → value_type = 'mixed'."""
        conn = _make_conn(
            [
                [
                    ("score", "INTEGER", 6000, 100),
                    ("score", "VARCHAR", 4000, 50),
                ],
                # top values for merged "score" (distinct=100 <= 500)
                [("42", 3000), ("high", 2000)],
            ]
        )

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
        )

        assert len(schema.fields) == 1
        assert schema.fields[0].value_type == "mixed"
        assert schema.fields[0].presence_rate == pytest.approx(1.0)

    def test_top_values_high_cardinality_skipped(self):
        """Keys with distinct > 500 don't get a top-values query."""
        conn = _make_conn(
            [
                [
                    ("email", "VARCHAR", 9000, 8500),  # high cardinality
                ],
                # No top-values query expected; second call is the batched
                # per-path value-stats query (avg string length for "email")
                [(12.5,)],
            ]
        )

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
        )

        assert len(schema.fields) == 1
        assert schema.fields[0].top_values == []
        assert schema.fields[0].avg_length == pytest.approx(12.5)
        # 2 cursor calls: main discovery + batched path stats (no top-values)
        assert conn.cursor().fetchall.call_count == 2

    def test_empty_result(self):
        """No rows from LATERAL FLATTEN → empty fields."""
        conn = _make_conn([[]])

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=10_000,
        )

        assert schema.fields == []

    def test_zero_json_rows(self):
        """total_json_rows=0 returns empty schema immediately."""
        conn = _make_conn([])

        schema = discover_json_schema(
            conn=conn,
            fqn='"DB"."SCH"."T"',
            json_col="PROPS",
            total_json_rows=0,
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
                conn=conn,
                fqn='"DB"."SCH"."T"',
                json_col="PROPS",
                total_json_rows=10_000,
            )
