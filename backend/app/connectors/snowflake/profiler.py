"""
SnowflakeProfiler — aggregate statistics over full Snowflake tables.

Runs lightweight COUNT / MIN / MAX / AVG / STDDEV SQL queries against the
complete table (no rows are transferred). The resulting ColumnProfile objects
feed into the profile-driven generation engine with full-table truth
rather than sample-derived estimates.

Privacy guarantee: only aggregate numbers are produced — no row data leaves
Snowflake during profiling.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from app.connectors.base import BaseProfiler, ConnectorError
from app.connectors.snowflake.json_flattener import JsonColumnSchema, discover_json_schema
from app.connectors.types import JSON_TYPES as _JSON_TYPES
from app.connectors.types import base_type as _base_type
from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical

# ---------------------------------------------------------------------------
# Quantile grid — shared by all profilers and the generation engine.
# 21 points at p0, p5, …, p100. Endpoints are exact MIN/MAX; interior points
# may be approximate (APPROX_PERCENTILE).
# ---------------------------------------------------------------------------

PERCENTILE_GRID: tuple[float, ...] = tuple(round(i * 0.05, 2) for i in range(21))

# When referenced parent count is at or below this threshold, profilers
# store the full sorted fan-out histogram (fanout_counts) in addition to
# the quantile sketch. Generation uses empirical quantiles on that
# histogram for exact skew at low cardinality.
FANOUT_EXACT_THRESHOLD = 500


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class ColumnProfile:
    """Full-table statistical profile for a single column."""

    column_name: str
    data_type: str  # SynthLayer field type, e.g. "INTEGER", "VARCHAR"
    total_rows: int
    null_count: int
    null_rate: float  # null_count / total_rows  (0.0 when total_rows == 0)
    distinct_count: int  # COUNT(DISTINCT col) over the full table
    cardinality_ratio: float  # distinct_count / total_rows  (0.0 when total_rows == 0)

    # Numerical columns (INTEGER, FLOAT, DECIMAL)
    min_value: float | None = None
    max_value: float | None = None
    mean_value: float | None = None
    stddev_value: float | None = None

    # Low-cardinality VARCHAR (distinct_count <= 500): up to
    # _CATEGORICAL_MAX_DISTINCT distinct values with frequencies,
    # ordered by frequency descending (full value set when cardinality
    # is within the categorical threshold).
    top_categories: list[str] = field(default_factory=list)
    top_category_freqs: list[float] = field(default_factory=list)

    # Datetime columns (DATE, TIMESTAMP)
    min_datetime: str | None = None  # ISO 8601 string
    max_datetime: str | None = None

    # Quantile sketch on PERCENTILE_GRID. Numeric columns: raw values.
    # Datetime columns: epoch seconds. None when not applicable / all-null.
    quantiles: list[float] | None = None
    is_integer: bool = False  # integer-typed (or integral in practice)

    # Boolean columns
    true_rate: float | None = None  # fraction of non-null values that are true

    # String columns
    min_length: int | None = None
    max_length: int | None = None
    avg_length: float | None = None
    pattern_class: str | None = None  # "uuid" | "email" | "digits" | "hex" | None

    # Generation hints (derived locally — no extra SQL)
    # uniqueness: "declared" (from schema metadata) | "statistical"
    # (distinct_count == non-null count, exact) | None
    uniqueness: str | None = None
    pk_strategy: str | None = None  # "sequential" | "uuid" | "pattern" | None

    # Conditional profiling: per-discriminator-group stats (group label ->
    # GroupStats). None when the table has no discriminator or the column
    # is excluded from conditioning.
    group_stats: dict[str, GroupStats] | None = None


@dataclass
class GroupStats:
    """Per-discriminator-group statistics for one column."""

    quantiles: list[float] | None = None  # numeric/datetime, PERCENTILE_GRID
    top_categories: list[str] = field(default_factory=list)
    top_category_freqs: list[float] = field(default_factory=list)
    null_rate: float = 0.0
    true_rate: float | None = None


@dataclass
class DiscriminatorProfile:
    """Grouping metadata for a table's discriminator column."""

    column: str
    groups: list[str]  # group labels (may include "__other__")
    group_freqs: list[float]  # row share per group, sums to ~1
    collapsed: bool = False  # True when rarer values -> "__other__"
    source_distinct: int = 0  # distinct values before collapsing


OTHER_GROUP = "__other__"

# Discriminator guardrails
DISCRIMINATOR_MAX_GROUPS = 20
_DISCRIMINATOR_MIN_GROUP_ROWS = 100  # smaller groups fall back to base stats


@dataclass
class ConditionedChildProfile:
    """Cross-table conditioning (F5): child column stats bucketed by a
    PARENT attribute, measured over the child↔parent join.

    Kept separate from the child's TableProfile so it can never collide
    with the child's own within-table discriminator group_stats.
    group_freqs in `discriminator` are CHILD-row shares (that is what the
    engine reproduces by inheriting groups from sampled parents).
    """

    child_table: str
    parent_table: str
    parent_key_column: str  # parent join column
    child_fk_column: str  # child join column
    conditioning_column: str  # parent attribute
    discriminator: DiscriminatorProfile
    column_group_stats: dict[str, dict[str, GroupStats]] = field(
        default_factory=dict,  # child column -> group label -> stats
    )
    profiling_warnings: list[str] = field(default_factory=list)


@dataclass
class RelationshipProfile:
    """Fan-out distribution for one FK relationship (aggregate-only)."""

    parent_table: str
    parent_column: str
    child_table: str
    child_column: str
    child_total_rows: int
    child_null_fk_rate: float  # fraction of child rows with NULL fk
    fanout_min: float  # children per referenced parent
    fanout_max: float
    fanout_avg: float
    fanout_quantiles: list[float] = field(default_factory=list)  # PERCENTILE_GRID
    fanout_counts: list[float] = field(
        default_factory=list
    )  # sorted; when referenced_parents <= FANOUT_EXACT_THRESHOLD
    parents_with_children_ratio: float = 1.0  # distinct fk values / parent distinct count


@dataclass
class TableProfile:
    """Aggregate-level profile for a full table."""

    table_name: str
    schema_name: str
    database: str
    total_rows: int
    columns: list[ColumnProfile]
    json_schemas: dict[str, JsonColumnSchema] = field(default_factory=dict)
    discriminator: DiscriminatorProfile | None = None
    profiling_warnings: list[str] = field(default_factory=list)

    def get_column(self, name: str) -> ColumnProfile | None:
        """Return get column.

        Args:
            name: str.

        Returns:
            ColumnProfile | None.
        """
        for col in self.columns:
            if col.column_name.upper() == name.upper():
                return col
        return None


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pattern classification
# ---------------------------------------------------------------------------

# Order matters: most specific first (digits ⊂ hex).
PATTERN_CLASSES: tuple[str, ...] = ("uuid", "email", "digits", "hex")

# Fraction of non-null values that must match for classification.
PATTERN_MATCH_THRESHOLD = 0.95

_INTEGER_BASE_TYPES = frozenset({"INTEGER", "BIGINT", "INT"})
_SCALE_ZERO_RE = re.compile(r"\(\s*\d+\s*,\s*0\s*\)")

# Sequential PK detection: integer range may exceed the row count by at most
# this factor (tolerates small gaps from deletes).
_SEQUENTIAL_DENSITY_TOLERANCE = 1.05


def derive_generation_hints(p: ColumnProfile) -> None:
    """Fill is_integer, uniqueness, and pk_strategy from collected stats.

    Computed locally — no SQL. Shared by all profiler implementations so a
    custom :class:`ProfileProvider` can call it on hand-built profiles too.
    """
    bt = _base_type(p.data_type)

    if (
        not p.is_integer
        and is_numerical(p.data_type)
        and (
            bt in _INTEGER_BASE_TYPES
            or (bt in {"NUMBER", "DECIMAL", "NUMERIC"} and _SCALE_ZERO_RE.search(p.data_type))
            or (p.quantiles and all(float(q).is_integer() for q in p.quantiles))
        )
    ):
        p.is_integer = True

    non_null = p.total_rows - p.null_count
    # COUNT(DISTINCT) is exact in both Snowflake and SQLite, so equality is
    # the right test. ">=" guards against future approximate-distinct sources.
    if p.uniqueness is None and non_null > 0 and p.distinct_count >= non_null:
        p.uniqueness = "statistical"

    if p.uniqueness is not None and p.pk_strategy is None:
        if (
            p.is_integer
            and p.min_value is not None
            and p.max_value is not None
            and (p.max_value - p.min_value + 1) <= non_null * _SEQUENTIAL_DENSITY_TOLERANCE
        ):
            p.pk_strategy = "sequential"
        elif p.pattern_class == "uuid":
            p.pk_strategy = "uuid"
        else:
            p.pk_strategy = "pattern"


def is_string_like(lb_type: str) -> bool:
    """True for columns that get string length/pattern profiling."""
    return not (
        is_numerical(lb_type) or is_datetime(lb_type) or is_boolean(lb_type) or is_json(lb_type)
    )


# ---------------------------------------------------------------------------
# Profiler
# ---------------------------------------------------------------------------

_CATEGORICAL_MAX_DISTINCT = 500
_JSON_CATEGORICAL_THRESHOLD = 50


class SnowflakeProfiler(BaseProfiler):
    """
    Runs aggregate SQL queries against the full Snowflake table to produce
    ColumnProfile objects that drive the profile-driven generation engine.

    All queries use INFORMATION_SCHEMA or SELECT aggregates — never SELECT *.
    No credential persistence; close connection in finally block.
    """

    def __init__(self, config: Any) -> None:
        """
        config: SnowflakeConfig dataclass from app.connectors.snowflake.client
        Accepting Any to avoid circular import; duck-typed at runtime.
        """
        self._config = config

    # ------------------------------------------------------------------
    # Internal helpers (mirrors SnowflakeConnector pattern)
    # ------------------------------------------------------------------

    def _get_connection(self) -> Any:
        return self._config.connect(network_timeout=60)

    def _execute(self, conn: Any, sql: str, params: dict | None = None) -> list[tuple]:
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params or {})
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError(
                "Profile query failed.",
                str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def profile_table(
        self,
        database: str,
        schema: str,
        table: str,
        column_types: dict[str, str] | None = None,
        discriminator_column: str | None = None,
    ) -> TableProfile:
        """
        Run aggregate queries against the full table using batched SQL
        to minimize round-trips.

        Args:
            database: Snowflake database name.
            schema:   Snowflake schema name.
            table:    Table name.
            column_types: Optional dict mapping column_name -> SynthLayer data_type.
                          If not provided, Snowflake DATA_TYPE is used.
            discriminator_column: Optional low-cardinality column to collect
                          per-group conditional statistics for.

        Returns:
            TableProfile with one ColumnProfile per column.
        """
        column_types = column_types or {}
        fqn = f'"{database}"."{schema}"."{table}"'

        conn = self._get_connection()
        try:
            row_count_rows = self._execute(conn, f"SELECT COUNT(*) FROM {fqn}")
            total_rows: int = row_count_rows[0][0] if row_count_rows else 0

            col_rows = self._execute(
                conn,
                f"""
                SELECT COLUMN_NAME, DATA_TYPE
                FROM "{database}".INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = %(schema)s
                  AND TABLE_NAME   = %(table)s
                ORDER BY ORDINAL_POSITION
                """,
                {"schema": schema.upper(), "table": table.upper()},
            )

            col_info: list[tuple[str, str]] = []
            for col_name, raw_sf_type in col_rows:
                lb_type = column_types.get(
                    col_name,
                    column_types.get(col_name.upper(), raw_sf_type),
                )
                col_info.append((col_name, lb_type))

            if total_rows == 0:
                columns = [
                    ColumnProfile(
                        column_name=name,
                        data_type=lb_type,
                        total_rows=0,
                        null_count=0,
                        null_rate=0.0,
                        distinct_count=0,
                        cardinality_ratio=0.0,
                    )
                    for name, lb_type in col_info
                ]
                return TableProfile(
                    table_name=table,
                    schema_name=schema,
                    database=database,
                    total_rows=0,
                    columns=columns,
                )

            # -- Batch 1: null counts + distinct counts for ALL columns --
            univ_parts: list[str] = []
            for col_name, _ in col_info:
                safe = f'"{col_name}"'
                univ_parts.append(f"COUNT_IF({safe} IS NULL)")
                univ_parts.append(f"COUNT(DISTINCT {safe})")

            univ_row = self._execute(
                conn,
                f"SELECT {', '.join(univ_parts)} FROM {fqn}",
            )[0]

            profiles: dict[str, ColumnProfile] = {}
            for i, (col_name, lb_type) in enumerate(col_info):
                null_count = int(univ_row[i * 2] or 0)
                distinct_count = int(univ_row[i * 2 + 1] or 0)
                profiles[col_name] = ColumnProfile(
                    column_name=col_name,
                    data_type=lb_type,
                    total_rows=total_rows,
                    null_count=null_count,
                    null_rate=null_count / total_rows,
                    distinct_count=distinct_count,
                    cardinality_ratio=distinct_count / total_rows,
                )

            # -- Batch 2: numeric stats (min/max/avg/stddev + quantile sketch) --
            n_grid = len(PERCENTILE_GRID)
            numeric_cols = [name for name, lb_type in col_info if is_numerical(lb_type)]
            if numeric_cols:
                num_parts: list[str] = []
                for col_name in numeric_cols:
                    safe = f'"{col_name}"'
                    num_parts.extend(
                        [
                            f"MIN({safe})",
                            f"MAX({safe})",
                            f"AVG({safe})",
                            f"STDDEV({safe})",
                        ]
                    )
                    num_parts.extend(f"APPROX_PERCENTILE({safe}, {pct})" for pct in PERCENTILE_GRID)
                num_row = self._execute(
                    conn,
                    f"SELECT {', '.join(num_parts)} FROM {fqn}",
                )[0]

                stride = 4 + n_grid
                for i, col_name in enumerate(numeric_cols):
                    p = profiles[col_name]
                    offset = i * stride
                    if num_row[offset] is not None:
                        p.min_value = float(num_row[offset])
                        p.max_value = float(num_row[offset + 1])
                        p.mean_value = float(num_row[offset + 2])
                        p.stddev_value = (
                            float(num_row[offset + 3]) if num_row[offset + 3] is not None else None
                        )
                        qvals = num_row[offset + 4 : offset + 4 + n_grid]
                        if len(qvals) == n_grid and all(q is not None for q in qvals):
                            quantiles = [float(q) for q in qvals]
                            # exact endpoints beat the sketch's approximations
                            quantiles[0] = p.min_value
                            quantiles[-1] = p.max_value
                            p.quantiles = quantiles

            # -- Batch 3: datetime stats (min/max + epoch quantile sketch) --
            datetime_cols = [name for name, lb_type in col_info if is_datetime(lb_type)]
            if datetime_cols:
                dt_parts: list[str] = []
                for col_name in datetime_cols:
                    safe = f'"{col_name}"'
                    dt_parts.extend(
                        [
                            f"MIN({safe})::VARCHAR",
                            f"MAX({safe})::VARCHAR",
                        ]
                    )
                    dt_parts.extend(
                        f"APPROX_PERCENTILE(DATE_PART(EPOCH_SECOND, {safe}), {pct})"
                        for pct in PERCENTILE_GRID
                    )
                dt_row = self._execute(
                    conn,
                    f"SELECT {', '.join(dt_parts)} FROM {fqn}",
                )[0]

                stride = 2 + n_grid
                for i, col_name in enumerate(datetime_cols):
                    p = profiles[col_name]
                    offset = i * stride
                    if dt_row[offset] is not None:
                        p.min_datetime = str(dt_row[offset])
                        p.max_datetime = str(dt_row[offset + 1])
                        qvals = dt_row[offset + 2 : offset + 2 + n_grid]
                        if len(qvals) == n_grid and all(q is not None for q in qvals):
                            p.quantiles = sorted(float(q) for q in qvals)

            # -- Batch 4: boolean true rates --
            boolean_cols = [name for name, lb_type in col_info if is_boolean(lb_type)]
            if boolean_cols:
                bool_parts = [f'AVG(IFF("{col_name}", 1, 0))' for col_name in boolean_cols]
                bool_row = self._execute(
                    conn,
                    f"SELECT {', '.join(bool_parts)} FROM {fqn}",
                )[0]
                for i, col_name in enumerate(boolean_cols):
                    if bool_row[i] is not None:
                        profiles[col_name].true_rate = float(bool_row[i])

            # -- Batch 5: string length stats + pattern classification --
            string_cols = [name for name, lb_type in col_info if is_string_like(lb_type)]
            if string_cols:
                str_parts: list[str] = []
                pattern_slices: dict[str, int] = {}  # col -> offset of pattern counts
                for col_name in string_cols:
                    safe = f'"{col_name}"'
                    str_parts.extend(
                        [
                            f"MIN(LENGTH({safe}))",
                            f"MAX(LENGTH({safe}))",
                            f"AVG(LENGTH({safe}))",
                        ]
                    )
                    if self._needs_pattern_classification(profiles[col_name]):
                        pattern_slices[col_name] = len(str_parts)
                        str_parts.extend(
                            f"COUNT_IF(REGEXP_LIKE({safe}, '{regex}'))"
                            for regex in _SNOWFLAKE_PATTERN_REGEXES.values()
                        )
                str_row = self._execute(
                    conn,
                    f"SELECT {', '.join(str_parts)} FROM {fqn}",
                )[0]

                offset = 0
                for col_name in string_cols:
                    p = profiles[col_name]
                    if str_row[offset] is not None:
                        p.min_length = int(str_row[offset])
                        p.max_length = int(str_row[offset + 1])
                        p.avg_length = float(str_row[offset + 2])
                    offset += 3
                    if col_name in pattern_slices:
                        non_null = total_rows - p.null_count
                        match_counts = {
                            cls: int(str_row[offset + j] or 0)
                            for j, cls in enumerate(PATTERN_CLASSES)
                        }
                        p.pattern_class = classify_pattern(match_counts, non_null)
                        offset += len(PATTERN_CLASSES)

            # -- Per-column: categorical value set (requires GROUP BY) --
            # Fetch up to _CATEGORICAL_MAX_DISTINCT values so free-text
            # columns (names, etc.) keep a real-value pool for generation
            # instead of an alphanumeric tail. Discriminator group queries
            # still use a smaller top-N elsewhere.
            for col_name, _ in col_info:
                p = profiles[col_name]
                effective_type = p.data_type
                if (
                    not is_numerical(effective_type)
                    and not is_datetime(effective_type)
                    and 0 < p.distinct_count <= _CATEGORICAL_MAX_DISTINCT
                ):
                    safe = f'"{col_name}"'
                    freq_rows = self._execute(
                        conn,
                        f"SELECT {safe}::VARCHAR, COUNT(*) AS freq "
                        f"FROM {fqn} "
                        f"WHERE {safe} IS NOT NULL "
                        f"GROUP BY {safe} "
                        f"ORDER BY freq DESC "
                        f"LIMIT {_CATEGORICAL_MAX_DISTINCT}",
                    )
                    if freq_rows:
                        total_non_null = total_rows - p.null_count
                        p.top_categories = [str(r[0]) for r in freq_rows]
                        p.top_category_freqs = [
                            int(r[1]) / total_non_null if total_non_null > 0 else 0.0
                            for r in freq_rows
                        ]

            # -- JSON schema discovery --
            columns = [profiles[name] for name, _ in col_info]
            json_schemas: dict[str, JsonColumnSchema] = {}

            for col_name, lb_type in col_info:
                p = profiles[col_name]
                base_type = lb_type.upper().split("(")[0].strip()
                if (
                    base_type in _JSON_TYPES
                    and p.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - p.null_count
                    if total_json_rows > 0:
                        try:
                            js = discover_json_schema(
                                conn=conn,
                                fqn=fqn,
                                json_col=col_name,
                                total_json_rows=total_json_rows,
                            )
                            if js.fields:
                                json_schemas[col_name] = js
                        except ConnectorError:
                            logger.warning(
                                "JSON schema discovery failed for %s.%s; "
                                "falling back to categorical.",
                                table,
                                col_name,
                            )

            for p in profiles.values():
                derive_generation_hints(p)

            result = TableProfile(
                table_name=table,
                schema_name=schema,
                database=database,
                total_rows=total_rows,
                columns=columns,
                json_schemas=json_schemas,
            )

            if discriminator_column:
                self._profile_discriminator(
                    conn,
                    fqn,
                    table,
                    discriminator_column,
                    profiles,
                    total_rows,
                    result,
                )

            return result
        finally:
            conn.close()

    # profile_tables is inherited from BaseProfiler

    @staticmethod
    def _needs_pattern_classification(p: ColumnProfile) -> bool:
        """Pattern-classify high-cardinality strings (top-N categories cover
        the rest) and any de-facto unique column regardless of size, so
        string PKs in small tables still get a pk_strategy."""
        non_null = p.total_rows - p.null_count
        return p.distinct_count > _CATEGORICAL_MAX_DISTINCT or (
            non_null > 0 and p.distinct_count >= non_null
        )

    # ------------------------------------------------------------------
    # Conditional profiling (discriminator column)
    # ------------------------------------------------------------------

    _GROUPED_PERCENTILE_CHUNK = 4  # numeric columns per grouped-percentile query

    def _profile_discriminator(
        self,
        conn: Any,
        fqn: str,
        table: str,
        disc_col: str,
        profiles: dict[str, ColumnProfile],
        total_rows: int,
        result: TableProfile,
    ) -> None:
        """Per-group stats bucketed by disc_col (Snowflake grouped SQL)."""
        disc_profile = next(
            (p for n, p in profiles.items() if n.upper() == disc_col.upper()),
            None,
        )
        if disc_profile is None:
            result.profiling_warnings.append(
                f"{table}: discriminator column '{disc_col}' not found; "
                "conditional profiling disabled.",
            )
            return
        disc_col = disc_profile.column_name
        non_null = total_rows - disc_profile.null_count
        if non_null == 0 or disc_profile.uniqueness is not None:
            reason = "all NULL" if non_null == 0 else "unique per row"
            result.profiling_warnings.append(
                f"{table}: discriminator column '{disc_col}' is {reason}; "
                "conditional profiling disabled.",
            )
            return

        safe_disc = f'"{disc_col}"::VARCHAR'
        try:
            rows = self._execute(
                conn,
                f"SELECT {safe_disc}, COUNT(*) FROM {fqn} "
                f'WHERE "{disc_col}" IS NOT NULL '
                f"GROUP BY 1 ORDER BY 2 DESC LIMIT {DISCRIMINATOR_MAX_GROUPS + 1}",
            )
        except ConnectorError:
            result.profiling_warnings.append(
                f"{table}: discriminator group discovery failed for "
                f"'{disc_col}'; conditional profiling disabled.",
            )
            return

        collapsed = len(rows) > DISCRIMINATOR_MAX_GROUPS
        named = rows[:DISCRIMINATOR_MAX_GROUPS]
        groups = [str(r[0]) for r in named]
        counts = {str(r[0]): int(r[1]) for r in named}
        if collapsed:
            counts[OTHER_GROUP] = total_rows - sum(counts.values())
            groups.append(OTHER_GROUP)
            result.profiling_warnings.append(
                f"{table}: discriminator '{disc_col}' has "
                f"{disc_profile.distinct_count} distinct values; the top "
                f"{DISCRIMINATOR_MAX_GROUPS} are conditioned, the rest are "
                f"grouped as '{OTHER_GROUP}'.",
            )

        labels_sql = ", ".join("'" + g.replace("'", "''") + "'" for g in groups if g != OTHER_GROUP)
        bucket = (
            f"CASE WHEN {safe_disc} IN ({labels_sql}) THEN {safe_disc} ELSE '{OTHER_GROUP}' END"
        )

        targets = [
            p
            for p in profiles.values()
            if p.column_name.upper() != disc_col.upper()
            and p.uniqueness is None
            and not is_json(p.data_type)
            and (p.quantiles or p.top_categories or p.true_rate is not None)
        ]
        stats: dict[str, dict[str, GroupStats]] = {p.column_name: {} for p in targets}
        eligible: set[str] = set()

        if targets:
            # Grouped pass: rows + per-column non-null counts (+ true rates)
            agg_parts = ["COUNT(*)"]
            layout: list[tuple[ColumnProfile, str]] = []
            for p in targets:
                safe = f'"{p.column_name}"'
                agg_parts.append(f"COUNT({safe})")
                layout.append((p, "non_null"))
                if p.true_rate is not None:
                    agg_parts.append(f"SUM(IFF({safe}, 1, 0))")
                    layout.append((p, "true"))
            grouped = self._execute(
                conn,
                f"SELECT {bucket} AS grp, {', '.join(agg_parts)} FROM {fqn} GROUP BY grp",
            )
            group_rows = {str(r[0]): list(r[1:]) for r in grouped}
            eligible = {
                g
                for g in groups
                if group_rows.get(g) and group_rows[g][0] >= _DISCRIMINATOR_MIN_GROUP_ROWS
            }

            for g in eligible:
                row = group_rows[g]
                g_total = int(row[0])
                cursor = 1
                for p, kind in layout:
                    value = int(row[cursor] or 0)
                    cursor += 1
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    if kind == "non_null":
                        gs.null_rate = (g_total - value) / g_total if g_total else 0.0
                        gs._non_null = value  # type: ignore[attr-defined]
                    elif kind == "true":
                        nn = getattr(gs, "_non_null", 0)
                        gs.true_rate = value / nn if nn else None

            # Grouped percentile sketches, chunked to bound query width
            numeric_targets = [p for p in targets if p.quantiles and p.true_rate is None]
            for i in range(0, len(numeric_targets), self._GROUPED_PERCENTILE_CHUNK):
                chunk = numeric_targets[i : i + self._GROUPED_PERCENTILE_CHUNK]
                parts: list[str] = []
                for p in chunk:
                    expr = (
                        f'DATE_PART(EPOCH_SECOND, "{p.column_name}")'
                        if is_datetime(p.data_type)
                        else f'"{p.column_name}"'
                    )
                    parts.extend(f"APPROX_PERCENTILE({expr}, {pct})" for pct in PERCENTILE_GRID)
                rows = self._execute(
                    conn,
                    f"SELECT {bucket} AS grp, {', '.join(parts)} FROM {fqn} GROUP BY grp",
                )
                n_grid = len(PERCENTILE_GRID)
                for row in rows:
                    g = str(row[0])
                    if g not in eligible:
                        continue
                    for j, p in enumerate(chunk):
                        qvals = row[1 + j * n_grid : 1 + (j + 1) * n_grid]
                        if all(q is not None for q in qvals):
                            stats[p.column_name].setdefault(g, GroupStats()).quantiles = sorted(
                                float(q) for q in qvals
                            )

            # Grouped top-N for categorical targets
            for p in targets:
                if not p.top_categories or p.true_rate is not None:
                    continue
                safe = f'"{p.column_name}"'
                try:
                    rows = self._execute(
                        conn,
                        f"SELECT {bucket} AS grp, {safe}::VARCHAR AS v, "
                        f"COUNT(*) AS c FROM {fqn} WHERE {safe} IS NOT NULL "
                        f"GROUP BY grp, v "
                        f"QUALIFY ROW_NUMBER() OVER "
                        f"(PARTITION BY grp ORDER BY c DESC) <= 20",
                    )
                except ConnectorError:
                    continue
                totals: dict[str, int] = {}
                for g, v, c in rows:
                    if str(g) in eligible:
                        totals[str(g)] = totals.get(str(g), 0) + int(c)
                for g, v, c in rows:
                    g = str(g)
                    if g not in eligible:
                        continue
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    gs.top_categories.append(str(v))
                    gs.top_category_freqs.append(
                        int(c) / totals[g] if totals.get(g) else 0.0,
                    )

            for p in targets:
                populated = dict(stats[p.column_name])
                if populated:
                    p.group_stats = populated

        result.discriminator = DiscriminatorProfile(
            column=disc_col,
            groups=groups,
            group_freqs=[counts.get(g, 0) / total_rows for g in groups],
            collapsed=collapsed,
            source_distinct=disc_profile.distinct_count,
        )

    # ------------------------------------------------------------------
    # Cross-table conditioning (F5): child stats bucketed by parent attr
    # ------------------------------------------------------------------

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, TableProfile] | None = None,
    ) -> list[ConditionedChildProfile]:
        """Per-group child column stats bucketed by a PARENT attribute.

        Each spec is (parent_table, parent_key_col, conditioning_col,
        child_table, child_fk_col). Mirrors the within-table discriminator
        profiling, with every aggregate running over
        ``child c JOIN parent p ON c.fk = p.pk`` and buckets on the parent
        side. Aggregate-only — no row data leaves the warehouse.
        """
        table_profiles = table_profiles or {}
        results: list[ConditionedChildProfile] = []
        conn = self._get_connection()
        try:
            for spec in specs:
                ccp = self._profile_one_conditioned_child(
                    conn,
                    database,
                    schema,
                    spec,
                    table_profiles,
                )
                if ccp is not None:
                    results.append(ccp)
            return results
        finally:
            conn.close()

    def _profile_one_conditioned_child(
        self,
        conn: Any,
        database: str,
        schema: str,
        spec: tuple[str, str, str, str, str],
        table_profiles: dict[str, TableProfile],
    ) -> ConditionedChildProfile | None:
        parent_table, parent_key, cond_col, child_table, child_fk = spec
        warnings: list[str] = []

        parent_profile = _find_table_profile(table_profiles, parent_table)
        child_profile = _find_table_profile(table_profiles, child_table)
        if parent_profile is None or child_profile is None:
            return None
        cond_profile = parent_profile.get_column(cond_col)
        guard = _conditioning_guard(child_table, parent_table, cond_profile, cond_col)
        if guard is not None:
            return _disabled_ccp(spec, guard)
        cond_col = cond_profile.column_name
        child_total = child_profile.total_rows
        if child_total <= 0:
            return None

        child_fqn = f'"{database}"."{schema}"."{child_table}"'
        parent_fqn = f'"{database}"."{schema}"."{parent_table}"'
        join = f'{child_fqn} c JOIN {parent_fqn} p ON c."{child_fk}" = p."{parent_key}"'
        safe_cond = f'p."{cond_col}"::VARCHAR'

        # Group discovery over the JOIN — freqs must be child-row shares
        try:
            rows = self._execute(
                conn,
                f"SELECT {safe_cond}, COUNT(*) FROM {join} "
                f'WHERE p."{cond_col}" IS NOT NULL '
                f"GROUP BY 1 ORDER BY 2 DESC LIMIT {DISCRIMINATOR_MAX_GROUPS + 1}",
            )
        except ConnectorError:
            return _disabled_ccp(
                spec,
                (
                    f"{child_table}: conditioning group discovery failed for "
                    f"{parent_table}.{cond_col}; cross-table conditioning disabled."
                ),
            )
        if not rows:
            return _disabled_ccp(
                spec,
                (
                    f"{child_table}: no joined rows for conditioning on "
                    f"{parent_table}.{cond_col}; cross-table conditioning disabled."
                ),
            )

        collapsed = len(rows) > DISCRIMINATOR_MAX_GROUPS
        named = rows[:DISCRIMINATOR_MAX_GROUPS]
        groups = [str(r[0]) for r in named]
        counts = {str(r[0]): int(r[1]) for r in named}
        if collapsed:
            counts[OTHER_GROUP] = max(child_total - sum(counts.values()), 0)
            groups.append(OTHER_GROUP)
            warnings.append(
                f"{child_table}: conditioning column {parent_table}.{cond_col} "
                f"has {cond_profile.distinct_count} distinct values; the top "
                f"{DISCRIMINATOR_MAX_GROUPS} are conditioned, the rest fall "
                f"back to the overall distribution as '{OTHER_GROUP}'.",
            )

        labels_sql = ", ".join("'" + g.replace("'", "''") + "'" for g in groups if g != OTHER_GROUP)
        bucket = (
            f"CASE WHEN {safe_cond} IN ({labels_sql}) THEN {safe_cond} ELSE '{OTHER_GROUP}' END"
        )

        targets = [
            p
            for p in (child_profile.get_column(c.column_name) for c in child_profile.columns)
            if p is not None
            and p.column_name.upper() != child_fk.upper()
            and p.uniqueness is None
            and not is_json(p.data_type)
            and (p.quantiles or p.top_categories or p.true_rate is not None)
        ]
        stats: dict[str, dict[str, GroupStats]] = {p.column_name: {} for p in targets}

        if targets:
            # Grouped pass: rows + per-column non-null counts (+ true rates)
            agg_parts = ["COUNT(*)"]
            layout: list[tuple[ColumnProfile, str]] = []
            for p in targets:
                safe = f'c."{p.column_name}"'
                agg_parts.append(f"COUNT({safe})")
                layout.append((p, "non_null"))
                if p.true_rate is not None:
                    agg_parts.append(f"SUM(IFF({safe}, 1, 0))")
                    layout.append((p, "true"))
            try:
                grouped = self._execute(
                    conn,
                    f"SELECT {bucket} AS grp, {', '.join(agg_parts)} FROM {join} GROUP BY grp",
                )
            except ConnectorError:
                grouped = []
            group_rows = {str(r[0]): list(r[1:]) for r in grouped}
            eligible = {
                g
                for g in groups
                if group_rows.get(g) and group_rows[g][0] >= _DISCRIMINATOR_MIN_GROUP_ROWS
            }

            for g in eligible:
                row = group_rows[g]
                g_total = int(row[0])
                cursor = 1
                for p, kind in layout:
                    value = int(row[cursor] or 0)
                    cursor += 1
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    if kind == "non_null":
                        gs.null_rate = (g_total - value) / g_total if g_total else 0.0
                        gs._non_null = value  # type: ignore[attr-defined]
                    elif kind == "true":
                        nn = getattr(gs, "_non_null", 0)
                        gs.true_rate = value / nn if nn else None

            # Grouped percentile sketches, chunked to bound query width
            numeric_targets = [p for p in targets if p.quantiles and p.true_rate is None]
            for i in range(0, len(numeric_targets), self._GROUPED_PERCENTILE_CHUNK):
                chunk = numeric_targets[i : i + self._GROUPED_PERCENTILE_CHUNK]
                parts: list[str] = []
                for p in chunk:
                    expr = (
                        f'DATE_PART(EPOCH_SECOND, c."{p.column_name}")'
                        if is_datetime(p.data_type)
                        else f'c."{p.column_name}"'
                    )
                    parts.extend(f"APPROX_PERCENTILE({expr}, {pct})" for pct in PERCENTILE_GRID)
                try:
                    rows = self._execute(
                        conn,
                        f"SELECT {bucket} AS grp, {', '.join(parts)} FROM {join} GROUP BY grp",
                    )
                except ConnectorError:
                    continue
                n_grid = len(PERCENTILE_GRID)
                for row in rows:
                    g = str(row[0])
                    if g not in eligible:
                        continue
                    for j, p in enumerate(chunk):
                        qvals = row[1 + j * n_grid : 1 + (j + 1) * n_grid]
                        if all(q is not None for q in qvals):
                            stats[p.column_name].setdefault(g, GroupStats()).quantiles = sorted(
                                float(q) for q in qvals
                            )

            # Grouped top-N for categorical targets
            for p in targets:
                if not p.top_categories or p.true_rate is not None:
                    continue
                safe = f'c."{p.column_name}"'
                try:
                    rows = self._execute(
                        conn,
                        f"SELECT {bucket} AS grp, {safe}::VARCHAR AS v, "
                        f"COUNT(*) AS cnt FROM {join} WHERE {safe} IS NOT NULL "
                        f"GROUP BY grp, v "
                        f"QUALIFY ROW_NUMBER() OVER "
                        f"(PARTITION BY grp ORDER BY cnt DESC) <= 20",
                    )
                except ConnectorError:
                    continue
                totals: dict[str, int] = {}
                for g, v, c in rows:
                    if str(g) in eligible:
                        totals[str(g)] = totals.get(str(g), 0) + int(c)
                for g, v, c in rows:
                    g = str(g)
                    if g not in eligible:
                        continue
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    gs.top_categories.append(str(v))
                    gs.top_category_freqs.append(
                        int(c) / totals[g] if totals.get(g) else 0.0,
                    )

        return ConditionedChildProfile(
            child_table=child_table,
            parent_table=parent_table,
            parent_key_column=parent_key,
            child_fk_column=child_fk,
            conditioning_column=cond_col,
            discriminator=DiscriminatorProfile(
                column=cond_col,
                groups=groups,
                group_freqs=[counts.get(g, 0) / child_total for g in groups],
                collapsed=collapsed,
                source_distinct=cond_profile.distinct_count,
            ),
            column_group_stats={c: s for c, s in stats.items() if s},
            profiling_warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Relationship fan-out profiling
    # ------------------------------------------------------------------

    def profile_relationships(
        self,
        database: str,
        schema: str,
        rel_specs: list[tuple[str, str, str, str]],
    ) -> list[RelationshipProfile]:
        """Profile children-per-parent fan-out for each FK relationship.

        Three aggregate queries per relationship (still no row data):
          1. child totals + NULL-fk count
          2. fan-out stats over GROUP BY fk (nested aggregate)
          3. parent distinct key count
        """
        results: list[RelationshipProfile] = []
        conn = self._get_connection()
        try:
            for parent_table, parent_col, child_table, child_col in rel_specs:
                try:
                    results.append(
                        self._profile_one_relationship(
                            conn,
                            database,
                            schema,
                            parent_table,
                            parent_col,
                            child_table,
                            child_col,
                        )
                    )
                except ConnectorError:
                    logger.warning(
                        "Fan-out profiling failed for %s.%s -> %s.%s; "
                        "engine will use uniform fan-out.",
                        child_table,
                        child_col,
                        parent_table,
                        parent_col,
                    )
            return results
        finally:
            conn.close()

    def _profile_one_relationship(
        self,
        conn: Any,
        database: str,
        schema: str,
        parent_table: str,
        parent_col: str,
        child_table: str,
        child_col: str,
    ) -> RelationshipProfile:
        child_fqn = f'"{database}"."{schema}"."{child_table}"'
        parent_fqn = f'"{database}"."{schema}"."{parent_table}"'
        safe_fk = f'"{child_col}"'
        safe_pk = f'"{parent_col}"'

        totals = self._execute(
            conn,
            f"SELECT COUNT(*), COUNT_IF({safe_fk} IS NULL) FROM {child_fqn}",
        )[0]
        child_total = int(totals[0] or 0)
        null_fk = int(totals[1] or 0)

        pct_exprs = ", ".join(f"APPROX_PERCENTILE(c, {pct})" for pct in PERCENTILE_GRID)
        fanout_row = self._execute(
            conn,
            f"SELECT COUNT(*), MIN(c), MAX(c), AVG(c), {pct_exprs} "
            f"FROM (SELECT COUNT(*) AS c FROM {child_fqn} "
            f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk})",
        )[0]

        parent_distinct = int(
            self._execute(
                conn,
                f"SELECT COUNT(DISTINCT {safe_pk}) FROM {parent_fqn}",
            )[0][0]
            or 0
        )

        referenced_parents = int(fanout_row[0] or 0)
        quantiles = [float(q) for q in fanout_row[4 : 4 + len(PERCENTILE_GRID)] if q is not None]

        fanout_counts: list[float] = []
        if 0 < referenced_parents <= FANOUT_EXACT_THRESHOLD:
            count_rows = self._execute(
                conn,
                f"SELECT c FROM (SELECT COUNT(*) AS c FROM {child_fqn} "
                f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk}) "
                f"ORDER BY c",
            )
            fanout_counts = [float(r[0]) for r in count_rows]

        return RelationshipProfile(
            parent_table=parent_table,
            parent_column=parent_col,
            child_table=child_table,
            child_column=child_col,
            child_total_rows=child_total,
            child_null_fk_rate=null_fk / child_total if child_total else 0.0,
            fanout_min=float(fanout_row[1] or 0),
            fanout_max=float(fanout_row[2] or 0),
            fanout_avg=float(fanout_row[3] or 0),
            fanout_quantiles=quantiles if len(quantiles) == len(PERCENTILE_GRID) else [],
            fanout_counts=fanout_counts,
            parents_with_children_ratio=(
                min(referenced_parents / parent_distinct, 1.0) if parent_distinct else 1.0
            ),
        )


# ---------------------------------------------------------------------------
# Cross-table conditioning helpers (shared by Snowflake + SQLite profilers)
# ---------------------------------------------------------------------------


def _find_table_profile(
    table_profiles: dict[str, TableProfile],
    table: str,
) -> TableProfile | None:
    if table in table_profiles:
        return table_profiles[table]
    upper = table.upper()
    for name, profile in table_profiles.items():
        if name.upper() == upper:
            return profile
    return None


def _conditioning_guard(
    child_table: str,
    parent_table: str,
    cond_profile: ColumnProfile | None,
    cond_col: str,
) -> str | None:
    """Reason string when the conditioning column is unusable, else None."""
    if cond_profile is None:
        return (
            f"{child_table}: conditioning column {parent_table}.{cond_col} "
            "not found; cross-table conditioning disabled."
        )
    if cond_profile.total_rows - cond_profile.null_count == 0:
        return (
            f"{child_table}: conditioning column {parent_table}."
            f"{cond_profile.column_name} is all NULL; cross-table "
            "conditioning disabled."
        )
    if cond_profile.uniqueness is not None:
        return (
            f"{child_table}: conditioning column {parent_table}."
            f"{cond_profile.column_name} is unique per row; cross-table "
            "conditioning disabled."
        )
    return None


def _disabled_ccp(
    spec: tuple[str, str, str, str, str],
    warning: str,
) -> ConditionedChildProfile:
    """A no-op profile that only carries the disable warning to the job."""
    parent_table, parent_key, cond_col, child_table, child_fk = spec
    return ConditionedChildProfile(
        child_table=child_table,
        parent_table=parent_table,
        parent_key_column=parent_key,
        child_fk_column=child_fk,
        conditioning_column=cond_col,
        discriminator=DiscriminatorProfile(
            column=cond_col,
            groups=[],
            group_freqs=[],
        ),
        profiling_warnings=[warning],
    )


# ---------------------------------------------------------------------------
# Pattern classification SQL + shared classifier
# ---------------------------------------------------------------------------

# REGEXP_LIKE anchors to the full string in Snowflake. "[.]" avoids
# backslash-escaping through the SQL string literal layer.
_SNOWFLAKE_PATTERN_REGEXES: dict[str, str] = {
    "uuid": ("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
    "email": "[^@ ]+@[^@ ]+[.][^@ ]+",
    "digits": "[0-9]+",
    "hex": "[0-9a-fA-F]+",
}


def classify_pattern(match_counts: dict[str, int], non_null: int) -> str | None:
    """Pick the most specific pattern class matching >= threshold of values."""
    if non_null <= 0:
        return None
    for cls in PATTERN_CLASSES:
        if match_counts.get(cls, 0) / non_null >= PATTERN_MATCH_THRESHOLD:
            return cls
    return None
