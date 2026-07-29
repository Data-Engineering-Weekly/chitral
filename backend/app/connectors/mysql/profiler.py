"""
MySQLProfiler — aggregate statistics over MySQL tables.

Returns the same TableProfile / ColumnProfile dataclasses as SnowflakeProfiler
so the profile-driven generation engine works unchanged.

Privacy guarantee: only aggregate numbers are produced — no row data leaves
MySQL during profiling.
"""

from __future__ import annotations

import logging
from typing import Any

from app.connectors.base import BaseProfiler, ConnectorError
from app.connectors.mysql.client import MySQLConfig, map_mysql_type, resolve_mysql_schema
from app.connectors.snowflake.profiler import (
    _DISCRIMINATOR_MIN_GROUP_ROWS,
    DISCRIMINATOR_MAX_GROUPS,
    FANOUT_EXACT_THRESHOLD,
    OTHER_GROUP,
    PATTERN_CLASSES,
    PERCENTILE_GRID,
    ColumnProfile,
    ConditionedChildProfile,
    DiscriminatorProfile,
    GroupStats,
    RelationshipProfile,
    TableProfile,
    _conditioning_guard,
    _disabled_ccp,
    _find_table_profile,
    classify_pattern,
    derive_generation_hints,
    is_string_like,
)
from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical

logger = logging.getLogger(__name__)

_CATEGORICAL_MAX_DISTINCT = 500
_TOP_VALUES_LIMIT = 20

_MYSQL_PATTERN_REGEXES: dict[str, str] = {
    "uuid": ("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    "email": "^[^@ ]+@[^@ ]+\\.[^@ ]+$",
    "digits": "^[0-9]+$",
    "hex": "^[0-9a-fA-F]+$",
}


def _fqn(schema: str, table: str) -> str:
    return f"`{schema}`.`{table}`"


def _qcol(col: str) -> str:
    return f"`{col}`"


class MySQLProfiler(BaseProfiler):
    """Runs aggregate SQL against MySQL tables."""

    def __init__(self, config: MySQLConfig) -> None:
        self._config = config

    def _get_connection(self, database: str | None = None) -> Any:
        db = database or self._config.database
        if db != self._config.database:
            cfg = MySQLConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=db,
                port=self._config.port,
                ssl=self._config.ssl,
            )
            return cfg.connect()
        return self._config.connect()

    def _execute(
        self,
        conn: Any,
        sql: str,
        params: tuple | dict | None = None,
    ) -> list[tuple]:
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, params or ())
                if cursor.description is None:
                    return []
                return cursor.fetchall()
        except Exception as exc:
            raise ConnectorError("Profile query failed.", str(exc)) from exc

    def _collect_quantiles(
        self,
        conn: Any,
        value_expr: str,
        non_null: int,
        *,
        order_expr: str | None = None,
        where: str | None = None,
        from_clause: str | None = None,
    ) -> list[float] | None:
        """Exact quantiles at PERCENTILE_GRID using ROW_NUMBER (MySQL 8+)."""
        if non_null <= 0:
            return None
        order_expr = order_expr or value_expr
        targets = {
            pct: max(1, min(non_null, round(pct * non_null) or 1)) for pct in PERCENTILE_GRID
        }
        rn_list = ", ".join(str(rn) for rn in sorted(set(targets.values())))
        where_extra = f" AND {where}" if where else ""
        source = from_clause or "src"
        sql = (
            f"SELECT rn, v FROM ("
            f"  SELECT {value_expr} AS v, "
            f"         ROW_NUMBER() OVER (ORDER BY {order_expr}) AS rn "
            f"  FROM {source} WHERE {order_expr} IS NOT NULL{where_extra}"
            f") ranked WHERE rn IN ({rn_list})"
        )
        try:
            rows = self._execute(conn, sql)
        except ConnectorError:
            logger.warning("Quantile query failed for %s", value_expr)
            return None
        by_rn = {int(r[0]): r[1] for r in rows}
        try:
            return [float(by_rn[targets[pct]]) for pct in PERCENTILE_GRID]
        except (KeyError, TypeError, ValueError):
            return None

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
        schema = resolve_mysql_schema(schema, database)
        column_types = dict(column_types or {})
        fqn = _fqn(schema, table)
        conn = self._get_connection(database)
        try:
            exists = self._execute(
                conn,
                """
                SELECT 1 FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                  AND TABLE_TYPE = 'BASE TABLE'
                """,
                (schema, table),
            )
            if not exists:
                raise ConnectorError(
                    f"Table '{table}' was not found in {database}.{schema}. "
                    "Check that the selected data source contains the tables "
                    "you picked.",
                    f"information_schema.TABLES has no table named '{table}'",
                )

            total_rows = int(
                self._execute(
                    conn,
                    f"SELECT COUNT(*) FROM {fqn}",
                )[0][0]
                or 0
            )

            col_rows = self._execute(
                conn,
                """
                SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                ORDER BY ORDINAL_POSITION
                """,
                (schema, table),
            )
            col_info: list[tuple[str, str]] = []
            for col_name, data_type, column_type in col_rows:
                lb_type = column_types.get(col_name) or column_types.get(
                    col_name.upper(),
                    map_mysql_type(data_type, column_type),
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

            univ_parts: list[str] = []
            for col_name, _ in col_info:
                safe = _qcol(col_name)
                univ_parts.append(f"SUM(CASE WHEN {safe} IS NULL THEN 1 ELSE 0 END)")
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

            numeric_cols = [name for name, lb_type in col_info if is_numerical(lb_type)]
            if numeric_cols:
                num_parts: list[str] = []
                for col_name in numeric_cols:
                    safe = _qcol(col_name)
                    num_parts.extend(
                        [
                            f"MIN({safe})",
                            f"MAX({safe})",
                            f"AVG({safe})",
                            f"STDDEV_POP({safe})",
                        ]
                    )
                num_row = self._execute(
                    conn,
                    f"SELECT {', '.join(num_parts)} FROM {fqn}",
                )[0]
                for i, col_name in enumerate(numeric_cols):
                    p = profiles[col_name]
                    safe = _qcol(col_name)
                    offset = i * 4
                    if num_row[offset] is not None:
                        p.min_value = float(num_row[offset])
                        p.max_value = float(num_row[offset + 1])
                        p.mean_value = float(num_row[offset + 2])
                        if num_row[offset + 3] is not None:
                            p.stddev_value = float(num_row[offset + 3])
                        non_null = total_rows - p.null_count
                        qvals = self._collect_quantiles(
                            conn,
                            "v",
                            non_null,
                            order_expr="v",
                            from_clause=f"(SELECT {safe} AS v FROM {fqn}) src",
                        )
                        if qvals:
                            qvals[0] = p.min_value
                            qvals[-1] = p.max_value
                            p.quantiles = qvals

            datetime_cols = [name for name, lb_type in col_info if is_datetime(lb_type)]
            if datetime_cols:
                dt_parts: list[str] = []
                for col_name in datetime_cols:
                    safe = _qcol(col_name)
                    dt_parts.extend(
                        [
                            f"MIN({safe})",
                            f"MAX({safe})",
                        ]
                    )
                dt_row = self._execute(
                    conn,
                    f"SELECT {', '.join(dt_parts)} FROM {fqn}",
                )[0]
                for i, col_name in enumerate(datetime_cols):
                    p = profiles[col_name]
                    offset = i * 2
                    if dt_row[offset] is not None:
                        p.min_datetime = str(dt_row[offset])
                        p.max_datetime = str(dt_row[offset + 1])
                        safe = _qcol(col_name)
                        non_null = total_rows - p.null_count
                        qvals = self._collect_quantiles(
                            conn,
                            f"UNIX_TIMESTAMP({safe})",
                            non_null,
                            order_expr=safe,
                            from_clause=fqn,
                        )
                        if qvals:
                            p.quantiles = qvals

            boolean_cols = [name for name, lb_type in col_info if is_boolean(lb_type)]
            if boolean_cols:
                bool_parts = [
                    f"AVG(CASE WHEN {_qcol(c)} THEN 1.0 ELSE 0.0 END)" for c in boolean_cols
                ]
                bool_row = self._execute(
                    conn,
                    f"SELECT {', '.join(bool_parts)} FROM {fqn}",
                )[0]
                for i, col_name in enumerate(boolean_cols):
                    if bool_row[i] is not None:
                        profiles[col_name].true_rate = float(bool_row[i])

            string_cols = [
                name for name, lb_type in col_info if is_string_like(profiles[name].data_type)
            ]
            if string_cols:
                str_parts: list[str] = []
                pattern_slices: dict[str, int] = {}
                for col_name in string_cols:
                    safe = _qcol(col_name)
                    str_parts.extend(
                        [
                            f"MIN(CHAR_LENGTH(CAST({safe} AS CHAR)))",
                            f"MAX(CHAR_LENGTH(CAST({safe} AS CHAR)))",
                            f"AVG(CHAR_LENGTH(CAST({safe} AS CHAR)))",
                        ]
                    )
                    if self._needs_pattern_classification(profiles[col_name]):
                        pattern_slices[col_name] = len(str_parts)
                        for regex in _MYSQL_PATTERN_REGEXES.values():
                            escaped = regex.replace("'", "''")
                            str_parts.append(
                                f"SUM(CASE WHEN CAST({safe} AS CHAR) "
                                f"REGEXP '{escaped}' THEN 1 ELSE 0 END)",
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

            for col_name, _ in col_info:
                p = profiles[col_name]
                effective_type = p.data_type
                if (
                    not is_numerical(effective_type)
                    and not is_datetime(effective_type)
                    and 0 < p.distinct_count <= _CATEGORICAL_MAX_DISTINCT
                ):
                    safe = _qcol(col_name)
                    freq_rows = self._execute(
                        conn,
                        f"SELECT CAST({safe} AS CHAR), COUNT(*) AS freq "
                        f"FROM {fqn} WHERE {safe} IS NOT NULL "
                        f"GROUP BY {safe} ORDER BY freq DESC "
                        f"LIMIT {_CATEGORICAL_MAX_DISTINCT}",
                    )
                    if freq_rows:
                        total_non_null = total_rows - p.null_count
                        p.top_categories = [str(r[0]) for r in freq_rows]
                        p.top_category_freqs = [
                            int(r[1]) / total_non_null if total_non_null > 0 else 0.0
                            for r in freq_rows
                        ]

            columns = [profiles[name] for name, _ in col_info]
            for p in columns:
                derive_generation_hints(p)

            result = TableProfile(
                table_name=table,
                schema_name=schema,
                database=database,
                total_rows=total_rows,
                columns=columns,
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

    @staticmethod
    def _needs_pattern_classification(p: ColumnProfile) -> bool:
        non_null = p.total_rows - p.null_count
        return p.distinct_count > _CATEGORICAL_MAX_DISTINCT or (
            non_null > 0 and p.distinct_count >= non_null
        )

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

        safe_disc = f"CAST({_qcol(disc_col)} AS CHAR)"
        rows = self._execute(
            conn,
            f"SELECT {safe_disc}, COUNT(*) FROM {fqn} "
            f"WHERE {safe_disc} IS NOT NULL "
            f"GROUP BY 1 ORDER BY 2 DESC LIMIT {DISCRIMINATOR_MAX_GROUPS + 1}",
        )
        if not rows:
            result.profiling_warnings.append(
                f"{table}: discriminator group discovery failed for '{disc_col}'.",
            )
            return

        collapsed = len(rows) > DISCRIMINATOR_MAX_GROUPS
        named = rows[:DISCRIMINATOR_MAX_GROUPS]
        groups = [str(r[0]) for r in named]
        counts = {str(r[0]): int(r[1]) for r in named}
        if collapsed:
            counts[OTHER_GROUP] = total_rows - sum(counts.values())
            groups.append(OTHER_GROUP)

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

        if targets:
            agg_parts = ["COUNT(*)"]
            layout: list[tuple[ColumnProfile, str]] = []
            for p in targets:
                safe = _qcol(p.column_name)
                agg_parts.append(f"COUNT({safe})")
                layout.append((p, "non_null"))
                if p.true_rate is not None:
                    agg_parts.append(f"SUM(CASE WHEN {safe} THEN 1 ELSE 0 END)")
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
                cursor = 1
                for p, kind in layout:
                    value = int(row[cursor] or 0)
                    cursor += 1
                    if kind == "non_null" and value == 0:
                        continue
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    if kind == "true" and value:
                        gs.true_rate = value / max(
                            int(row[cursor - 2] or 1),
                            1,
                        )

            for p in targets:
                if not p.quantiles:
                    continue
                safe = _qcol(p.column_name)
                for g in eligible:
                    escaped_g = g.replace("'", "''")
                    qvals = self._collect_quantiles(
                        conn,
                        safe,
                        int(group_rows[g][0]),
                        from_clause=fqn,
                        where=f"{bucket} = '{escaped_g}'",
                    )
                    if qvals:
                        stats[p.column_name].setdefault(g, GroupStats()).quantiles = qvals

        result.discriminator = DiscriminatorProfile(
            column=disc_col,
            groups=groups,
            group_freqs=[counts.get(g, 0) / total_rows for g in groups],
            collapsed=collapsed,
            source_distinct=disc_profile.distinct_count,
        )
        for col_name, group_map in stats.items():
            if col_name in profiles:
                profiles[col_name].group_stats = group_map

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
        schema = resolve_mysql_schema(schema, database)
        results: list[RelationshipProfile] = []
        conn = self._get_connection(database)
        try:
            for parent_table, parent_col, child_table, child_col in rel_specs:
                try:
                    results.append(
                        self._profile_one_relationship(
                            conn,
                            schema,
                            parent_table,
                            parent_col,
                            child_table,
                            child_col,
                        )
                    )
                except ConnectorError:
                    logger.warning(
                        "Fan-out profiling failed for %s.%s -> %s.%s",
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
        schema: str,
        parent_table: str,
        parent_col: str,
        child_table: str,
        child_col: str,
    ) -> RelationshipProfile:
        child_fqn = _fqn(schema, child_table)
        parent_fqn = _fqn(schema, parent_table)
        safe_fk = _qcol(child_col)
        safe_pk = _qcol(parent_col)

        totals = self._execute(
            conn,
            f"SELECT COUNT(*), SUM(CASE WHEN {safe_fk} IS NULL THEN 1 ELSE 0 END) FROM {child_fqn}",
        )[0]
        child_total = int(totals[0] or 0)
        null_fk = int(totals[1] or 0)

        fanout_sub = (
            f"(SELECT COUNT(*) AS c FROM {child_fqn} "
            f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk}) fanout_sub"
        )
        fanout_row = self._execute(
            conn,
            f"SELECT COUNT(*), MIN(c), MAX(c), AVG(c) FROM {fanout_sub}",
        )[0]

        parent_distinct = int(
            self._execute(
                conn,
                f"SELECT COUNT(DISTINCT {safe_pk}) FROM {parent_fqn}",
            )[0][0]
            or 0
        )

        referenced_parents = int(fanout_row[0] or 0)
        quantiles = (
            self._collect_quantiles(
                conn,
                "c",
                referenced_parents,
                from_clause=fanout_sub,
            )
            or []
        )

        fanout_counts: list[float] = []
        if 0 < referenced_parents <= FANOUT_EXACT_THRESHOLD:
            count_rows = self._execute(
                conn,
                f"SELECT c FROM {fanout_sub} ORDER BY c",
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

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, Any] | None = None,
    ) -> list[ConditionedChildProfile]:
        """Profile profile conditioned children.

        Args:
            database: str.
            schema: str.
            specs: list[tuple[str, str, str, str, str]].
            table_profiles: dict[str, Any] | None.

        Returns:
            list[ConditionedChildProfile].
        """
        schema = resolve_mysql_schema(schema, database)
        table_profiles = table_profiles or {}
        results: list[ConditionedChildProfile] = []
        conn = self._get_connection(database)
        try:
            for spec in specs:
                parent_table, _parent_key, cond_col, child_table, _child_fk = spec
                parent_profile = _find_table_profile(table_profiles, parent_table)
                cond_profile = parent_profile.get_column(cond_col) if parent_profile else None
                guard = _conditioning_guard(
                    child_table,
                    parent_table,
                    cond_profile,
                    cond_col,
                )
                if guard:
                    results.append(_disabled_ccp(spec, guard))
                    continue
                try:
                    results.append(
                        self._profile_one_conditioned_child(
                            conn,
                            schema,
                            spec,
                            cond_profile,
                        )
                    )
                except ConnectorError as exc:
                    results.append(_disabled_ccp(spec, exc.user_message))
            return results
        finally:
            conn.close()

    def _profile_one_conditioned_child(
        self,
        conn: Any,
        schema: str,
        spec: tuple[str, str, str, str, str],
        cond_profile: ColumnProfile,
    ) -> ConditionedChildProfile:
        parent_table, parent_key, cond_col, child_table, child_fk = spec
        join = (
            f"{_fqn(schema, child_table)} c "
            f"JOIN {_fqn(schema, parent_table)} p "
            f"ON c.{_qcol(child_fk)} = p.{_qcol(parent_key)}"
        )
        safe_cond = f"CAST(p.{_qcol(cond_col)} AS CHAR)"
        child_total = int(
            self._execute(
                conn,
                f"SELECT COUNT(*) FROM {_fqn(schema, child_table)}",
            )[0][0]
            or 0
        )

        rows = self._execute(
            conn,
            f"SELECT {safe_cond}, COUNT(*) FROM {join} "
            f"WHERE {safe_cond} IS NOT NULL "
            f"GROUP BY 1 ORDER BY 2 DESC LIMIT {DISCRIMINATOR_MAX_GROUPS + 1}",
        )
        collapsed = len(rows) > DISCRIMINATOR_MAX_GROUPS
        named = rows[:DISCRIMINATOR_MAX_GROUPS]
        groups = [str(r[0]) for r in named]
        counts = {str(r[0]): int(r[1]) for r in named}
        if collapsed:
            counts[OTHER_GROUP] = child_total - sum(counts.values())
            groups.append(OTHER_GROUP)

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
        )
