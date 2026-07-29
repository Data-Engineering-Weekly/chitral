"""
MongoDBProfiler — aggregate statistics over MongoDB collections.

Returns the same TableProfile / ColumnProfile dataclasses as SnowflakeProfiler
so the profile-driven generation engine works unchanged.

Uses aggregation pipelines instead of SQL. Relationship / conditioned-child
profiling returns empty lists (MongoDB has no foreign keys).

Quantile note (intentional v1 tradeoff): numeric/datetime quantiles are
computed from a random sample of up to _QUANTILE_SAMPLE_LIMIT (10_000)
non-null values via ``$sample`` + in-process sort — approximate for larger
collections. This differs from Postgres (PERCENTILE_CONT) and MySQL (exact
ROW_NUMBER ranks), which compute quantiles over the full table. Min/max
endpoints are still taken from full-collection ``$group`` aggregates when
available.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime
from typing import Any

from app.connectors.base import BaseProfiler, ConnectorError
from app.connectors.mongodb.client import (
    MongoDBConfig,
    MongoDBConnector,
    resolve_mongodb_schema,
)
from app.connectors.snowflake.profiler import (
    PATTERN_CLASSES,
    PERCENTILE_GRID,
    ColumnProfile,
    ConditionedChildProfile,
    RelationshipProfile,
    TableProfile,
    classify_pattern,
    derive_generation_hints,
    is_string_like,
)
from app.connectors.types import is_boolean, is_datetime, is_numerical

logger = logging.getLogger(__name__)

_CATEGORICAL_MAX_DISTINCT = 500
_TOP_VALUES_LIMIT = 20
_QUANTILE_SAMPLE_LIMIT = 10_000
_PATTERN_SAMPLE_LIMIT = 2_000

_PATTERN_REGEXES: dict[str, re.Pattern[str]] = {
    "uuid": re.compile(
        r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
        r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    ),
    "email": re.compile(r"^[^@ ]+@[^@ ]+\.[^@ ]+$"),
    "digits": re.compile(r"^[0-9]+$"),
    "hex": re.compile(r"^[0-9a-fA-F]+$"),
}


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    type_name = type(value).__name__
    if type_name == "Decimal128":
        try:
            return float(str(value))
        except (TypeError, ValueError):
            return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_datetime_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _epoch_seconds(value: Any) -> float | None:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time()).timestamp()
    return None


def _quantiles_from_sorted(values: list[float]) -> list[float] | None:
    if not values:
        return None
    n = len(values)
    return [values[max(0, min(n - 1, round(pct * (n - 1))))] for pct in PERCENTILE_GRID]


class MongoDBProfiler(BaseProfiler):
    """Runs aggregation pipelines against MongoDB collections."""

    def __init__(self, config: MongoDBConfig) -> None:
        self._config = config

    def _get_client(self) -> Any:
        return self._config.connect()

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
        schema = resolve_mongodb_schema(schema)
        column_types = dict(column_types or {})
        client = self._get_client()
        try:
            db = client[database]
            if table not in db.list_collection_names():
                raise ConnectorError(
                    f"Collection '{table}' was not found in {database}.{schema}. "
                    "Check that the selected data source contains the collections "
                    "you picked.",
                    f"list_collection_names has no collection named '{table}'",
                )

            coll = db[table]
            try:
                total_rows = int(coll.count_documents({}))
            except Exception as exc:
                raise ConnectorError(
                    f"Failed to count documents in collection '{table}'.",
                    str(exc),
                ) from exc

            col_info = self._resolve_columns(
                database,
                schema,
                table,
                column_types,
            )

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

            profiles: dict[str, ColumnProfile] = {}
            for col_name, lb_type in col_info:
                profiles[col_name] = self._profile_column(
                    coll,
                    col_name,
                    lb_type,
                    total_rows,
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
            )
            if discriminator_column:
                result.profiling_warnings.append(
                    f"{table}: discriminator profiling is not supported for "
                    f"MongoDB; ignoring '{discriminator_column}'.",
                )
            return result
        finally:
            client.close()

    def _resolve_columns(
        self,
        database: str,
        schema: str,
        table: str,
        column_types: dict[str, str],
    ) -> list[tuple[str, str]]:
        if column_types:
            return [
                (name, column_types.get(name) or column_types.get(name.upper(), "VARCHAR"))
                for name in column_types
            ]
        connector = MongoDBConnector(self._config)
        fields = connector.describe_table(database, schema, table)
        return [(f.name, f.data_type) for f in fields]

    def _profile_column(
        self,
        coll: Any,
        col_name: str,
        lb_type: str,
        total_rows: int,
    ) -> ColumnProfile:
        present = self._count_present(coll, col_name)
        null_count = max(total_rows - present, 0)
        distinct_count = self._count_distinct(coll, col_name)

        profile = ColumnProfile(
            column_name=col_name,
            data_type=lb_type,
            total_rows=total_rows,
            null_count=null_count,
            null_rate=null_count / total_rows,
            distinct_count=distinct_count,
            cardinality_ratio=distinct_count / total_rows,
        )

        if present == 0:
            return profile

        if is_numerical(lb_type):
            self._fill_numeric_stats(coll, col_name, profile)
        elif is_datetime(lb_type):
            self._fill_datetime_stats(coll, col_name, profile)
        elif is_boolean(lb_type):
            self._fill_boolean_stats(coll, col_name, profile)
        elif is_string_like(lb_type):
            self._fill_string_stats(coll, col_name, profile)

        if (
            not is_numerical(lb_type)
            and not is_datetime(lb_type)
            and 0 < distinct_count <= _CATEGORICAL_MAX_DISTINCT
        ):
            self._fill_categorical(coll, col_name, profile)

        return profile

    def _count_present(self, coll: Any, col_name: str) -> int:
        try:
            return int(
                coll.count_documents(
                    {
                        col_name: {"$exists": True, "$ne": None},
                    }
                )
            )
        except Exception as exc:
            raise ConnectorError(
                f"Failed to count non-null values for field '{col_name}'.",
                str(exc),
            ) from exc

    def _count_distinct(self, coll: Any, col_name: str) -> int:
        try:
            values = coll.distinct(col_name)
        except Exception as exc:
            raise ConnectorError(
                f"Failed to count distinct values for field '{col_name}'.",
                str(exc),
            ) from exc
        return sum(1 for v in values if v is not None)

    def _fill_numeric_stats(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> None:
        pipeline = [
            {"$match": {col_name: {"$exists": True, "$ne": None, "$type": "number"}}},
            {
                "$group": {
                    "_id": None,
                    "min": {"$min": f"${col_name}"},
                    "max": {"$max": f"${col_name}"},
                    "avg": {"$avg": f"${col_name}"},
                    "std": {"$stdDevPop": f"${col_name}"},
                }
            },
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("Numeric aggregation failed for %s: %s", col_name, exc)
            return
        if not rows:
            return
        row = rows[0]
        mn, mx, avg, std = (
            _to_float(row.get("min")),
            _to_float(row.get("max")),
            _to_float(row.get("avg")),
            _to_float(row.get("std")),
        )
        if mn is None or mx is None:
            return
        profile.min_value = mn
        profile.max_value = mx
        profile.mean_value = avg
        profile.stddev_value = std
        qvals = self._sample_quantiles(coll, col_name, numeric=True)
        if qvals:
            qvals[0] = mn
            qvals[-1] = mx
            profile.quantiles = qvals

    def _fill_datetime_stats(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> None:
        pipeline = [
            {"$match": {col_name: {"$exists": True, "$ne": None}}},
            {
                "$group": {
                    "_id": None,
                    "min": {"$min": f"${col_name}"},
                    "max": {"$max": f"${col_name}"},
                }
            },
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("Datetime aggregation failed for %s: %s", col_name, exc)
            return
        if not rows:
            return
        row = rows[0]
        mn = _to_datetime_str(row.get("min"))
        mx = _to_datetime_str(row.get("max"))
        if mn is None or mx is None:
            return
        profile.min_datetime = mn
        profile.max_datetime = mx
        profile.quantiles = self._sample_quantiles(coll, col_name, numeric=False)

    def _fill_boolean_stats(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> None:
        non_null = profile.total_rows - profile.null_count
        if non_null <= 0:
            return
        try:
            true_count = int(coll.count_documents({col_name: True}))
        except Exception as exc:
            logger.warning("Boolean count failed for %s: %s", col_name, exc)
            return
        profile.true_rate = true_count / non_null

    def _fill_string_stats(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> None:
        pipeline = [
            {"$match": {col_name: {"$exists": True, "$ne": None}}},
            {
                "$project": {
                    "s": {"$toString": f"${col_name}"},
                }
            },
            {
                "$project": {
                    "len": {"$strLenCP": "$s"},
                    "s": 1,
                }
            },
            {
                "$group": {
                    "_id": None,
                    "min_len": {"$min": "$len"},
                    "max_len": {"$max": "$len"},
                    "avg_len": {"$avg": "$len"},
                }
            },
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("String length aggregation failed for %s: %s", col_name, exc)
            rows = []
        if rows:
            row = rows[0]
            if row.get("min_len") is not None:
                profile.min_length = int(row["min_len"])
                profile.max_length = int(row["max_len"])
                profile.avg_length = float(row["avg_len"])

        if self._needs_pattern_classification(profile):
            profile.pattern_class = self._classify_string_pattern(coll, col_name, profile)

    def _fill_categorical(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> None:
        pipeline = [
            {"$match": {col_name: {"$exists": True, "$ne": None}}},
            {"$group": {"_id": f"${col_name}", "freq": {"$sum": 1}}},
            {"$sort": {"freq": -1}},
            {"$limit": _CATEGORICAL_MAX_DISTINCT},
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("Categorical aggregation failed for %s: %s", col_name, exc)
            return
        if not rows:
            return
        total_non_null = profile.total_rows - profile.null_count
        profile.top_categories = [str(r["_id"]) for r in rows]
        profile.top_category_freqs = [
            int(r["freq"]) / total_non_null if total_non_null > 0 else 0.0 for r in rows
        ]

    def _sample_quantiles(
        self,
        coll: Any,
        col_name: str,
        *,
        numeric: bool,
    ) -> list[float] | None:
        # Random sample of non-null values (not first-N / insertion order).
        pipeline: list[dict[str, Any]] = [
            {"$match": {col_name: {"$exists": True, "$ne": None}}},
            {"$sample": {"size": _QUANTILE_SAMPLE_LIMIT}},
            {"$project": {"v": f"${col_name}"}},
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("Quantile sample failed for %s: %s", col_name, exc)
            return None

        values: list[float] = []
        for row in rows:
            raw = row.get("v")
            if numeric:
                parsed = _to_float(raw)
            else:
                parsed = _epoch_seconds(raw)
            if parsed is not None:
                values.append(parsed)
        values.sort()
        return _quantiles_from_sorted(values)

    def _classify_string_pattern(
        self,
        coll: Any,
        col_name: str,
        profile: ColumnProfile,
    ) -> str | None:
        pipeline = [
            {"$match": {col_name: {"$exists": True, "$ne": None}}},
            {"$limit": _PATTERN_SAMPLE_LIMIT},
            {"$project": {"s": {"$toString": f"${col_name}"}}},
        ]
        try:
            rows = list(coll.aggregate(pipeline))
        except Exception as exc:
            logger.warning("Pattern sample failed for %s: %s", col_name, exc)
            return None
        if not rows:
            return None
        match_counts = {cls: 0 for cls in PATTERN_CLASSES}
        for row in rows:
            s = row.get("s")
            if not isinstance(s, str):
                continue
            for cls, regex in _PATTERN_REGEXES.items():
                if regex.match(s):
                    match_counts[cls] += 1
        return classify_pattern(match_counts, len(rows))

    @staticmethod
    def _needs_pattern_classification(p: ColumnProfile) -> bool:
        non_null = p.total_rows - p.null_count
        return p.distinct_count > _CATEGORICAL_MAX_DISTINCT or (
            non_null > 0 and p.distinct_count >= non_null
        )

    def profile_relationships(
        self,
        database: str,
        schema: str,
        rel_specs: list[tuple[str, str, str, str]],
    ) -> list[RelationshipProfile]:
        """MongoDB has no foreign keys — always empty."""
        return []

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[Any],
        table_profiles: dict[str, TableProfile] | None = None,
    ) -> list[ConditionedChildProfile]:
        """MongoDB has no foreign keys — always empty."""
        return []
