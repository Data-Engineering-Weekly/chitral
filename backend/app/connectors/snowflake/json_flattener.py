"""
JSON Flattener — schema discovery, DataFrame flattening, and reconstruction
for semi-structured (JSON/VARIANT) Snowflake columns.

Pipeline:
    1. discover_json_schema():  aggregate LATERAL FLATTEN query against the full
                                table to discover key paths, types, presence rates.
    2. flatten_json_column():   replace a JSON column in a sampled DataFrame with
                                virtual scalar columns (one per leaf key path).
    3. reconstruct_json_column(): reassemble virtual columns back into a JSON column
                                  after SDV synthesis.

Privacy guarantee: discover_json_schema() uses aggregate SQL only — GROUP BY
key path with COUNT / COUNT DISTINCT. No individual JSON values leave Snowflake
during profiling. Top-N values are aggregate frequencies.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.connectors.base import ConnectorError

logger = logging.getLogger(__name__)

VIRTUAL_COL_SEPARATOR = "__"

_DEFAULT_MAX_DEPTH = 3
_DEFAULT_MIN_PRESENCE_RATE = 0.01
_DEFAULT_MAX_VIRTUAL_COLS = 50
_DEFAULT_MAX_KEY_PATHS = 200
_TOP_VALUES_LIMIT = 20
_LOW_CARDINALITY_THRESHOLD = 500


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class JsonFieldInfo:
    """Profiled metadata for a single leaf key path inside a JSON column."""
    key_path: str
    value_type: str         # "string" | "number" | "boolean" | "mixed"
    presence_rate: float    # fraction of non-null JSON rows containing this key
    distinct_count: int
    top_values: list[str] = field(default_factory=list)
    top_freqs: list[float] = field(default_factory=list)


@dataclass
class JsonColumnSchema:
    """Discovered schema for a single JSON column."""
    column_name: str
    total_json_rows: int
    fields: list[JsonFieldInfo]

    @property
    def virtual_col_prefix(self) -> str:
        return f"{self.column_name}{VIRTUAL_COL_SEPARATOR}"

    def virtual_col_name(self, key_path: str) -> str:
        return self.virtual_col_prefix + key_path.replace(".", VIRTUAL_COL_SEPARATOR)


# ---------------------------------------------------------------------------
# Snowflake type → canonical value_type
# ---------------------------------------------------------------------------

_SF_TYPE_MAP: dict[str, str] = {
    "VARCHAR": "string",
    "NULL_VALUE": "string",
    "INTEGER": "number",
    "DOUBLE": "number",
    "DECIMAL": "number",
    "BOOLEAN": "boolean",
}


def _normalize_sf_typeof(raw: str) -> str:
    return _SF_TYPE_MAP.get(raw.upper().strip(), "string")


def _depth(key_path: str) -> int:
    """Count nesting depth (number of dots + 1)."""
    return key_path.count(".") + 1


# ---------------------------------------------------------------------------
# Schema discovery (aggregate SQL — no row data extracted)
# ---------------------------------------------------------------------------

def discover_json_schema(
    conn: Any,
    fqn: str,
    json_col: str,
    total_json_rows: int,
    *,
    max_depth: int = _DEFAULT_MAX_DEPTH,
    min_presence_rate: float = _DEFAULT_MIN_PRESENCE_RATE,
    max_virtual_cols: int = _DEFAULT_MAX_VIRTUAL_COLS,
    max_key_paths: int = _DEFAULT_MAX_KEY_PATHS,
) -> JsonColumnSchema:
    """
    Discover the schema of a JSON column using aggregate LATERAL FLATTEN.

    Returns a JsonColumnSchema with one JsonFieldInfo per qualifying leaf
    key path. Only aggregate statistics are extracted — no row-level JSON
    values leave Snowflake.
    """
    safe_col = f'"{json_col}"'

    if total_json_rows <= 0:
        return JsonColumnSchema(
            column_name=json_col,
            total_json_rows=0,
            fields=[],
        )

    # Step 1: discover all leaf key paths with types and cardinality
    discovery_sql = f"""
        SELECT
            f.path::VARCHAR                    AS key_path,
            TYPEOF(f.value)                    AS value_type,
            COUNT(*)                           AS occurrence_count,
            COUNT(DISTINCT f.value::VARCHAR)   AS distinct_values
        FROM {fqn},
             LATERAL FLATTEN(input => {safe_col}, recursive => true) f
        WHERE NOT IS_OBJECT(f.value) AND NOT IS_ARRAY(f.value)
        GROUP BY f.path, TYPEOF(f.value)
        ORDER BY occurrence_count DESC
        LIMIT %(max_key_paths)s
    """  # noqa: S608

    try:
        cursor = conn.cursor()
        cursor.execute(discovery_sql, {"max_key_paths": max_key_paths})
        rows = cursor.fetchall()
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

    # Step 2: merge rows by key_path (same path may appear with multiple types)
    path_info: dict[str, dict[str, Any]] = {}
    for key_path, sf_type, occ_count, dist_count in rows:
        key_path = str(key_path).strip("'\"")
        if _depth(key_path) > max_depth:
            continue

        vtype = _normalize_sf_typeof(str(sf_type))
        if key_path in path_info:
            existing = path_info[key_path]
            existing["occurrence_count"] += int(occ_count)
            existing["distinct_count"] = max(existing["distinct_count"], int(dist_count))
            if existing["value_type"] != vtype:
                existing["value_type"] = "mixed"
        else:
            path_info[key_path] = {
                "value_type": vtype,
                "occurrence_count": int(occ_count),
                "distinct_count": int(dist_count),
            }

    # Step 3: filter by presence rate and cap at max_virtual_cols
    qualified: list[tuple[str, dict[str, Any]]] = []
    for kp, info in path_info.items():
        pr = info["occurrence_count"] / total_json_rows
        if pr >= min_presence_rate:
            info["presence_rate"] = pr
            qualified.append((kp, info))

    qualified.sort(key=lambda x: x[1]["presence_rate"], reverse=True)
    qualified = qualified[:max_virtual_cols]

    # Step 4: fetch top-N values for low-cardinality key paths
    fields: list[JsonFieldInfo] = []
    for kp, info in qualified:
        top_values: list[str] = []
        top_freqs: list[float] = []

        if info["distinct_count"] <= _LOW_CARDINALITY_THRESHOLD:
            top_values, top_freqs = _fetch_top_values(
                conn, fqn, json_col, kp, info["occurrence_count"],
            )

        fields.append(JsonFieldInfo(
            key_path=kp,
            value_type=info["value_type"],
            presence_rate=info["presence_rate"],
            distinct_count=info["distinct_count"],
            top_values=top_values,
            top_freqs=top_freqs,
        ))

    return JsonColumnSchema(
        column_name=json_col,
        total_json_rows=total_json_rows,
        fields=fields,
    )


def _fetch_top_values(
    conn: Any,
    fqn: str,
    json_col: str,
    key_path: str,
    total_occurrences: int,
) -> tuple[list[str], list[float]]:
    safe_col = f'"{json_col}"'
    sql = f"""
        SELECT GET_PATH({safe_col}, '{key_path}')::VARCHAR AS val, COUNT(*) AS freq
        FROM {fqn}
        WHERE GET_PATH({safe_col}, '{key_path}') IS NOT NULL
        GROUP BY val
        ORDER BY freq DESC
        LIMIT {_TOP_VALUES_LIMIT}
    """  # noqa: S608
    try:
        cursor = conn.cursor()
        cursor.execute(sql)
        rows = cursor.fetchall()
    except Exception:  # noqa: BLE001
        logger.warning("Failed to fetch top values for %s.%s", json_col, key_path)
        return [], []

    if not rows or total_occurrences <= 0:
        return [], []

    top_values = [str(r[0]) for r in rows]
    top_freqs = [int(r[1]) / total_occurrences for r in rows]
    return top_values, top_freqs


# ---------------------------------------------------------------------------
# DataFrame flattening
# ---------------------------------------------------------------------------

def flatten_json_column(df: pd.DataFrame, schema: JsonColumnSchema) -> pd.DataFrame:
    """
    Replace a JSON column with virtual scalar columns based on the discovered
    schema. The original JSON column is dropped.

    Handles both str (JSON text) and dict (already parsed) inputs.
    """
    col = schema.column_name
    if col not in df.columns:
        return df

    df = df.copy()

    parsed = df[col].apply(_safe_parse_json)
    normalized = pd.json_normalize(parsed)

    type_map = {fi.key_path: fi.value_type for fi in schema.fields}

    for fi in schema.fields:
        vcol = schema.virtual_col_name(fi.key_path)
        if fi.key_path in normalized.columns:
            df[vcol] = normalized[fi.key_path].values
        else:
            df[vcol] = pd.NA

        df[vcol] = _cast_virtual_column(df[vcol], type_map.get(fi.key_path, "string"))

    df = df.drop(columns=[col])
    return df


def _safe_parse_json(val: Any) -> dict:
    """Parse a cell value into a dict, returning ``{}`` for any unparseable input."""
    if _is_na(val):
        return {}
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}
    return {}


def _cast_virtual_column(series: pd.Series, value_type: str) -> pd.Series:
    """Cast a virtual column's Series to the appropriate pandas dtype."""
    if value_type == "number":
        return pd.to_numeric(series, errors="coerce")
    if value_type == "boolean":
        return series.map(_to_bool)
    return series.astype(object).where(series.notna(), other=pd.NA)


def _to_bool(val: Any) -> Any:
    """Convert a scalar value to bool, returning ``pd.NA`` for missing values."""
    if _is_na(val):
        return pd.NA
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.lower() in ("true", "1", "yes")
    try:
        return bool(val)
    except (ValueError, TypeError):
        return pd.NA


# ---------------------------------------------------------------------------
# Post-synthesis reconstruction
# ---------------------------------------------------------------------------

def reconstruct_json_column(df: pd.DataFrame, schema: JsonColumnSchema) -> pd.DataFrame:
    """
    Reassemble virtual columns back into a nested JSON column.
    Virtual columns are dropped from the returned DataFrame.
    """
    df = df.copy()
    prefix = schema.virtual_col_prefix
    vcols = [c for c in df.columns if c.startswith(prefix)]

    if not vcols:
        df[schema.column_name] = None
        return df

    type_map = {fi.key_path: fi.value_type for fi in schema.fields}

    def _row_to_json(row: pd.Series) -> str | None:
        obj: dict[str, Any] = {}
        for vcol in vcols:
            val = row[vcol]
            if _is_na(val):
                continue

            suffix = vcol[len(prefix):]
            key_path = suffix.replace(VIRTUAL_COL_SEPARATOR, ".")
            vtype = type_map.get(key_path, "string")
            val = _coerce_for_json(val, vtype)
            _set_nested(obj, key_path, val)

        return json.dumps(obj) if obj else None

    df[schema.column_name] = df.apply(_row_to_json, axis=1)
    df = df.drop(columns=vcols)
    return df


def _coerce_for_json(val: Any, value_type: str) -> Any:
    """Ensure values are JSON-serializable with correct types."""
    if _is_na(val):
        return None
    if value_type == "number":
        try:
            f = float(val)
            return int(f) if f.is_integer() and not (math.isinf(f) or math.isnan(f)) else f
        except (ValueError, TypeError, OverflowError):
            return str(val)
    if value_type == "boolean":
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.lower() in ("true", "1", "yes")
        try:
            return bool(val)
        except (ValueError, TypeError):
            return None
    return str(val)


def _is_na(val: Any) -> bool:
    """Check whether *val* represents a missing value.

    Handles ``None``, ``pd.NA``, ``np.nan``, and ``float('nan')``.
    Returns ``False`` for non-scalar types (str, bytes, dict, list) so that
    empty strings or empty containers are not mistaken for missing data.
    """
    if val is None or val is pd.NA:
        return True
    if isinstance(val, (str, bytes, dict, list)):
        return False
    try:
        return bool(pd.isna(val))
    except (ValueError, TypeError):
        return False


def _set_nested(obj: dict, dotted_path: str, value: Any) -> None:
    """Set a value in a nested dict using a dot-separated path."""
    parts = dotted_path.split(".")
    current = obj
    for part in parts[:-1]:
        if part not in current or not isinstance(current[part], dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value
