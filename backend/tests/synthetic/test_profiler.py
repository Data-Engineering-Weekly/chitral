"""
Unit tests for SnowflakeProfiler.

All Snowflake connections are mocked — no real Snowflake instance required.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.connectors.snowflake.profiler import (
    ColumnProfile,
    SnowflakeProfiler,
    TableProfile,
    _CATEGORICAL_MAX_DISTINCT,
)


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


def make_profiler(mock_conn=None):
    profiler = SnowflakeProfiler(make_config())
    if mock_conn:
        profiler._get_connection = MagicMock(return_value=mock_conn)
    return profiler


def make_conn(side_effects: list):
    """
    Build a mock Snowflake connection whose cursor().fetchall() returns
    values from side_effects in order (one per _execute call).
    """
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value = cursor
    cursor.fetchall.side_effect = side_effects
    return conn


# ---------------------------------------------------------------------------
# Tests: row count & cardinality
# ---------------------------------------------------------------------------

class TestProfileTableBasics:

    def test_total_rows_computed_correctly(self):
        """COUNT(*) result is stored in TableProfile.total_rows."""
        conn = make_conn([
            [(10_000,)],                        # SELECT COUNT(*)
            [("COL_A", "VARCHAR")],             # INFORMATION_SCHEMA.COLUMNS
            # universal aggregates for COL_A
            [(50, 200)],                        # null_count=50, distinct_count=200
            # string length stats (min/max/avg LENGTH)
            [(2, 30, 11.5)],
            # top-20 categories (distinct <= 500)
            [("foo", 80), ("bar", 70)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        assert profile.total_rows == 10_000

    def test_cardinality_ratio_computed(self):
        """cardinality_ratio = distinct_count / total_rows."""
        conn = make_conn([
            [(1_000,)],                         # COUNT(*)
            [("STATUS", "VARCHAR")],            # columns
            [(0, 5)],                           # null=0, distinct=5
            [(4, 8, 6.0)],                      # string length stats
            [("active", 900), ("inactive", 100)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        col = profile.columns[0]
        assert col.distinct_count == 5
        assert col.cardinality_ratio == pytest.approx(5 / 1_000)
        assert col.avg_length == pytest.approx(6.0)

    def test_null_rate_computed(self):
        """null_rate = null_count / total_rows."""
        conn = make_conn([
            [(1_000,)],
            [("EMAIL", "VARCHAR")],
            [(400, 950)],                       # 400 nulls, 950 distinct
            # string stats + pattern counts (unique column → classified):
            # min_len, max_len, avg_len, uuid, email, digits, hex
            [(8, 40, 21.0, 0, 590, 0, 0)],
            # high cardinality → no top-category query
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        col = profile.columns[0]
        assert col.null_rate == pytest.approx(400 / 1_000)
        assert col.null_count == 400
        # 590 / 600 non-null matches >= 95% → email pattern
        assert col.pattern_class == "email"
        # distinct (950) >= non-null (600) → statistically unique
        assert col.uniqueness == "statistical"

    def test_empty_table_all_stats_none(self):
        """When total_rows == 0, numeric stats are None and rates are 0."""
        conn = make_conn([
            [(0,)],                             # COUNT(*) = 0
            [("AMOUNT", "INTEGER")],            # columns
            # no further queries issued for empty table
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        assert profile.total_rows == 0
        col = profile.columns[0]
        assert col.null_rate == 0.0
        assert col.cardinality_ratio == 0.0
        assert col.min_value is None
        assert col.max_value is None


# ---------------------------------------------------------------------------
# Tests: numerical columns
# ---------------------------------------------------------------------------

class TestNumericalProfiling:

    def _make_numerical_conn(self, lb_type: str):
        # batch 2 row: min, max, avg, stddev + 21 quantile sketch values
        quantiles = tuple(0.99 + i * (9_999.99 - 0.99) / 20 for i in range(21))
        return make_conn([
            [(10_000,)],
            [("PRICE", lb_type)],
            [(0, 9_800)],                       # universal aggregates
            # no top-category (high cardinality)
            [(0.99, 9_999.99, 49.5, 30.2) + quantiles],
        ])

    @pytest.mark.parametrize("lb_type", ["INTEGER", "BIGINT", "FLOAT", "DECIMAL", "NUMBER"])
    def test_numerical_types_get_min_max(self, lb_type):
        conn = self._make_numerical_conn(lb_type)
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"PRICE": lb_type})
        col = profile.columns[0]
        assert col.min_value == pytest.approx(0.99)
        assert col.max_value == pytest.approx(9_999.99)
        assert col.mean_value == pytest.approx(49.5)
        assert col.stddev_value == pytest.approx(30.2)
        assert col.quantiles is not None
        assert len(col.quantiles) == 21
        assert col.quantiles[0] == pytest.approx(0.99)
        assert col.quantiles[-1] == pytest.approx(9_999.99)

    def test_numerical_with_null_stddev(self):
        """STDDEV can be None for single-row tables — handled gracefully."""
        conn = make_conn([
            [(1,)],
            [("AGE", "INTEGER")],
            [(0, 1)],
            [(25, 25, 25.0, None) + (25.0,) * 21],  # stddev=None for single row
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"AGE": "INTEGER"})
        col = profile.columns[0]
        assert col.stddev_value is None


# ---------------------------------------------------------------------------
# Tests: datetime columns
# ---------------------------------------------------------------------------

class TestDatetimeProfiling:

    @pytest.mark.parametrize("lb_type", ["DATE", "TIMESTAMP", "DATETIME"])
    def test_datetime_min_max_populated(self, lb_type):
        epoch_lo, epoch_hi = 1_577_836_800.0, 1_735_603_200.0
        epochs = tuple(
            epoch_lo + i * (epoch_hi - epoch_lo) / 20 for i in range(21)
        )
        conn = make_conn([
            [(5_000,)],
            [("CREATED_AT", lb_type)],
            [(0, 4_990)],                       # universal aggregates
            [("2020-01-01", "2024-12-31") + epochs],  # min/max + epoch sketch
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"CREATED_AT": lb_type})
        col = profile.columns[0]
        assert col.min_datetime == "2020-01-01"
        assert col.max_datetime == "2024-12-31"
        assert col.min_value is None            # numerical fields not set
        assert col.quantiles is not None
        assert col.quantiles[0] == pytest.approx(epoch_lo)
        assert col.quantiles[-1] == pytest.approx(epoch_hi)


# ---------------------------------------------------------------------------
# Tests: categorical (low-cardinality VARCHAR)
# ---------------------------------------------------------------------------

class TestCategoricalProfiling:

    def test_low_cardinality_fetches_top_categories(self):
        """distinct_count <= 500 → top categories fetched."""
        conn = make_conn([
            [(50_000,)],
            [("STATUS", "VARCHAR")],
            [(0, 3)],                           # 3 distinct values
            [(6, 8, 7.1)],                      # string length stats
            [("active", 40_000), ("inactive", 9_000), ("pending", 1_000)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        col = profile.columns[0]
        assert col.top_categories == ["active", "inactive", "pending"]
        assert col.top_category_freqs[0] == pytest.approx(40_000 / 50_000)

    def test_high_cardinality_no_top_category_query(self):
        """distinct_count > 500 → top-category query is NOT issued."""
        conn = make_conn([
            [(100_000,)],
            [("EMAIL", "VARCHAR")],
            [(0, 99_000)],                      # high cardinality
            # string stats + pattern counts (high cardinality → classified)
            [(8, 40, 21.0, 0, 96_000, 0, 0)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL")
        col = profile.columns[0]
        assert col.top_categories == []
        assert col.top_category_freqs == []
        assert col.pattern_class == "email"     # 96k / 100k >= 95%
        # 4 execute calls: COUNT(*), COLUMNS, universal aggregates, string stats
        assert conn.cursor().fetchall.call_count == 4


# ---------------------------------------------------------------------------
# Tests: error handling
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Tests: JSON schema discovery integration
# ---------------------------------------------------------------------------

class TestJsonSchemaProfiling:

    def test_json_column_triggers_discovery(self):
        """JSON column with high distinct_count triggers discover_json_schema()."""
        conn = make_conn([
            [(10_000,)],                            # COUNT(*)
            [("PROPERTIES", "VARIANT")],            # columns
            [(100, 5000)],                          # null=100, distinct=5000 (>50 threshold)
            # LATERAL FLATTEN discovery query
            [("browser", "VARCHAR", 9000, 10)],
            # top values for "browser"
            [("Chrome", 6000)],
            # batched per-path value stats (avg length for "browser")
            [(6.5,)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"PROPERTIES": "JSON"})

        assert "PROPERTIES" in profile.json_schemas
        js = profile.json_schemas["PROPERTIES"]
        assert len(js.fields) >= 1
        assert js.fields[0].key_path == "browser"

    def test_json_column_low_cardinality_skips_discovery(self):
        """JSON column with distinct_count <= 50 skips discovery."""
        conn = make_conn([
            [(1_000,)],
            [("METADATA", "VARIANT")],
            [(0, 10)],                              # distinct=10 ≤ 50
            # top categories (low cardinality varchar fallback)
            [('{"type":"A"}', 800), ('{"type":"B"}', 200)],
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"METADATA": "JSON"})

        assert profile.json_schemas == {}

    def test_json_discovery_failure_falls_back_gracefully(self):
        """If discover_json_schema raises ConnectorError, fall back to categorical."""
        from unittest.mock import patch
        from app.connectors.base import ConnectorError as CE

        conn = make_conn([
            [(10_000,)],
            [("PROPS", "VARIANT")],
            [(0, 5000)],                            # high cardinality → triggers discovery
        ])

        profiler = make_profiler(conn)

        with patch(
            "app.connectors.snowflake.profiler.discover_json_schema",
            side_effect=CE("boom"),
        ):
            profile = profiler.profile_table("DB", "SCH", "TBL",
                                             column_types={"PROPS": "JSON"})

        assert profile.json_schemas == {}
        assert len(profile.columns) == 1

    def test_json_discovery_empty_schema_not_stored(self):
        """discover_json_schema returning empty fields → not stored in json_schemas."""
        conn = make_conn([
            [(10_000,)],
            [("PROPS", "VARIANT")],
            [(0, 5000)],
            [],                                     # LATERAL FLATTEN returns no rows
        ])
        profiler = make_profiler(conn)
        profile = profiler.profile_table("DB", "SCH", "TBL",
                                         column_types={"PROPS": "JSON"})

        assert profile.json_schemas == {}


# ---------------------------------------------------------------------------
# Tests: error handling
# ---------------------------------------------------------------------------

class TestProfilerErrors:

    def test_connector_error_raised_on_failure(self):
        """Raw Snowflake exceptions are wrapped in ConnectorError."""
        from app.connectors.base import ConnectorError
        conn = make_conn([
            RuntimeError("connection lost"),    # first _execute raises
        ])
        conn.cursor().fetchall.side_effect = RuntimeError("connection lost")
        profiler = make_profiler(conn)
        with pytest.raises(ConnectorError):
            profiler.profile_table("DB", "SCH", "TBL")

    def test_profile_tables_calls_profile_table_per_table(self):
        """profile_tables() calls profile_table() for each table name."""
        profiler = SnowflakeProfiler(make_config())
        profiler.profile_table = MagicMock(return_value=MagicMock(spec=TableProfile))
        profiler.profile_tables("DB", "SCH", ["T1", "T2", "T3"])
        assert profiler.profile_table.call_count == 3
