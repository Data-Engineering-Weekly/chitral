"""
SQLiteProfiler — aggregate statistics over SQLite tables.

Mirrors SnowflakeProfiler but uses SQLite-compatible SQL. Returns the same
TableProfile / ColumnProfile dataclasses so the Synthesizer works unchanged.

When a _synthlayer_column_types metadata table exists (created by
import_csv_to_sqlite.py), original Snowflake types are used for type-aware
profiling. Otherwise SQLite type affinities are mapped.
"""

from __future__ import annotations

import logging
import math
import sqlite3
from typing import Any

from app.connectors.base import BaseProfiler, ConnectorError
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
from app.connectors.snowflake.profiler import (
    FANOUT_EXACT_THRESHOLD,
    PATTERN_CLASSES,
    PERCENTILE_GRID,
    ColumnProfile,
    RelationshipProfile,
    TableProfile,
    classify_pattern,
    derive_generation_hints,
    is_string_like,
)
from app.connectors.sqlite.client import detect_json_columns
from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical

logger = logging.getLogger(__name__)

_META_TABLE = "_synthlayer_column_types"

_CATEGORICAL_MAX_DISTINCT = 500
_JSON_CATEGORICAL_THRESHOLD = 50
_TOP_VALUES_LIMIT = 20
_DEFAULT_MAX_DEPTH = 3
_DEFAULT_MIN_PRESENCE_RATE = 0.01
_DEFAULT_MAX_VIRTUAL_COLS = 50
_LOW_CARDINALITY_THRESHOLD = 500
_JSON_PATH_STATS_MIN_PRESENCE = 0.05
_JSON_PATH_STATS_MAX_PATHS = 20

_HEX_CHAR = "[0-9a-fA-F]"
_UUID_GLOB = "-".join(_HEX_CHAR * n for n in (8, 4, 4, 4, 12))


def _sqlite_pattern_conditions(safe_col: str) -> list[str]:
    """SQL boolean conditions matching PATTERN_CLASSES order (uuid, email,
    digits, hex). SQLite has no REGEXP by default; GLOB matches the full
    string and supports character classes."""
    return [
        f"{safe_col} GLOB '{_UUID_GLOB}'",
        f"({safe_col} LIKE '%_@_%._%' AND {safe_col} NOT LIKE '% %')",
        f"({safe_col} NOT GLOB '*[^0-9]*' AND LENGTH({safe_col}) > 0)",
        f"({safe_col} NOT GLOB '*[^0-9a-fA-F]*' AND LENGTH({safe_col}) > 0)",
    ]


class SQLiteProfiler(BaseProfiler):
    """
    Runs aggregate SQL queries against a SQLite database to produce
    ColumnProfile / TableProfile objects identical to SnowflakeProfiler output.
    """

    def __init__(self, config: Any) -> None:
        self._config = config

    def _get_connection(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self._config.db_path)
            conn.row_factory = sqlite3.Row
            return conn
        except Exception as exc:
            raise ConnectorError(
                "Could not open SQLite database for profiling.",
                str(exc),
            ) from exc

    def _execute(self, conn: sqlite3.Connection, sql: str) -> list[tuple]:
        try:
            cursor = conn.execute(sql)
            return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError("Profile query failed.", str(exc)) from exc

    def _has_meta_table(self, conn: sqlite3.Connection) -> bool:
        cursor = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
            (_META_TABLE,),
        )
        return cursor.fetchone()[0] > 0

    def _get_column_types(
        self,
        conn: sqlite3.Connection,
        table: str,
    ) -> dict[str, str]:
        """Return {col_name: data_type} from metadata or PRAGMA.

        When no metadata table exists and a TEXT column appears to contain JSON
        (sampled from the first few non-null rows), it is reported as VARIANT so
        the profiler and synthesizer treat it as semi-structured data.
        """
        col_types: dict[str, str] = {}

        if self._has_meta_table(conn):
            rows = conn.execute(
                f"SELECT column_name, data_type FROM {_META_TABLE} WHERE table_name = ?",
                (table,),
            ).fetchall()
            for row in rows:
                col_types[row[0]] = row[1]
            if col_types:
                return col_types

        pragma_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        sqlite_type_map = {
            "INTEGER": "INTEGER",
            "INT": "INTEGER",
            "REAL": "FLOAT",
            "FLOAT": "FLOAT",
            "DOUBLE": "FLOAT",
            "NUMERIC": "DECIMAL",
            "BOOLEAN": "BOOLEAN",
            "BLOB": "BINARY",
        }
        text_cols: list[str] = []
        for row in pragma_rows:
            raw = row[2].upper().split("(")[0].strip() if row[2] else "TEXT"
            mapped = sqlite_type_map.get(raw, "VARCHAR")
            col_types[row[1]] = mapped
            if mapped == "VARCHAR":
                text_cols.append(row[1])

        if text_cols:
            json_cols = detect_json_columns(conn, table, text_cols)
            for col_name in json_cols:
                col_types[col_name] = "VARIANT"

        return col_types

    def _has_json_support(self, conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("SELECT json('{}')").fetchone()
            return True
        except Exception:
            return False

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
        """Profile profile table.

        Args:
            database: str.
            schema: str.
            table: str.
            column_types: dict[str, str] | None.
            discriminator_column: str | None.

        Returns:
            TableProfile.
        """
        column_types = column_types or {}
        conn = self._get_connection()
        try:
            # Pre-flight: a missing table means the data source and the canvas
            # are out of sync — say so instead of a generic query failure.
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
                (table,),
            ).fetchone()
            if exists is None:
                raise ConnectorError(
                    f"Table '{table}' was not found in the source database. "
                    "Check that the selected data source contains the tables "
                    "you picked — the canvas may have been imported from a "
                    "different database.",
                    f"sqlite_master has no table named '{table}'",
                )

            row_count_rows = self._execute(conn, f'SELECT COUNT(*) FROM "{table}"')
            total_rows: int = row_count_rows[0][0] if row_count_rows else 0

            db_col_types = self._get_column_types(conn, table)
            for k, v in db_col_types.items():
                if k not in column_types:
                    column_types[k] = v

            pragma_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()

            col_info: list[tuple[str, str]] = []
            for prow in pragma_rows:
                col_name = prow[1]
                lb_type = column_types.get(col_name, column_types.get(col_name.upper(), "VARCHAR"))
                col_info.append((col_name, lb_type))

            has_json = self._has_json_support(conn)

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
                univ_parts.append(
                    f"SUM(CASE WHEN {safe} IS NULL THEN 1 ELSE 0 END)",
                )
                univ_parts.append(f"COUNT(DISTINCT {safe})")

            univ_row = self._execute(
                conn,
                f'SELECT {", ".join(univ_parts)} FROM "{table}"',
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

            # -- Batch 2: numeric stats (min/max/avg/stddev) --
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
                            f"AVG({safe} * {safe})",
                        ]
                    )
                num_row = self._execute(
                    conn,
                    f'SELECT {", ".join(num_parts)} FROM "{table}"',
                )[0]

                for i, col_name in enumerate(numeric_cols):
                    p = profiles[col_name]
                    offset = i * 4
                    if num_row[offset] is not None:
                        try:
                            p.min_value = float(num_row[offset])
                            p.max_value = float(num_row[offset + 1])
                            p.mean_value = float(num_row[offset + 2])
                            avg_val = float(num_row[offset + 2])
                            avg_sq = float(num_row[offset + 3])
                            variance = avg_sq - avg_val * avg_val
                            p.stddev_value = math.sqrt(max(variance, 0.0))
                        except (ValueError, TypeError):
                            logger.warning(
                                "Column %s.%s is typed %s but contains "
                                "non-numeric data; falling back to "
                                "categorical profiling.",
                                table,
                                col_name,
                                p.data_type,
                            )
                            p.data_type = "VARCHAR"

                # Quantile sketch per numeric column (no APPROX_PERCENTILE in
                # SQLite — exact order statistics via ROW_NUMBER instead).
                for col_name in numeric_cols:
                    p = profiles[col_name]
                    if p.min_value is None or is_string_like(p.data_type):
                        continue
                    qvals = self._collect_quantiles(
                        conn,
                        table,
                        f'"{col_name}"',
                        non_null=total_rows - p.null_count,
                    )
                    if qvals:
                        p.quantiles = qvals

            # -- Batch 3: datetime stats (min/max) --
            datetime_cols = [name for name, lb_type in col_info if is_datetime(lb_type)]
            if datetime_cols:
                dt_parts: list[str] = []
                for col_name in datetime_cols:
                    safe = f'"{col_name}"'
                    dt_parts.extend([f"MIN({safe})", f"MAX({safe})"])
                dt_row = self._execute(
                    conn,
                    f'SELECT {", ".join(dt_parts)} FROM "{table}"',
                )[0]

                for i, col_name in enumerate(datetime_cols):
                    p = profiles[col_name]
                    offset = i * 2
                    if dt_row[offset] is not None:
                        p.min_datetime = str(dt_row[offset])
                        p.max_datetime = str(dt_row[offset + 1])

                # Epoch-second quantile sketch. ISO-formatted text sorts
                # chronologically, so ORDER BY the raw column is correct.
                for col_name in datetime_cols:
                    p = profiles[col_name]
                    if p.min_datetime is None:
                        continue
                    qvals = self._collect_quantiles(
                        conn,
                        table,
                        f"CAST(strftime('%s', \"{col_name}\") AS REAL)",
                        non_null=total_rows - p.null_count,
                        order_expr=f'"{col_name}"',
                    )
                    if qvals and all(q is not None for q in qvals):
                        p.quantiles = qvals

            # -- Boolean true rates --
            boolean_cols = [name for name, lb_type in col_info if is_boolean(lb_type)]
            if boolean_cols:
                bool_parts = [
                    f"SUM(CASE WHEN \"{c}\" IN (1, '1', 'true', 'TRUE', 'True') "
                    f'THEN 1.0 ELSE 0.0 END) / COUNT("{c}")'
                    for c in boolean_cols
                ]
                bool_row = self._execute(
                    conn,
                    f'SELECT {", ".join(bool_parts)} FROM "{table}"',
                )[0]
                for i, col_name in enumerate(boolean_cols):
                    if bool_row[i] is not None:
                        profiles[col_name].true_rate = float(bool_row[i])

            # -- String length stats + pattern classification --
            string_cols = [
                name for name, lb_type in col_info if is_string_like(profiles[name].data_type)
            ]
            if string_cols:
                str_parts: list[str] = []
                pattern_offsets: dict[str, int] = {}
                for col_name in string_cols:
                    safe = f'"{col_name}"'
                    str_parts.extend(
                        [
                            f"MIN(LENGTH({safe}))",
                            f"MAX(LENGTH({safe}))",
                            f"AVG(LENGTH({safe}))",
                        ]
                    )
                    p = profiles[col_name]
                    non_null = total_rows - p.null_count
                    if p.distinct_count > _CATEGORICAL_MAX_DISTINCT or (
                        non_null > 0 and p.distinct_count >= non_null
                    ):
                        pattern_offsets[col_name] = len(str_parts)
                        str_parts.extend(
                            f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END)"
                            for cond in _sqlite_pattern_conditions(safe)
                        )
                str_row = self._execute(
                    conn,
                    f'SELECT {", ".join(str_parts)} FROM "{table}"',
                )[0]

                offset = 0
                for col_name in string_cols:
                    p = profiles[col_name]
                    if str_row[offset] is not None:
                        p.min_length = int(str_row[offset])
                        p.max_length = int(str_row[offset + 1])
                        p.avg_length = float(str_row[offset + 2])
                    offset += 3
                    if col_name in pattern_offsets:
                        non_null = total_rows - p.null_count
                        match_counts = {
                            cls: int(str_row[offset + j] or 0)
                            for j, cls in enumerate(PATTERN_CLASSES)
                        }
                        p.pattern_class = classify_pattern(match_counts, non_null)
                        offset += len(PATTERN_CLASSES)

            # -- Per-column: categorical value set (requires GROUP BY) --
            # Full distinct set (capped at _CATEGORICAL_MAX_DISTINCT) so
            # free-text columns keep a real-value pool for generation.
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
                        f"SELECT CAST({safe} AS TEXT), COUNT(*) AS freq "
                        f'FROM "{table}" '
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
                if (
                    has_json
                    and is_json(lb_type)
                    and p.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - p.null_count
                    if total_json_rows > 0:
                        try:
                            js = self._discover_json_schema(
                                conn,
                                table,
                                col_name,
                                total_json_rows,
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

    # ------------------------------------------------------------------
    # Conditional profiling (discriminator column)
    # ------------------------------------------------------------------

    def _profile_discriminator(
        self,
        conn: sqlite3.Connection,
        table: str,
        disc_col: str,
        profiles: dict[str, ColumnProfile],
        total_rows: int,
        result: TableProfile,
    ) -> None:
        """Per-group stats for groupable columns, bucketed by disc_col.

        Top DISCRIMINATOR_MAX_GROUPS values become named groups; rarer
        values collapse into OTHER_GROUP. Unusable discriminators (missing,
        all-null, unique) disable conditioning with a profiling warning.
        """
        from app.connectors.snowflake.profiler import (
            _DISCRIMINATOR_MIN_GROUP_ROWS,
            DISCRIMINATOR_MAX_GROUPS,
            OTHER_GROUP,
            DiscriminatorProfile,
            GroupStats,
        )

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

        safe_disc = f'CAST("{disc_col}" AS TEXT)'
        try:
            rows = self._execute(
                conn,
                f'SELECT {safe_disc}, COUNT(*) FROM "{table}" '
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
        named_total = sum(counts.values())
        if collapsed:
            counts[OTHER_GROUP] = total_rows - named_total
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

        # Columns worth conditioning (engine excludes pk/fk/json later too)
        targets = [
            p
            for p in profiles.values()
            if p.column_name.upper() != disc_col.upper()
            and p.uniqueness is None
            and not is_json(p.data_type)
            and (p.quantiles or p.top_categories or p.true_rate is not None)
        ]
        if not targets:
            result.discriminator = DiscriminatorProfile(
                column=disc_col,
                groups=groups,
                group_freqs=[counts[g] / total_rows for g in groups],
                collapsed=collapsed,
                source_distinct=disc_profile.distinct_count,
            )
            return

        # One grouped pass: per group, total rows + per-column non-null
        # counts (+ boolean true counts).
        agg_parts = ["COUNT(*)"]
        layout: list[tuple[ColumnProfile, str]] = []
        for p in targets:
            safe = f'"{p.column_name}"'
            agg_parts.append(f"COUNT({safe})")
            layout.append((p, "non_null"))
            if p.true_rate is not None:
                agg_parts.append(
                    f"SUM(CASE WHEN {safe} IN (1, '1', 'true', 'TRUE', 'True') THEN 1 ELSE 0 END)",
                )
                layout.append((p, "true"))

        grouped = self._execute(
            conn,
            f'SELECT {bucket} AS grp, {", ".join(agg_parts)} FROM "{table}" GROUP BY grp',
        )
        group_rows: dict[str, list] = {str(r[0]): list(r[1:]) for r in grouped}

        stats: dict[str, dict[str, GroupStats]] = {p.column_name: {} for p in targets}
        eligible_groups = [
            g
            for g in groups
            if group_rows.get(g) and group_rows[g][0] >= _DISCRIMINATOR_MIN_GROUP_ROWS
        ]
        skipped = [g for g in groups if g not in eligible_groups]
        if skipped:
            result.profiling_warnings.append(
                f"{table}: discriminator group(s) {', '.join(skipped)} have "
                f"fewer than {_DISCRIMINATOR_MIN_GROUP_ROWS} rows; they use "
                "the base (unconditioned) profile.",
            )

        for g in eligible_groups:
            row = group_rows[g]
            g_total = int(row[0])
            cursor = 1
            per_col: dict[str, dict] = {}
            for p, kind in layout:
                per_col.setdefault(p.column_name, {})[kind] = int(row[cursor] or 0)
                cursor += 1
            g_where = f"({bucket}) = '" + g.replace("'", "''") + "'"

            for p in targets:
                info = per_col[p.column_name]
                g_non_null = info["non_null"]
                gs = GroupStats(
                    null_rate=(g_total - g_non_null) / g_total if g_total else 0.0,
                )
                if p.true_rate is not None and g_non_null > 0:
                    gs.true_rate = info.get("true", 0) / g_non_null
                elif p.quantiles and is_datetime(p.data_type):
                    gs.quantiles = self._collect_quantiles(
                        conn,
                        table,
                        f"CAST(strftime('%s', \"{p.column_name}\") AS REAL)",
                        non_null=g_non_null,
                        order_expr=f'"{p.column_name}"',
                        where=g_where,
                    )
                elif p.quantiles:
                    gs.quantiles = self._collect_quantiles(
                        conn,
                        table,
                        f'"{p.column_name}"',
                        non_null=g_non_null,
                        where=g_where,
                    )
                stats[p.column_name][g] = gs

        # Per-group top-N for categorical targets (one window query per col)
        for p in targets:
            if not p.top_categories or p.true_rate is not None:
                continue
            safe = f'"{p.column_name}"'
            try:
                rows = self._execute(
                    conn,
                    f"SELECT grp, v, c FROM ("
                    f"  SELECT {bucket} AS grp, CAST({safe} AS TEXT) AS v, "
                    f"         COUNT(*) AS c, "
                    f"         ROW_NUMBER() OVER (PARTITION BY {bucket} "
                    f"           ORDER BY COUNT(*) DESC) AS rn "
                    f'  FROM "{table}" WHERE {safe} IS NOT NULL '
                    f"  GROUP BY grp, v"
                    f") WHERE rn <= {_TOP_VALUES_LIMIT}",
                )
            except ConnectorError:
                continue
            per_group_total: dict[str, int] = {}
            for g, v, c in rows:
                g = str(g)
                if g in stats[p.column_name]:
                    per_group_total[g] = per_group_total.get(g, 0) + int(c)
            for g, v, c in rows:
                g = str(g)
                gs = stats[p.column_name].get(g)
                if gs is None:
                    continue
                gs.top_categories.append(str(v))
                gs.top_category_freqs.append(
                    int(c) / per_group_total[g] if per_group_total.get(g) else 0.0,
                )

        for p in targets:
            populated = {g: gs for g, gs in stats[p.column_name].items()}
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
    # Quantile sketch via exact order statistics
    # ------------------------------------------------------------------

    def _collect_quantiles(
        self,
        conn: sqlite3.Connection,
        table: str,
        value_expr: str,
        non_null: int,
        order_expr: str | None = None,
        where: str | None = None,
        from_clause: str | None = None,
    ) -> list[float] | None:
        """Exact quantiles at PERCENTILE_GRID using ROW_NUMBER.

        Selects only the len(PERCENTILE_GRID) rows at the target ranks —
        one ordered scan per column, no row data beyond the grid values.
        from_clause overrides the default ``"{table}"`` source (used by
        cross-table conditioning for child↔parent joins).
        """
        if non_null <= 0:
            return None
        order_expr = order_expr or value_expr
        targets = {
            pct: max(1, min(non_null, round(pct * non_null) or 1)) for pct in PERCENTILE_GRID
        }
        rn_list = ", ".join(str(rn) for rn in sorted(set(targets.values())))
        where_extra = f" AND {where}" if where else ""
        source = from_clause or f'"{table}"'
        sql = (
            f"SELECT rn, v FROM ("
            f"  SELECT {value_expr} AS v, "
            f"         ROW_NUMBER() OVER (ORDER BY {order_expr}) AS rn "
            f"  FROM {source} WHERE {order_expr} IS NOT NULL{where_extra}"
            f") WHERE rn IN ({rn_list})"
        )
        try:
            rows = self._execute(conn, sql)
        except ConnectorError:
            logger.warning("Quantile query failed for %s (%s)", table, value_expr)
            return None
        by_rn = {int(r[0]): r[1] for r in rows}
        try:
            return [float(by_rn[targets[pct]]) for pct in PERCENTILE_GRID]
        except (KeyError, TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Cross-table conditioning (F5)
    # ------------------------------------------------------------------

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, TableProfile] | None = None,
    ) -> list:
        """Child column stats bucketed by a PARENT attribute over the join.

        Mirrors _profile_discriminator with every aggregate running over
        ``child c JOIN parent p ON c.fk = p.pk`` and buckets on the parent
        side. Spec: (parent_table, parent_key_col, conditioning_col,
        child_table, child_fk_col).
        """
        table_profiles = table_profiles or {}
        results = []
        conn = self._get_connection()
        try:
            for spec in specs:
                ccp = self._profile_one_conditioned_child(
                    conn,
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
        conn: sqlite3.Connection,
        spec: tuple[str, str, str, str, str],
        table_profiles: dict[str, TableProfile],
    ):
        from app.connectors.snowflake.profiler import (
            _DISCRIMINATOR_MIN_GROUP_ROWS,
            DISCRIMINATOR_MAX_GROUPS,
            OTHER_GROUP,
            ConditionedChildProfile,
            DiscriminatorProfile,
            GroupStats,
            _conditioning_guard,
            _disabled_ccp,
            _find_table_profile,
        )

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

        join = f'"{child_table}" c JOIN "{parent_table}" p ON c."{child_fk}" = p."{parent_key}"'
        safe_cond = f'CAST(p."{cond_col}" AS TEXT)'

        # Group discovery over the JOIN (freqs are child-row shares)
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
            agg_parts = ["COUNT(*)"]
            layout: list[tuple[ColumnProfile, str]] = []
            for p in targets:
                safe = f'c."{p.column_name}"'
                agg_parts.append(f"COUNT({safe})")
                layout.append((p, "non_null"))
                if p.true_rate is not None:
                    agg_parts.append(
                        f"SUM(CASE WHEN {safe} IN (1, '1', 'true', 'TRUE', 'True') "
                        f"THEN 1 ELSE 0 END)",
                    )
                    layout.append((p, "true"))

            try:
                grouped = self._execute(
                    conn,
                    f"SELECT {bucket} AS grp, {', '.join(agg_parts)} FROM {join} GROUP BY grp",
                )
            except ConnectorError:
                grouped = []
            group_rows: dict[str, list] = {str(r[0]): list(r[1:]) for r in grouped}
            eligible = [
                g
                for g in groups
                if group_rows.get(g) and group_rows[g][0] >= _DISCRIMINATOR_MIN_GROUP_ROWS
            ]
            skipped = [g for g in groups if g not in eligible]
            if skipped:
                warnings.append(
                    f"{child_table}: conditioning group(s) {', '.join(skipped)} "
                    f"have fewer than {_DISCRIMINATOR_MIN_GROUP_ROWS} child "
                    "rows; they use the base (unconditioned) profile.",
                )

            for g in eligible:
                row = group_rows[g]
                g_total = int(row[0])
                cursor = 1
                per_col: dict[str, dict] = {}
                for p, kind in layout:
                    per_col.setdefault(p.column_name, {})[kind] = int(row[cursor] or 0)
                    cursor += 1
                g_where = f"({bucket}) = '" + g.replace("'", "''") + "'"

                for p in targets:
                    info = per_col[p.column_name]
                    g_non_null = info["non_null"]
                    gs = GroupStats(
                        null_rate=(g_total - g_non_null) / g_total if g_total else 0.0,
                    )
                    if p.true_rate is not None and g_non_null > 0:
                        gs.true_rate = info.get("true", 0) / g_non_null
                    elif p.quantiles and is_datetime(p.data_type):
                        gs.quantiles = self._collect_quantiles(
                            conn,
                            child_table,
                            f"CAST(strftime('%s', c.\"{p.column_name}\") AS REAL)",
                            non_null=g_non_null,
                            order_expr=f'c."{p.column_name}"',
                            where=g_where,
                            from_clause=join,
                        )
                    elif p.quantiles:
                        gs.quantiles = self._collect_quantiles(
                            conn,
                            child_table,
                            f'c."{p.column_name}"',
                            non_null=g_non_null,
                            where=g_where,
                            from_clause=join,
                        )
                    stats[p.column_name][g] = gs

            # Per-group top-N for categorical targets over the join
            for p in targets:
                if not p.top_categories or p.true_rate is not None:
                    continue
                safe = f'c."{p.column_name}"'
                try:
                    rows = self._execute(
                        conn,
                        f"SELECT grp, v, cnt FROM ("
                        f"  SELECT {bucket} AS grp, CAST({safe} AS TEXT) AS v, "
                        f"         COUNT(*) AS cnt, "
                        f"         ROW_NUMBER() OVER (PARTITION BY {bucket} "
                        f"           ORDER BY COUNT(*) DESC) AS rn "
                        f"  FROM {join} WHERE {safe} IS NOT NULL "
                        f"  GROUP BY grp, v"
                        f") WHERE rn <= {_TOP_VALUES_LIMIT}",
                    )
                except ConnectorError:
                    continue
                per_group_total: dict[str, int] = {}
                for g, v, c in rows:
                    g = str(g)
                    if g in stats[p.column_name]:
                        per_group_total[g] = per_group_total.get(g, 0) + int(c)
                for g, v, c in rows:
                    g = str(g)
                    gs = stats[p.column_name].get(g)
                    if gs is None:
                        continue
                    gs.top_categories.append(str(v))
                    gs.top_category_freqs.append(
                        int(c) / per_group_total[g] if per_group_total.get(g) else 0.0,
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
        """Profile profile relationships.

        Args:
            database: str.
            schema: str.
            rel_specs: list[tuple[str, str, str, str]].

        Returns:
            list[RelationshipProfile].
        """
        results: list[RelationshipProfile] = []
        conn = self._get_connection()
        try:
            for parent_table, parent_col, child_table, child_col in rel_specs:
                try:
                    results.append(
                        self._profile_one_relationship(
                            conn,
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
        conn: sqlite3.Connection,
        parent_table: str,
        parent_col: str,
        child_table: str,
        child_col: str,
    ) -> RelationshipProfile:
        safe_fk = f'"{child_col}"'
        grouped = (
            f'SELECT COUNT(*) AS c FROM "{child_table}" '
            f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk}"
        )

        totals = self._execute(
            conn,
            f"SELECT COUNT(*), SUM(CASE WHEN {safe_fk} IS NULL THEN 1 ELSE 0 END) "
            f'FROM "{child_table}"',
        )[0]
        child_total = int(totals[0] or 0)
        null_fk = int(totals[1] or 0)

        agg = self._execute(
            conn,
            f"SELECT COUNT(*), MIN(c), MAX(c), AVG(c) FROM ({grouped})",
        )[0]
        referenced_parents = int(agg[0] or 0)

        quantiles: list[float] = []
        if referenced_parents > 0:
            targets = {
                pct: max(1, min(referenced_parents, round(pct * referenced_parents) or 1))
                for pct in PERCENTILE_GRID
            }
            rn_list = ", ".join(str(rn) for rn in sorted(set(targets.values())))
            rows = self._execute(
                conn,
                f"SELECT rn, c FROM ("
                f"  SELECT c, ROW_NUMBER() OVER (ORDER BY c) AS rn FROM ({grouped})"
                f") WHERE rn IN ({rn_list})",
            )
            by_rn = {int(r[0]): float(r[1]) for r in rows}
            if all(targets[pct] in by_rn for pct in PERCENTILE_GRID):
                quantiles = [by_rn[targets[pct]] for pct in PERCENTILE_GRID]

        parent_distinct = int(
            self._execute(
                conn,
                f'SELECT COUNT(DISTINCT "{parent_col}") FROM "{parent_table}"',
            )[0][0]
            or 0
        )

        fanout_counts: list[float] = []
        if 0 < referenced_parents <= FANOUT_EXACT_THRESHOLD:
            count_rows = self._execute(
                conn,
                f"SELECT c FROM ({grouped}) ORDER BY c",
            )
            fanout_counts = [float(r[0]) for r in count_rows]

        return RelationshipProfile(
            parent_table=parent_table,
            parent_column=parent_col,
            child_table=child_table,
            child_column=child_col,
            child_total_rows=child_total,
            child_null_fk_rate=null_fk / child_total if child_total else 0.0,
            fanout_min=float(agg[1] or 0),
            fanout_max=float(agg[2] or 0),
            fanout_avg=float(agg[3] or 0),
            fanout_quantiles=quantiles,
            fanout_counts=fanout_counts,
            parents_with_children_ratio=(
                min(referenced_parents / parent_distinct, 1.0) if parent_distinct else 1.0
            ),
        )

    # ------------------------------------------------------------------
    # JSON schema discovery (SQLite json_each/json_tree)
    # ------------------------------------------------------------------

    def _collect_json_path_stats(
        self,
        conn: sqlite3.Connection,
        table: str,
        json_col: str,
        fields: list[JsonFieldInfo],
    ) -> None:
        """Numeric quantiles / avg string length per qualifying TOP-LEVEL
        path (nested paths get random values at generation time)."""
        safe_col = f'"{json_col}"'
        candidates = [
            fi
            for fi in fields
            if "." not in fi.key_path
            and fi.presence_rate >= _JSON_PATH_STATS_MIN_PRESENCE
            and ("number" in fi.type_mix or "string" in fi.type_mix)
        ][:_JSON_PATH_STATS_MAX_PATHS]

        for fi in candidates:
            json_path = "$." + fi.key_path
            extract = f"json_extract({safe_col}, '{json_path}')"
            if "string" in fi.type_mix:
                try:
                    row = self._execute(
                        conn,
                        f'SELECT AVG(LENGTH({extract})) FROM "{table}" WHERE {extract} IS NOT NULL',
                    )[0]
                    if row[0] is not None:
                        fi.avg_length = float(row[0])
                except ConnectorError:
                    continue
            if "number" in fi.type_mix and not fi.top_values:
                try:
                    cnt = int(
                        self._execute(
                            conn,
                            f'SELECT COUNT(*) FROM "{table}" '
                            f"WHERE typeof({extract}) IN ('integer', 'real')",
                        )[0][0]
                        or 0
                    )
                    qvals = self._collect_quantiles(
                        conn,
                        table,
                        f"CAST({extract} AS REAL)",
                        non_null=cnt,
                        order_expr=(
                            f"CASE WHEN typeof({extract}) IN ('integer', 'real') THEN {extract} END"
                        ),
                    )
                    if qvals:
                        fi.numeric_quantiles = qvals
                except ConnectorError:
                    continue

    def _discover_json_schema(
        self,
        conn: sqlite3.Connection,
        table: str,
        json_col: str,
        total_json_rows: int,
    ) -> JsonColumnSchema:
        """Discover JSON key paths using SQLite's json_tree function."""
        safe_col = f'"{json_col}"'

        discovery_sql = (
            f"SELECT "
            f"  jt.fullkey, jt.type, COUNT(*) AS occ, COUNT(DISTINCT jt.value) AS dist "
            f'FROM "{table}", json_tree({safe_col}) jt '
            f'WHERE jt.type NOT IN ("object", "array") '
            f"  AND {safe_col} IS NOT NULL "
            f"GROUP BY jt.fullkey, jt.type "
            f"ORDER BY occ DESC "
            f"LIMIT 200"
        )

        try:
            rows = conn.execute(discovery_sql).fetchall()
        except Exception as exc:
            raise ConnectorError(
                f"JSON schema discovery failed for column '{json_col}'.",
                str(exc),
            ) from exc

        if not rows:
            return JsonColumnSchema(
                column_name=json_col,
                total_json_rows=total_json_rows,
                fields=[],
            )

        sqlite_type_map = {
            "text": "string",
            "integer": "number",
            "real": "number",
            "true": "boolean",
            "false": "boolean",
            "null": "string",
        }

        path_info: dict[str, dict[str, Any]] = {}
        for fullkey, jtype, occ, dist in rows:
            key_path = str(fullkey).lstrip("$.").replace("[", "").replace("]", "")
            if not key_path or key_path.count(".") + 1 > _DEFAULT_MAX_DEPTH:
                continue

            vtype = sqlite_type_map.get(str(jtype).lower(), "string")
            if key_path in path_info:
                existing = path_info[key_path]
                existing["occ"] += int(occ)
                existing["dist"] = max(existing["dist"], int(dist))
                existing["type_counts"][vtype] = existing["type_counts"].get(vtype, 0) + int(occ)
                if existing["vtype"] != vtype:
                    existing["vtype"] = "mixed"
            else:
                path_info[key_path] = {
                    "vtype": vtype,
                    "occ": int(occ),
                    "dist": int(dist),
                    "type_counts": {vtype: int(occ)},
                }

        qualified: list[tuple[str, dict[str, Any]]] = []
        for kp, info in path_info.items():
            pr = info["occ"] / total_json_rows
            if pr >= _DEFAULT_MIN_PRESENCE_RATE:
                info["presence_rate"] = pr
                qualified.append((kp, info))

        qualified.sort(key=lambda x: x[1]["presence_rate"], reverse=True)
        qualified = qualified[:_DEFAULT_MAX_VIRTUAL_COLS]

        fields: list[JsonFieldInfo] = []
        for kp, info in qualified:
            top_values: list[str] = []
            top_freqs: list[float] = []

            # top-level paths only — nested values are random at generation
            if "." not in kp and info["dist"] <= _LOW_CARDINALITY_THRESHOLD:
                top_values, top_freqs = self._fetch_top_json_values(
                    conn,
                    table,
                    json_col,
                    kp,
                    info["occ"],
                )

            occ = info["occ"]
            type_mix = {t: c / occ for t, c in info["type_counts"].items()} if occ > 0 else {}

            fields.append(
                JsonFieldInfo(
                    key_path=kp,
                    value_type=info["vtype"],
                    presence_rate=info["presence_rate"],
                    distinct_count=info["dist"],
                    top_values=top_values,
                    top_freqs=top_freqs,
                    type_mix=type_mix,
                )
            )

        self._collect_json_path_stats(conn, table, json_col, fields)

        return JsonColumnSchema(
            column_name=json_col,
            total_json_rows=total_json_rows,
            fields=fields,
        )

    def _fetch_top_json_values(
        self,
        conn: sqlite3.Connection,
        table: str,
        json_col: str,
        key_path: str,
        total_occurrences: int,
    ) -> tuple[list[str], list[float]]:
        safe_col = f'"{json_col}"'
        json_path = "$." + key_path

        sql = (
            f"SELECT json_extract({safe_col}, '{json_path}') AS val, COUNT(*) AS freq "
            f'FROM "{table}" '
            f"WHERE json_extract({safe_col}, '{json_path}') IS NOT NULL "
            f"GROUP BY val ORDER BY freq DESC LIMIT {_TOP_VALUES_LIMIT}"
        )
        try:
            rows = conn.execute(sql).fetchall()
        except Exception:
            logger.warning("Failed to fetch top values for %s.%s", json_col, key_path)
            return [], []

        if not rows or total_occurrences <= 0:
            return [], []

        top_values = [str(r[0]) for r in rows]
        top_freqs = [int(r[1]) / total_occurrences for r in rows]
        return top_values, top_freqs
