"""
PostgresProfiler — aggregate statistics over PostgreSQL tables.

Returns the same TableProfile / ColumnProfile dataclasses as SnowflakeProfiler
so the profile-driven generation engine works unchanged.

Privacy guarantee: only aggregate numbers are produced — no row data leaves
PostgreSQL during profiling.
"""

from __future__ import annotations

import logging
from typing import Any

from app.connectors.base import BaseProfiler, ConnectorError
from app.connectors.postgres.client import PostgresConfig, map_postgres_type
from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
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
from app.connectors.types import JSON_TYPES as _JSON_TYPES
from app.connectors.types import is_boolean, is_datetime, is_json, is_numerical

logger = logging.getLogger(__name__)

_CATEGORICAL_MAX_DISTINCT = 500
_JSON_CATEGORICAL_THRESHOLD = 50
_TOP_VALUES_LIMIT = 20
_DEFAULT_MAX_DEPTH = 3
_DEFAULT_MIN_PRESENCE_RATE = 0.01

_PG_PATTERN_REGEXES: dict[str, str] = {
    "uuid": ("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    "email": "^[^@ ]+@[^@ ]+\\.[^@ ]+$",
    "digits": "^[0-9]+$",
    "hex": "^[0-9a-fA-F]+$",
}


def _fqn(schema: str, table: str) -> str:
    return f'"{schema}"."{table}"'


def _percentile_exprs(col_expr: str) -> list[str]:
    return [f"PERCENTILE_CONT({pct}) WITHIN GROUP (ORDER BY {col_expr})" for pct in PERCENTILE_GRID]


class PostgresProfiler(BaseProfiler):
    """Runs aggregate SQL against PostgreSQL tables."""

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def _get_connection(self, database: str | None = None) -> Any:
        db = database or self._config.database
        if db != self._config.database:
            cfg = PostgresConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=db,
                port=self._config.port,
                sslmode=self._config.sslmode,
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
        column_types = dict(column_types or {})
        fqn = _fqn(schema, table)
        conn = self._get_connection(database)
        try:
            exists = self._execute(
                conn,
                """
                SELECT 1 FROM information_schema.tables
                WHERE table_catalog = %s AND table_schema = %s
                  AND table_name = %s AND table_type = 'BASE TABLE'
                """,
                (database, schema, table),
            )
            if not exists:
                raise ConnectorError(
                    f"Table '{table}' was not found in {database}.{schema}. "
                    "Check that the selected data source contains the tables "
                    "you picked.",
                    f"information_schema.tables has no table named '{table}'",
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
                SELECT column_name, data_type, udt_name
                FROM information_schema.columns
                WHERE table_catalog = %s AND table_schema = %s
                  AND table_name = %s
                ORDER BY ordinal_position
                """,
                (database, schema, table),
            )
            col_info: list[tuple[str, str]] = []
            for col_name, data_type, udt_name in col_rows:
                lb_type = column_types.get(col_name) or column_types.get(
                    col_name.upper(),
                    map_postgres_type(data_type, udt_name),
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

            # Batch 1: null + distinct counts
            univ_parts: list[str] = []
            for col_name, _ in col_info:
                safe = f'"{col_name}"'
                univ_parts.append(f"COUNT(*) FILTER (WHERE {safe} IS NULL)")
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

            n_grid = len(PERCENTILE_GRID)

            # Batch 2: numeric stats + quantiles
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
                            f"STDDEV_POP({safe})",
                        ]
                    )
                    num_parts.extend(_percentile_exprs(safe))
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
                        if num_row[offset + 3] is not None:
                            p.stddev_value = float(num_row[offset + 3])
                        qvals = num_row[offset + 4 : offset + 4 + n_grid]
                        if len(qvals) == n_grid and all(q is not None for q in qvals):
                            quantiles = [float(q) for q in qvals]
                            quantiles[0] = p.min_value
                            quantiles[-1] = p.max_value
                            p.quantiles = quantiles

            # Batch 3: datetime
            datetime_cols = [name for name, lb_type in col_info if is_datetime(lb_type)]
            if datetime_cols:
                dt_parts: list[str] = []
                for col_name in datetime_cols:
                    safe = f'"{col_name}"'
                    dt_parts.extend(
                        [
                            f"MIN({safe})::text",
                            f"MAX({safe})::text",
                        ]
                    )
                    epoch = f"EXTRACT(EPOCH FROM {safe})"
                    dt_parts.extend(_percentile_exprs(epoch))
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
                            p.quantiles = [float(q) for q in qvals]

            # Batch 4: boolean true rates
            boolean_cols = [name for name, lb_type in col_info if is_boolean(lb_type)]
            if boolean_cols:
                bool_parts = [f'AVG(CASE WHEN "{c}" THEN 1.0 ELSE 0.0 END)' for c in boolean_cols]
                bool_row = self._execute(
                    conn,
                    f"SELECT {', '.join(bool_parts)} FROM {fqn}",
                )[0]
                for i, col_name in enumerate(boolean_cols):
                    if bool_row[i] is not None:
                        profiles[col_name].true_rate = float(bool_row[i])

            # Batch 5: string lengths + patterns
            string_cols = [
                name for name, lb_type in col_info if is_string_like(profiles[name].data_type)
            ]
            if string_cols:
                str_parts: list[str] = []
                pattern_slices: dict[str, int] = {}
                for col_name in string_cols:
                    safe = f'"{col_name}"'
                    str_parts.extend(
                        [
                            f"MIN(LENGTH({safe}::text))",
                            f"MAX(LENGTH({safe}::text))",
                            f"AVG(LENGTH({safe}::text))",
                        ]
                    )
                    if self._needs_pattern_classification(profiles[col_name]):
                        pattern_slices[col_name] = len(str_parts)
                        for regex in _PG_PATTERN_REGEXES.values():
                            escaped = regex.replace("'", "''")
                            str_parts.append(
                                f"COUNT(*) FILTER (WHERE {safe}::text ~ '{escaped}')",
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

            # Categorical value set (full distinct set within threshold)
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
                        f"SELECT {safe}::text, COUNT(*) AS freq "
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

            json_schemas: dict[str, JsonColumnSchema] = {}
            for col_name, lb_type in col_info:
                p = profiles[col_name]
                base = lb_type.upper().split("(")[0].strip()
                if (
                    base in _JSON_TYPES
                    and p.distinct_count > _JSON_CATEGORICAL_THRESHOLD
                    and total_rows > 0
                ):
                    total_json_rows = total_rows - p.null_count
                    if total_json_rows > 0:
                        try:
                            js = self._discover_json_schema(
                                conn,
                                fqn,
                                col_name,
                                total_json_rows,
                            )
                            if js.fields:
                                json_schemas[col_name] = js
                        except ConnectorError:
                            logger.warning(
                                "JSON schema discovery failed for %s.%s",
                                table,
                                col_name,
                            )

            columns = [profiles[name] for name, _ in col_info]
            for p in columns:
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

    @staticmethod
    def _needs_pattern_classification(p: ColumnProfile) -> bool:
        non_null = p.total_rows - p.null_count
        return p.distinct_count > _CATEGORICAL_MAX_DISTINCT or (
            non_null > 0 and p.distinct_count >= non_null
        )

    def _discover_json_schema(
        self,
        conn: Any,
        fqn: str,
        json_col: str,
        total_json_rows: int,
    ) -> JsonColumnSchema:
        """Discover top-level JSONB key paths via jsonb_each."""
        safe = f'"{json_col}"'
        rows = self._execute(
            conn,
            f"""
            SELECT j.key, jsonb_typeof(j.value) AS vtype,
                   COUNT(*) AS occ, COUNT(DISTINCT j.value) AS dist
            FROM {fqn} t,
            LATERAL jsonb_each(
                CASE WHEN jsonb_typeof(t.{safe}::jsonb) = 'object'
                     THEN t.{safe}::jsonb ELSE '{{}}'::jsonb END
            ) AS j(key, value)
            WHERE t.{safe} IS NOT NULL
            GROUP BY j.key, jsonb_typeof(j.value)
            ORDER BY occ DESC
            LIMIT 200
            """,
        )
        if not rows:
            return JsonColumnSchema(
                column_name=json_col,
                total_json_rows=total_json_rows,
                fields=[],
            )

        pg_type_map = {
            "string": "string",
            "number": "number",
            "boolean": "boolean",
            "null": "string",
        }
        path_info: dict[str, dict[str, Any]] = {}
        for key, vtype, occ, dist in rows:
            key_path = str(key)
            if not key_path or key_path.count(".") + 1 > _DEFAULT_MAX_DEPTH:
                continue
            canonical = pg_type_map.get(str(vtype), "string")
            if key_path in path_info:
                path_info[key_path]["type_counts"][canonical] = path_info[key_path][
                    "type_counts"
                ].get(canonical, 0) + int(occ)
                path_info[key_path]["occ"] += int(occ)
                path_info[key_path]["dist"] = max(path_info[key_path]["dist"], int(dist))
            else:
                path_info[key_path] = {
                    "type_counts": {canonical: int(occ)},
                    "occ": int(occ),
                    "dist": int(dist),
                }

        fields: list[JsonFieldInfo] = []
        for key_path, info in sorted(
            path_info.items(),
            key=lambda kv: kv[1]["occ"],
            reverse=True,
        )[:50]:
            presence = info["occ"] / total_json_rows
            if presence < _DEFAULT_MIN_PRESENCE_RATE:
                continue
            type_mix = {t: c / info["occ"] for t, c in info["type_counts"].items()}
            dominant = max(type_mix, key=type_mix.get)
            fields.append(
                JsonFieldInfo(
                    key_path=key_path,
                    value_type=dominant if len(type_mix) == 1 else "mixed",
                    presence_rate=presence,
                    distinct_count=info["dist"],
                    type_mix=type_mix,
                )
            )
        return JsonColumnSchema(
            column_name=json_col,
            total_json_rows=total_json_rows,
            fields=fields,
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

        safe_disc = f'"{disc_col}"::text'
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
                safe = f'"{p.column_name}"'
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
                int(row[0])
                cursor = 1
                for p, kind in layout:
                    value = int(row[cursor] or 0)
                    cursor += 1
                    if kind == "non_null" and value == 0:
                        continue
                    if p.column_name not in stats:
                        stats[p.column_name] = {}
                    gs = stats[p.column_name].setdefault(g, GroupStats())
                    if kind == "true" and value:
                        gs.true_rate = value / max(
                            int(row[cursor - 2] or 1),
                            1,
                        )

            for p in targets:
                if not p.quantiles:
                    continue
                safe = f'"{p.column_name}"'
                pct_list = ", ".join(_percentile_exprs(safe))
                for g in eligible:
                    try:
                        qrow = self._execute(
                            conn,
                            f"SELECT {pct_list} FROM {fqn} WHERE {bucket} = %s",
                            (g,),
                        )[0]
                        if qrow and all(v is not None for v in qrow):
                            stats[p.column_name].setdefault(g, GroupStats()).quantiles = [
                                float(v) for v in qrow
                            ]
                    except ConnectorError:
                        continue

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
        safe_fk = f'"{child_col}"'
        safe_pk = f'"{parent_col}"'

        totals = self._execute(
            conn,
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {safe_fk} IS NULL) FROM {child_fqn}",
        )[0]
        child_total = int(totals[0] or 0)
        null_fk = int(totals[1] or 0)

        pct_exprs = ", ".join(_percentile_exprs("c"))
        fanout_row = self._execute(
            conn,
            f"SELECT COUNT(*), MIN(c), MAX(c), AVG(c), {pct_exprs} "
            f"FROM (SELECT COUNT(*) AS c FROM {child_fqn} "
            f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk}) sub",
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
                f"WHERE {safe_fk} IS NOT NULL GROUP BY {safe_fk}) sub "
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

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, Any] | None = None,
    ) -> list[ConditionedChildProfile]:
        """Cross-table conditioning — basic Postgres implementation."""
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
            f'ON c."{child_fk}" = p."{parent_key}"'
        )
        safe_cond = f'p."{cond_col}"::text'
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
