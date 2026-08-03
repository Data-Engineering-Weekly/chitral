"""
Unit tests for SnowflakeSampler.

All Snowflake connections are mocked — no real Snowflake instance required.
"""

from __future__ import annotations

import contextlib
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app.connectors.snowflake.sampler import SnowflakeSampler, TableSample

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_config():
    cfg = MagicMock()
    cfg.account = "test-account"
    cfg.user = "user"
    cfg.password = "pass"
    cfg.warehouse = "WH"
    cfg.role = None
    cfg.database = None
    return cfg


def make_sampler_with_conn(conn):
    sampler = SnowflakeSampler(make_config())
    sampler._get_connection = MagicMock(return_value=conn)
    return sampler


def make_df_conn(rows: list[tuple], columns: list[str]):
    """Mock connection whose cursor returns the given rows/columns."""
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value = cursor
    cursor.description = [(col,) for col in columns]
    cursor.fetchall.return_value = rows
    return conn


# ---------------------------------------------------------------------------
# Tests: basic sampling
# ---------------------------------------------------------------------------


class TestSampleTable:
    def test_returns_table_sample_dataframe(self):
        """sample_table() returns a TableSample with a non-empty DataFrame."""
        rows = [(1, "Alice"), (2, "Bob"), (3, "Carol")]
        conn = make_df_conn(rows, ["id", "name"])
        sampler = make_sampler_with_conn(conn)
        result = sampler.sample_table("DB", "SCH", "USERS", max_rows=10)
        assert isinstance(result, TableSample)
        assert isinstance(result.data, pd.DataFrame)
        assert len(result.data) == 3
        assert list(result.data.columns) == ["id", "name"]

    def test_table_sample_metadata(self):
        """TableSample carries correct table/schema/database names."""
        conn = make_df_conn([(1,)], ["id"])
        sampler = make_sampler_with_conn(conn)
        result = sampler.sample_table("MYDB", "MYSCH", "MYTBL")
        assert result.table_name == "MYTBL"
        assert result.schema_name == "MYSCH"
        assert result.database == "MYDB"

    def test_uses_tablesample_when_estimated_row_count_provided(self):
        """When estimated_row_count >> max_rows, TABLESAMPLE SQL is issued first."""
        rows = [(i,) for i in range(100)]
        conn = make_df_conn(rows, ["id"])
        sampler = make_sampler_with_conn(conn)
        sampler.sample_table(
            "DB",
            "SCH",
            "BIG_TABLE",
            max_rows=100,
            estimated_row_count=1_000_000,
        )
        # TABLESAMPLE branch: first cursor.execute call should include TABLESAMPLE
        first_sql_call = conn.cursor().execute.call_args_list[0]
        assert "TABLESAMPLE" in first_sql_call.args[0]

    def test_fallback_to_random_when_tablesample_returns_too_few(self):
        """When TABLESAMPLE yields < 80% of max_rows, falls back to ORDER BY RANDOM()."""
        # First call (TABLESAMPLE) returns only 5 rows; second (RANDOM) returns 100
        cursor = MagicMock()
        cursor.description = [("id",)]
        cursor.fetchall.side_effect = [
            [(i,) for i in range(5)],  # TABLESAMPLE → too few rows
            [(i,) for i in range(100)],  # ORDER BY RANDOM()
        ]
        conn = MagicMock()
        conn.cursor.return_value = cursor
        sampler = make_sampler_with_conn(conn)
        result = sampler.sample_table(
            "DB",
            "SCH",
            "TBL",
            max_rows=100,
            estimated_row_count=1_000_000,
        )
        assert len(result.data) == 100
        # Second SQL call should contain RANDOM
        second_sql = cursor.execute.call_args_list[1].args[0]
        assert "RANDOM" in second_sql

    def test_raises_connector_error_when_table_empty(self):
        """Empty table raises ConnectorError with a clear message."""
        from app.connectors.base import ConnectorError

        conn = make_df_conn([], ["id"])
        sampler = make_sampler_with_conn(conn)
        with pytest.raises(ConnectorError, match="no rows to sample"):
            sampler.sample_table("DB", "SCH", "EMPTY_TABLE")

    def test_raises_connector_error_on_snowflake_failure(self):
        """Raw Snowflake exceptions are wrapped in ConnectorError."""
        from app.connectors.base import ConnectorError

        conn = MagicMock()
        conn.cursor.return_value.execute.side_effect = RuntimeError("query failed")
        sampler = make_sampler_with_conn(conn)
        with pytest.raises(ConnectorError):
            sampler.sample_table("DB", "SCH", "TBL")

    def test_connection_always_closed(self):
        """conn.close() is called even if an exception is raised."""
        from app.connectors.base import ConnectorError

        conn = MagicMock()
        conn.cursor.return_value.execute.side_effect = RuntimeError("boom")
        sampler = make_sampler_with_conn(conn)
        with contextlib.suppress(ConnectorError):
            sampler.sample_table("DB", "SCH", "TBL")
        conn.close.assert_called_once()


# ---------------------------------------------------------------------------
# Tests: JSON few-shot sample extraction
# ---------------------------------------------------------------------------


class TestSampleWithJsonSchemas:
    def test_json_schemas_extracts_raw_few_shot_samples(self):
        """Passing json_schemas captures raw JSON dicts for LLM few-shot
        prompting; the sampled column itself stays intact."""
        from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo

        rows = [
            (1, '{"browser": "Chrome", "page": "/home"}'),
            (2, '{"browser": "Firefox", "page": "/about"}'),
        ]
        conn = make_df_conn(rows, ["id", "properties"])
        sampler = make_sampler_with_conn(conn)

        js = JsonColumnSchema(
            column_name="properties",
            total_json_rows=2,
            fields=[
                JsonFieldInfo(
                    key_path="browser", value_type="string", presence_rate=1.0, distinct_count=2
                ),
                JsonFieldInfo(
                    key_path="page", value_type="string", presence_rate=1.0, distinct_count=2
                ),
            ],
        )

        result = sampler.sample_table(
            "DB",
            "SCH",
            "EVENTS",
            max_rows=10,
            json_schemas={"properties": js},
        )

        assert "properties" in result.data.columns  # no flattening
        samples = result.json_samples["properties"]
        assert {"browser": "Chrome", "page": "/home"} in samples
        assert "properties" in result.json_schemas

    def test_without_json_schemas_unchanged(self):
        """No json_schemas → DataFrame is unchanged."""
        rows = [(1, '{"browser": "Chrome"}')]
        conn = make_df_conn(rows, ["id", "properties"])
        sampler = make_sampler_with_conn(conn)

        result = sampler.sample_table("DB", "SCH", "EVENTS", max_rows=10)

        assert "properties" in result.data.columns
        assert "properties__browser" not in result.data.columns

    def test_json_schemas_passed_through_on_sample(self):
        """TableSample.json_schemas is populated for downstream use."""
        from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo

        rows = [(1, '{"browser": "Chrome"}')]
        conn = make_df_conn(rows, ["id", "properties"])
        sampler = make_sampler_with_conn(conn)

        js = JsonColumnSchema(
            column_name="properties",
            total_json_rows=1,
            fields=[
                JsonFieldInfo(
                    key_path="browser", value_type="string", presence_rate=1.0, distinct_count=1
                ),
            ],
        )

        result = sampler.sample_table(
            "DB",
            "SCH",
            "EVENTS",
            max_rows=10,
            json_schemas={"properties": js},
        )

        assert "properties" in result.json_schemas
        assert result.json_schemas["properties"] is js


# ---------------------------------------------------------------------------
# Tests: sample_tables (convenience)
# ---------------------------------------------------------------------------


class TestSampleTables:
    def test_sample_tables_calls_sample_table_per_name(self):
        """sample_tables() delegates to sample_table() once per table."""
        sampler = SnowflakeSampler(make_config())
        mock_sample = MagicMock(spec=TableSample)
        sampler.sample_table = MagicMock(return_value=mock_sample)
        results = sampler.sample_tables("DB", "SCH", ["T1", "T2", "T3"])
        assert sampler.sample_table.call_count == 3
        assert len(results) == 3

    def test_sample_tables_passes_row_counts(self):
        """row_counts dict is forwarded as estimated_row_count per table."""
        sampler = SnowflakeSampler(make_config())
        sampler.sample_table = MagicMock(return_value=MagicMock(spec=TableSample))
        sampler.sample_tables(
            "DB",
            "SCH",
            ["T1"],
            row_counts={"T1": 5_000_000},
        )
        call_kwargs = sampler.sample_table.call_args.kwargs
        assert call_kwargs["estimated_row_count"] == 5_000_000
