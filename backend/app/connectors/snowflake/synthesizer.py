"""
SnowflakeSynthesizer — wraps SDV HMASynthesizer for multi-table synthesis.

Pipeline:
    1. _build_metadata():  translate SynthLayer Dataset/Field/Relationship ORM objects
                           + ColumnProfile statistics into SDV MultiTableMetadata
                           and a list of sdv.constraints.
    2. train(samples):     fit HMASynthesizer on real-row pandas DataFrames,
                           then immediately del the samples from memory.
    3. generate(scale):    produce synthetic DataFrames + SDV quality score.

Privacy guarantee: real sample DataFrames are del'd after fit() completes.
They are never serialized, logged, or returned to the API layer.
"""
from __future__ import annotations

import gc
import logging
import re
import warnings
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
    from app.connectors.snowflake.profiler import ColumnProfile, TableProfile
    from app.connectors.snowflake.sampler import TableSample
    from app.models import Dataset, Relationship

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SDV sdtype constants
# ---------------------------------------------------------------------------
_SDTYPE_NUMERICAL = "numerical"
_SDTYPE_CATEGORICAL = "categorical"
_SDTYPE_TEXT = "text"
_SDTYPE_BOOLEAN = "boolean"
_SDTYPE_DATETIME = "datetime"
_SDTYPE_ID = "id"

# SynthLayer type families
_NUMERICAL_LB_TYPES = {"INTEGER", "BIGINT", "INT", "FLOAT", "DOUBLE", "REAL", "DECIMAL", "NUMBER"}
_DATETIME_LB_TYPES = {"DATE", "TIMESTAMP", "DATETIME", "TIMESTAMP_NTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ"}
_BOOLEAN_LB_TYPES = {"BOOLEAN", "BOOL"}

# Cardinality threshold: ratio <= this → categorical; otherwise → text
_CATEGORICAL_RATIO_THRESHOLD = 0.05
_CATEGORICAL_SAMPLE_FALLBACK = 50   # used when no profile is available

_JSON_LB_TYPES = {"JSON", "VARIANT", "OBJECT", "ARRAY"}


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

@dataclass
class SynthesisResult:
    tables: dict[str, pd.DataFrame]        # table_name → generated synthetic DataFrame
    quality_score: float                    # 0–100, from SDV QualityReport
    diagnostic_warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Synthesizer
# ---------------------------------------------------------------------------

class SnowflakeSynthesizer:
    """
    Multi-table synthetic data generator backed by SDV HMASynthesizer.
    Thread-safe for use inside a ThreadPoolExecutor.
    """

    def __init__(
        self,
        datasets: list["Dataset"],
        relationships: list["Relationship"],
        profiles: list["TableProfile"] | None = None,
    ) -> None:
        self._datasets = datasets
        self._relationships = relationships
        self._profiles: dict[str, "TableProfile"] = {
            p.table_name.upper(): p for p in (profiles or [])
        }
        self._synthesizer: Any = None   # populated by train()
        self._metadata: Any = None      # SDV MultiTableMetadata
        self._constraints: list[Any] = []
        # table_name -> {col_name -> JsonColumnSchema} for post-synthesis reconstruction
        self._json_schemas: dict[str, dict[str, "JsonColumnSchema"]] = {}
        self._collect_json_schemas()

        self._metadata, self._constraints = self._build_metadata()

    def _collect_json_schemas(self) -> None:
        """Extract JSON schemas from profiles for use during metadata building and reconstruction."""
        for profile in self._profiles.values():
            if profile.json_schemas:
                self._json_schemas[profile.table_name] = dict(profile.json_schemas)

    # ------------------------------------------------------------------
    # Metadata + constraints
    # ------------------------------------------------------------------

    def _build_metadata(self) -> tuple[Any, list[Any]]:
        """Build SDV MultiTableMetadata and constraints from SynthLayer ORM objects."""
        try:
            from sdv.metadata import MultiTableMetadata
        except ImportError as e:
            raise RuntimeError(
                "SDV is not installed. Run: uv sync --extra connectors"
            ) from e

        metadata = MultiTableMetadata()
        constraints: list[Any] = []

        # Map dataset_id -> dataset.name for relationship resolution
        id_to_name = {ds.id: ds.name for ds in self._datasets}

        # Topological order: parents before children
        ordered_datasets = self._topological_sort()

        for ds in ordered_datasets:
            table_name = ds.name
            profile = self._profiles.get(table_name.upper())
            table_json_schemas = self._json_schemas.get(table_name, {})

            metadata.add_table(table_name)

            for f in ds.fields:
                base_type = f.data_type.upper().split("(")[0].strip()

                # JSON column with discovered schema → register virtual columns
                if base_type in _JSON_LB_TYPES and f.name in table_json_schemas:
                    js = table_json_schemas[f.name]
                    for fi in js.fields:
                        vcol_name = js.virtual_col_name(fi.key_path)
                        vcol_sdtype = _resolve_json_field_sdtype(fi, js.total_json_rows)
                        metadata.add_column(table_name, vcol_name, sdtype=vcol_sdtype)
                    continue

                sdtype, col_constraints = self._resolve_sdtype_and_constraints(
                    field_name=f.name,
                    lb_type=f.data_type,
                    is_pk=f.is_primary_key,
                    col_profile=profile.get_column(f.name) if profile else None,
                )
                col_kwargs: dict[str, Any] = {"sdtype": sdtype}
                if sdtype == _SDTYPE_DATETIME:
                    col_kwargs["datetime_format"] = _datetime_format(f.data_type)

                metadata.add_column(table_name, f.name, **col_kwargs)
                constraints.extend(col_constraints)

            # Set primary key
            pk_field = next((f for f in ds.fields if f.is_primary_key), None)
            if pk_field:
                metadata.set_primary_key(table_name, pk_field.name)

        # Add relationships
        for rel in self._relationships:
            parent_name = id_to_name.get(rel.source_id)
            child_name = id_to_name.get(rel.target_id)
            if not parent_name or not child_name:
                continue
            parent_col = _parse_handle_column(rel.source_handle or "")
            child_col = _parse_handle_column(rel.target_handle or "")
            if not parent_col or not child_col:
                continue
            try:
                metadata.add_relationship(
                    parent_table_name=parent_name,
                    parent_primary_key=parent_col,
                    child_table_name=child_name,
                    child_foreign_key=child_col,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not add SDV relationship %s→%s: %s", parent_name, child_name, exc)

        return metadata, constraints

    def _resolve_sdtype_and_constraints(
        self,
        field_name: str,
        lb_type: str,
        is_pk: bool,
        col_profile: "ColumnProfile | None",
    ) -> tuple[str, list[Any]]:
        """Return (sdtype, constraints_list) for a single column."""
        base_type = lb_type.upper().split("(")[0].strip()
        constraints: list[Any] = []

        # Primary key → id sdtype (SDV treats these as opaque identifiers)
        if is_pk:
            return _SDTYPE_ID, []

        # Numerical
        if base_type in _NUMERICAL_LB_TYPES:
            if col_profile and col_profile.min_value is not None and col_profile.max_value is not None:
                try:
                    from sdv.constraints import ScalarRange
                    constraints.append(
                        ScalarRange(
                            low_value=col_profile.min_value,
                            high_value=col_profile.max_value,
                            column_name=field_name,
                        )
                    )
                except Exception:  # noqa: BLE001
                    pass  # sdv.constraints API varies; skip gracefully
            return _SDTYPE_NUMERICAL, constraints

        # Boolean
        if base_type in _BOOLEAN_LB_TYPES:
            return _SDTYPE_BOOLEAN, []

        # Datetime
        if base_type in _DATETIME_LB_TYPES:
            return _SDTYPE_DATETIME, []

        # JSON / Binary → treat as categorical
        if base_type in {"JSON", "VARIANT", "OBJECT", "ARRAY", "BINARY", "VARBINARY"}:
            return _SDTYPE_CATEGORICAL, []

        # VARCHAR / TEXT — use profile cardinality ratio when available
        if col_profile is not None:
            if col_profile.cardinality_ratio <= _CATEGORICAL_RATIO_THRESHOLD:
                return _SDTYPE_CATEGORICAL, []
            return _SDTYPE_TEXT, []

        # Fallback: no profile — use sample-based heuristic (≤50 distinct is categorical)
        # The sample has already been passed to SDV; it will auto-detect via metadata.detect_from_dataframes()
        # We default to text for safety (avoids exposing real high-cardinality values)
        return _SDTYPE_TEXT, []

    # ------------------------------------------------------------------
    # Topological sort
    # ------------------------------------------------------------------

    def _topological_sort(self) -> list["Dataset"]:
        """
        Return datasets in topological order (parents before children).
        Falls back to original order if a cycle is detected.
        """
        id_to_ds = {ds.id: ds for ds in self._datasets}
        # Build adjacency: source_id (parent) -> [target_id, ...] (children)
        children: dict[str, list[str]] = {ds.id: [] for ds in self._datasets}
        in_degree: dict[str, int] = {ds.id: 0 for ds in self._datasets}

        for rel in self._relationships:
            if rel.source_id in children and rel.target_id in in_degree:
                children[rel.source_id].append(rel.target_id)
                in_degree[rel.target_id] += 1

        # Kahn's algorithm
        queue: deque[str] = deque(ds_id for ds_id, deg in in_degree.items() if deg == 0)
        sorted_ids: list[str] = []
        while queue:
            node = queue.popleft()
            sorted_ids.append(node)
            for child in children.get(node, []):
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    queue.append(child)

        if len(sorted_ids) != len(self._datasets):
            logger.warning(
                "Cycle detected in relationship graph; falling back to original dataset order."
            )
            return list(self._datasets)

        return [id_to_ds[ds_id] for ds_id in sorted_ids if ds_id in id_to_ds]

    # ------------------------------------------------------------------
    # Train
    # ------------------------------------------------------------------

    def train(self, samples: list["TableSample"]) -> None:
        """
        Fit HMASynthesizer on the provided real-data samples.
        Immediately del's the sample DataFrames after fitting to free memory.
        """
        try:
            from sdv.multi_table import HMASynthesizer
        except ImportError as e:
            raise RuntimeError("SDV not installed: uv sync --extra connectors") from e

        data = {s.table_name: s.data.copy() for s in samples}

        # Immediately discard the originals
        for s in samples:
            del s.data
        del samples
        gc.collect()

        synthesizer = HMASynthesizer(self._metadata)
        if self._constraints:
            try:
                synthesizer.add_constraints(self._constraints)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not add all SDV constraints: %s", exc)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            synthesizer.fit(data)

        # Clean up training data
        del data
        gc.collect()

        self._synthesizer = synthesizer

    # ------------------------------------------------------------------
    # Generate
    # ------------------------------------------------------------------

    def generate(self, scale: float = 1.0) -> SynthesisResult:
        """
        Generate synthetic data at the requested scale relative to training set size.

        Args:
            scale: Multiplier (1.0 = same row count as training sample).

        Returns:
            SynthesisResult with DataFrames, quality score, and warnings.
        """
        if self._synthesizer is None:
            raise RuntimeError("Call train() before generate().")

        warnings_list: list[str] = []

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            synthetic_data: dict[str, pd.DataFrame] = self._synthesizer.sample(scale=scale)

        # Reconstruct JSON columns from virtual columns
        synthetic_data = self._reconstruct_json_columns(synthetic_data)

        quality_score = 0.0
        try:
            from sdv.evaluation.multi_table import evaluate_quality
            report = evaluate_quality(
                real_data={},   # we don't retain real data after training
                synthetic_data=synthetic_data,
                metadata=self._metadata,
                verbose=False,
            )
            quality_score = float(report.get_score() * 100)
        except Exception as exc:  # noqa: BLE001
            warnings_list.append(f"Quality evaluation skipped: {exc}")
            quality_score = -1.0  # sentinel: evaluation unavailable

        return SynthesisResult(
            tables=synthetic_data,
            quality_score=quality_score,
            diagnostic_warnings=warnings_list,
        )

    def _reconstruct_json_columns(
        self, synthetic_data: dict[str, pd.DataFrame],
    ) -> dict[str, pd.DataFrame]:
        """Reassemble virtual columns back into JSON columns for each table."""
        from app.connectors.snowflake.json_flattener import reconstruct_json_column

        for table_name, schemas in self._json_schemas.items():
            if table_name not in synthetic_data:
                continue
            df = synthetic_data[table_name]
            for _col_name, js in schemas.items():
                df = reconstruct_json_column(df, js)
            synthetic_data[table_name] = df
        return synthetic_data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_json_field_sdtype(fi: "JsonFieldInfo", total_json_rows: int) -> str:
    """Determine SDV sdtype for a virtual column derived from a JSON key path."""
    if fi.value_type == "boolean":
        return _SDTYPE_BOOLEAN
    if fi.value_type == "number":
        return _SDTYPE_NUMERICAL
    if fi.value_type == "mixed":
        return _SDTYPE_TEXT
    # "string" — use cardinality ratio
    if total_json_rows > 0:
        ratio = fi.distinct_count / total_json_rows
        if ratio <= _CATEGORICAL_RATIO_THRESHOLD:
            return _SDTYPE_CATEGORICAL
    return _SDTYPE_TEXT

def _parse_handle_column(handle: str) -> str:
    """
    Extract column name from a SynthLayer handle string.
    e.g. "col-user_id-source" -> "user_id"
         "col-order_id-target" -> "order_id"
    """
    match = re.match(r"^col-(.+)-(source|target)$", handle)
    if match:
        return match.group(1)
    return handle  # fallback: return as-is


def _datetime_format(lb_type: str) -> str:
    """Return SDV datetime_format string for a SynthLayer datetime type."""
    base = lb_type.upper().split("(")[0].strip()
    if base == "DATE":
        return "%Y-%m-%d"
    return "%Y-%m-%d %H:%M:%S"
