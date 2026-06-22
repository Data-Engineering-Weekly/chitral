"""
JSON schema discovery for semi-structured (JSON/VARIANT) Snowflake columns.

discover_json_schema() runs an aggregate LATERAL FLATTEN query against the
full table to discover key paths, value types (including per-path type
polymorphism), presence rates, and per-path value distributions. The
resulting JsonColumnSchema drives the profile engine's structural and
LLM-template JSON generators (app/generation/json_generators.py).

Privacy guarantee: aggregate SQL only — GROUP BY key path with COUNT /
COUNT DISTINCT. No individual JSON values leave Snowflake during
profiling. Top-N values are aggregate frequencies.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.connectors.base import ConnectorError

logger = logging.getLogger(__name__)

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

    # Type polymorphism: occurrence share per canonical type, e.g.
    # {"string": 0.6, "number": 0.4}. Real-world JSON columns mix types for
    # the same key (see events.csv analysis); the structural generator
    # reproduces that mix instead of collapsing to one type.
    type_mix: dict[str, float] = field(default_factory=dict)

    # Per-path value distributions (when cheap to collect)
    numeric_quantiles: list[float] | None = None  # number-typed occurrences
    avg_length: float | None = None               # string-typed occurrences


@dataclass
class JsonColumnSchema:
    """Discovered schema for a single JSON column."""
    column_name: str
    total_json_rows: int
    fields: list[JsonFieldInfo]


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
            existing["type_counts"][vtype] = (
                existing["type_counts"].get(vtype, 0) + int(occ_count)
            )
            if existing["value_type"] != vtype:
                existing["value_type"] = "mixed"
        else:
            path_info[key_path] = {
                "value_type": vtype,
                "occurrence_count": int(occ_count),
                "distinct_count": int(dist_count),
                "type_counts": {vtype: int(occ_count)},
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

    # Step 4: fetch top-N values for low-cardinality TOP-LEVEL key paths.
    # Nested paths get random values at generation time, so per-path value
    # queries for them would be wasted warehouse scans.
    fields: list[JsonFieldInfo] = []
    for kp, info in qualified:
        top_values: list[str] = []
        top_freqs: list[float] = []

        if _depth(kp) == 1 and info["distinct_count"] <= _LOW_CARDINALITY_THRESHOLD:
            top_values, top_freqs = _fetch_top_values(
                conn, fqn, json_col, kp, info["occurrence_count"],
            )

        occ = info["occurrence_count"]
        type_mix = {
            t: c / occ for t, c in info["type_counts"].items()
        } if occ > 0 else {}

        fields.append(JsonFieldInfo(
            key_path=kp,
            value_type=info["value_type"],
            presence_rate=info["presence_rate"],
            distinct_count=info["distinct_count"],
            top_values=top_values,
            top_freqs=top_freqs,
            type_mix=type_mix,
        ))

    # Step 5: per-path value distributions for the structural generator
    _collect_path_value_stats(conn, fqn, json_col, fields)

    return JsonColumnSchema(
        column_name=json_col,
        total_json_rows=total_json_rows,
        fields=fields,
    )


# Per-path stat collection is capped to bound warehouse cost.
_PATH_STATS_MIN_PRESENCE = 0.05
_PATH_STATS_MAX_PATHS = 20
_PATH_STATS_GRID = tuple(round(i * 0.1, 1) for i in range(11))  # 11 points


def _collect_path_value_stats(
    conn: Any,
    fqn: str,
    json_col: str,
    fields: list[JsonFieldInfo],
) -> None:
    """One batched aggregate query: numeric quantiles for number-typed paths,
    average string length for string-typed paths. TOP-LEVEL paths only —
    nested paths are generated with random values, so profiled distributions
    would be unused. Aggregate-only; failures leave the schema usable
    without the extra stats."""
    safe_col = f'"{json_col}"'
    candidates = [
        fi for fi in fields
        if _depth(fi.key_path) == 1
        and fi.presence_rate >= _PATH_STATS_MIN_PRESENCE
        and ("number" in fi.type_mix or "string" in fi.type_mix)
    ][:_PATH_STATS_MAX_PATHS]
    if not candidates:
        return

    parts: list[str] = []
    layout: list[tuple[JsonFieldInfo, str, int]] = []  # (field, kind, offset)
    for fi in candidates:
        path_expr = f"GET_PATH({safe_col}, '{fi.key_path}')"
        if "number" in fi.type_mix and not fi.top_values:
            layout.append((fi, "number", len(parts)))
            parts.extend(
                f"APPROX_PERCENTILE(TRY_CAST({path_expr}::VARCHAR AS FLOAT), {pct})"
                for pct in _PATH_STATS_GRID
            )
        if "string" in fi.type_mix:
            layout.append((fi, "string", len(parts)))
            parts.append(f"AVG(LENGTH({path_expr}::VARCHAR))")
    if not parts:
        return

    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT {', '.join(parts)} FROM {fqn}")  # noqa: S608
        row = cursor.fetchall()[0]

        for fi, kind, offset in layout:
            if kind == "number":
                qvals = row[offset: offset + len(_PATH_STATS_GRID)]
                if all(q is not None for q in qvals):
                    fi.numeric_quantiles = [float(q) for q in qvals]
            elif row[offset] is not None:
                fi.avg_length = float(row[offset])
    except Exception:  # noqa: BLE001
        logger.warning("Per-path JSON value stats failed for %s; continuing.", json_col)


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


def _set_nested(obj: dict, dotted_path: str, value: Any) -> None:
    """Set a value in a nested dict using a dot-separated path."""
    parts = dotted_path.split(".")
    current = obj
    for part in parts[:-1]:
        if part not in current or not isinstance(current[part], dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value
