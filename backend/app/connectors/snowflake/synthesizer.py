"""
SDVSynthesizer — wraps SDV HMASynthesizer for multi-table synthesis.

Implements :class:`BaseSynthesizer` using the SDV (Synthetic Data Vault)
library.  Can be swapped for alternative engines (e.g. REaLTabFormer) by
implementing the same three-method contract: ``__init__``, ``train``,
``generate``.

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

from app.connectors.base import BaseSynthesizer, SynthesisResult

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo
    from app.connectors.snowflake.llm_json import LLMJsonGenerator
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

# Cardinality thresholds for categorical vs text classification.
# A column is categorical only when BOTH conditions are met:
#   1. cardinality_ratio <= _CATEGORICAL_RATIO_THRESHOLD  (low relative cardinality)
#   2. distinct_count   <= _CATEGORICAL_MAX_DISTINCT      (manageable absolute count)
# Exceeding either limit triggers text sdtype, avoiding SDV/RDT overflow on
# large interval maps.
_CATEGORICAL_RATIO_THRESHOLD = 0.05
_CATEGORICAL_MAX_DISTINCT = 500

_JSON_LB_TYPES = {"JSON", "VARIANT", "OBJECT", "ARRAY"}


# ---------------------------------------------------------------------------
# Synthesizer
# ---------------------------------------------------------------------------

class SDVSynthesizer(BaseSynthesizer):
    """Multi-table synthetic data generator backed by SDV HMASynthesizer.

    Implements :class:`BaseSynthesizer` so the synthesis engine can be
    swapped without changing the profiling, sampling, or API layers.
    Thread-safe for use inside a ThreadPoolExecutor.
    """

    def __init__(
        self,
        datasets: list["Dataset"],
        relationships: list["Relationship"],
        profiles: list["TableProfile"] | None = None,
        llm_generator: "LLMJsonGenerator | None" = None,
    ) -> None:
        self._datasets = datasets
        self._relationships = relationships
        self._profiles: dict[str, "TableProfile"] = {
            p.table_name.upper(): p for p in (profiles or [])
        }
        self._llm_generator = llm_generator
        self._synthesizer: Any = None   # populated by train()
        self._metadata: Any = None      # SDV MultiTableMetadata
        self._constraints: list[Any] = []
        self._constraint_pairs: list[dict] = []
        self._categorical_columns: set[tuple[str, str]] = set()
        self._json_schemas: dict[str, dict[str, "JsonColumnSchema"]] = {}
        self._collect_json_schemas()
        self._json_few_shot: dict[str, dict[str, list[dict]]] = {}

        # Per-table training state (used when no relationships exist).
        self._per_table_synths: dict[str, Any] = {}
        # Column definitions and PKs recorded during metadata building,
        # used to construct per-table Metadata for parallel training.
        self._table_column_defs: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self._pk_map: dict[str, str] = {}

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
        """Build SDV Metadata and constraints from SynthLayer ORM objects."""
        try:
            from sdv.metadata import Metadata
        except ImportError as e:
            raise RuntimeError(
                "SDV is not installed. Run: uv sync --extra connectors"
            ) from e

        metadata = Metadata()
        constraints: list[Any] = []

        # Map dataset_id -> dataset.name for relationship resolution
        id_to_name = {ds.id: ds.name for ds in self._datasets}

        # Pre-collect FK columns so we can skip incompatible constraints
        # (FK columns are later updated to sdtype 'id', which is incompatible
        # with ScalarRange, FixedCombinations, etc.)
        fk_set = set(self._collect_fk_columns(id_to_name))

        # Topological order: parents before children
        ordered_datasets = self._topological_sort()

        for ds in ordered_datasets:
            table_name = ds.name
            profile = self._profiles.get(table_name.upper())
            table_json_schemas = self._json_schemas.get(table_name, {})

            metadata.add_table(table_name=table_name)

            for f in ds.fields:
                col_profile = profile.get_column(f.name) if profile else None
                effective_type = col_profile.data_type if col_profile else f.data_type
                base_type = effective_type.upper().split("(")[0].strip()

                # JSON column with discovered schema
                if base_type in _JSON_LB_TYPES and f.name in table_json_schemas:
                    if self._llm_generator is not None:
                        # LLM handles this column — skip it in SDV metadata
                        continue
                    # No LLM: register virtual columns for SDV flatten/reconstruct
                    js = table_json_schemas[f.name]
                    for fi in js.fields:
                        vcol_name = js.virtual_col_name(fi.key_path)
                        vcol_sdtype = _resolve_json_field_sdtype(fi, js.total_json_rows)
                        metadata.add_column(table_name=table_name, column_name=vcol_name, sdtype=vcol_sdtype)
                        self._table_column_defs.setdefault(table_name, []).append(
                            (vcol_name, {"sdtype": vcol_sdtype}),
                        )
                        if vcol_sdtype == _SDTYPE_CATEGORICAL:
                            self._categorical_columns.add((table_name, vcol_name))
                    continue

                is_fk = (table_name, f.name) in fk_set
                sdtype, col_constraints = self._resolve_sdtype_and_constraints(
                    field_name=f.name,
                    lb_type=effective_type,
                    is_pk=f.is_primary_key,
                    is_fk=is_fk,
                    col_profile=col_profile,
                )
                col_kwargs: dict[str, Any] = {"sdtype": sdtype}
                if sdtype == _SDTYPE_DATETIME:
                    col_kwargs["datetime_format"] = _datetime_format(f.data_type)

                metadata.add_column(table_name=table_name, column_name=f.name, **col_kwargs)
                self._table_column_defs.setdefault(table_name, []).append(
                    (f.name, dict(col_kwargs)),
                )
                if sdtype == _SDTYPE_CATEGORICAL:
                    self._categorical_columns.add((table_name, f.name))
                constraints.extend(col_constraints)

            # Set primary key
            pk_field = next((f for f in ds.fields if f.is_primary_key), None)
            if pk_field:
                metadata.set_primary_key(table_name=table_name, column_name=pk_field.name)
                self._pk_map[table_name] = pk_field.name

        # SDV requires parent PK and child FK to share the same sdtype;
        # parent PKs are registered as "id", so update each child FK column
        # to "id" before adding the relationship.
        for child_table, child_col in fk_set:
            try:
                metadata.update_column(table_name=child_table, column_name=child_col, sdtype=_SDTYPE_ID)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "Could not update FK column %s.%s to sdtype 'id'; "
                    "add_relationship may reject the type mismatch.",
                    child_table, child_col,
                )

        # Add relationships
        for rel in self._relationships:
            parent_name = id_to_name.get(rel.source_id)
            child_name = id_to_name.get(rel.target_id)
            if not parent_name or not child_name:
                continue

            column_pairs = getattr(rel, "column_pairs", None) or []

            if column_pairs:
                # New structured column_pairs model
                join_keys = [cp for cp in column_pairs if cp.get("role") == "join_key"]
                constraint_cols = [cp for cp in column_pairs if cp.get("role") == "constraint"]

                if not join_keys:
                    logger.warning(
                        "Skipping relationship %s→%s: no join_key column pair.",
                        parent_name, child_name,
                    )
                    continue

                # SDV supports one FK per relationship; use the first join_key
                pk = join_keys[0]
                try:
                    metadata.add_relationship(
                        parent_table_name=parent_name,
                        parent_primary_key=pk["source_column"],
                        child_table_name=child_name,
                        child_foreign_key=pk["target_column"],
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Could not add SDV relationship %s→%s: %s", parent_name, child_name, exc)

                # Track constraint column pairs for post-processing enforcement.
                # FixedCombinations is intentionally skipped: FK columns use
                # sdtype 'id', which is incompatible with FixedCombinations
                # (requires 'boolean'/'categorical').  _enforce_constraint_pairs
                # handles co-match enforcement after synthesis instead.
                for cc in constraint_cols:
                    self._constraint_pairs.append({
                        "parent_table": parent_name,
                        "child_table": child_name,
                        "parent_join_col": pk["source_column"],
                        "child_join_col": pk["target_column"],
                        "parent_constraint_col": cc["source_column"],
                        "child_constraint_col": cc["target_column"],
                    })
            else:
                # Legacy: fall back to handle parsing / source_column fields
                parent_col = (
                    _parse_handle_column(rel.source_handle or "")
                    or getattr(rel, "source_column", None)
                    or ""
                )
                child_col = (
                    _parse_handle_column(rel.target_handle or "")
                    or getattr(rel, "target_column", None)
                    or ""
                )
                if not parent_col or not child_col:
                    logger.warning(
                        "Skipping relationship %s→%s: no join columns specified.",
                        parent_name, child_name,
                    )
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

        # Enforce: if any table has JSON columns with discovered schemas,
        # an LLM generator is required.
        has_llm_json_columns = any(
            bool(schemas) for schemas in self._json_schemas.values()
        )
        if has_llm_json_columns and self._llm_generator is None:
            from app.connectors.base import ConnectorError
            raise ConnectorError(
                "Synthesis requires an OpenAI API key for JSON/VARIANT column generation. "
                "Set the OPENAI_API_KEY environment variable.",
            )

        return metadata, constraints

    def _resolve_sdtype_and_constraints(
        self,
        field_name: str,
        lb_type: str,
        is_pk: bool,
        col_profile: "ColumnProfile | None",
        is_fk: bool = False,
    ) -> tuple[str, list[Any]]:
        """Return (sdtype, constraints_list) for a single column."""
        base_type = lb_type.upper().split("(")[0].strip()
        constraints: list[Any] = []

        # Primary key → id sdtype (SDV treats these as opaque identifiers)
        if is_pk:
            return _SDTYPE_ID, []

        # Numerical — skip constraints for FK columns (will be changed to 'id')
        if base_type in _NUMERICAL_LB_TYPES:
            if not is_fk and col_profile and col_profile.min_value is not None and col_profile.max_value is not None:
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

        # JSON / Binary — use profile cardinality when available, default to text
        # to avoid RDT FrequencyEncoder overflow on high-cardinality columns.
        if base_type in {"JSON", "VARIANT", "OBJECT", "ARRAY", "BINARY", "VARBINARY"}:
            if col_profile is not None:
                low_ratio = col_profile.cardinality_ratio <= _CATEGORICAL_RATIO_THRESHOLD
                low_absolute = col_profile.distinct_count <= _CATEGORICAL_MAX_DISTINCT
                if low_ratio and low_absolute:
                    return _SDTYPE_CATEGORICAL, []
            return _SDTYPE_TEXT, []

        # VARCHAR / TEXT — use profile cardinality when available
        if col_profile is not None:
            low_ratio = col_profile.cardinality_ratio <= _CATEGORICAL_RATIO_THRESHOLD
            low_absolute = col_profile.distinct_count <= _CATEGORICAL_MAX_DISTINCT
            if low_ratio and low_absolute:
                return _SDTYPE_CATEGORICAL, []
            return _SDTYPE_TEXT, []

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
    # FK column collection
    # ------------------------------------------------------------------

    def _collect_fk_columns(self, id_to_name: dict[str, str]) -> list[tuple[str, str]]:
        """Return a list of (child_table_name, child_fk_column) pairs derived
        from all relationships.  Used to align FK sdtypes with parent PKs."""
        result: list[tuple[str, str]] = []
        for rel in self._relationships:
            child_name = id_to_name.get(rel.target_id)
            if not child_name:
                continue

            column_pairs = getattr(rel, "column_pairs", None) or []
            if column_pairs:
                for cp in column_pairs:
                    if cp.get("role") == "join_key":
                        result.append((child_name, cp["target_column"]))
            else:
                child_col = (
                    _parse_handle_column(rel.target_handle or "")
                    or getattr(rel, "target_column", None)
                    or ""
                )
                if child_col:
                    result.append((child_name, child_col))
        return result

    # ------------------------------------------------------------------
    # Drop unknown FK references (manual fallback)
    # ------------------------------------------------------------------

    def _drop_unknown_references_manual(
        self, data: dict[str, pd.DataFrame],
    ) -> dict[str, pd.DataFrame]:
        """Drop child-table rows whose FK values don't exist in the parent PK.

        This is a manual fallback for when SDV's ``drop_unknown_references``
        utility fails (e.g. due to type mismatches or metadata issues).
        Processes relationships in topological order so cascading drops are
        handled correctly.
        """
        id_to_name = {ds.id: ds.name for ds in self._datasets}

        for rel in self._relationships:
            parent_name = id_to_name.get(rel.source_id)
            child_name = id_to_name.get(rel.target_id)
            if not parent_name or not child_name:
                continue
            if parent_name not in data or child_name not in data:
                continue

            # Resolve join columns
            column_pairs = getattr(rel, "column_pairs", None) or []
            if column_pairs:
                join_keys = [cp for cp in column_pairs if cp.get("role") == "join_key"]
                if not join_keys:
                    continue
                parent_col = join_keys[0]["source_column"]
                child_col = join_keys[0]["target_column"]
            else:
                parent_col = (
                    _parse_handle_column(rel.source_handle or "")
                    or getattr(rel, "source_column", None)
                    or ""
                )
                child_col = (
                    _parse_handle_column(rel.target_handle or "")
                    or getattr(rel, "target_column", None)
                    or ""
                )

            if not parent_col or not child_col:
                continue

            parent_df = data[parent_name]
            child_df = data[child_name]
            if parent_col not in parent_df.columns or child_col not in child_df.columns:
                continue

            valid_keys = set(parent_df[parent_col].dropna())
            mask = child_df[child_col].isin(valid_keys) | child_df[child_col].isna()
            before = len(child_df)
            data[child_name] = child_df[mask].reset_index(drop=True)
            dropped = before - len(data[child_name])
            if dropped:
                logger.info(
                    "Dropped %d orphaned FK rows from %s.%s (manual cleanup)",
                    dropped, child_name, child_col,
                )

        return data

    # ------------------------------------------------------------------
    # Runtime cardinality cap
    # ------------------------------------------------------------------

    def _cap_high_cardinality_categoricals(
        self, data: dict[str, pd.DataFrame],
    ) -> None:
        """Downgrade categorical columns to text when actual data cardinality
        exceeds the threshold.

        RDT's FrequencyEncoder builds an interval map per category.  With too
        many distinct values the intervals overflow float64, crashing
        ``np.random.uniform`` with ``OverflowError: Range exceeds valid bounds``.

        This method inspects the *real sample data* (which may differ from the
        profiler statistics) and updates ``self._metadata`` in-place.
        """
        to_remove: list[tuple[str, str]] = []
        for table_name, col_name in self._categorical_columns:
            if table_name not in data:
                continue
            df = data[table_name]
            if col_name not in df.columns:
                continue
            n_distinct = df[col_name].nunique()
            if n_distinct > _CATEGORICAL_MAX_DISTINCT:
                logger.info(
                    "Downgrading %s.%s from categorical → text "
                    "(actual distinct=%d > threshold=%d) to prevent RDT overflow.",
                    table_name, col_name, n_distinct, _CATEGORICAL_MAX_DISTINCT,
                )
                try:
                    self._metadata.update_column(
                        table_name=table_name,
                        column_name=col_name,
                        sdtype=_SDTYPE_TEXT,
                    )
                    to_remove.append((table_name, col_name))
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "Could not update %s.%s to text: %s",
                        table_name, col_name, exc,
                    )
        self._categorical_columns -= set(to_remove)

    # ------------------------------------------------------------------
    # Pandas 3.x / RDT 1.19 NaN workaround
    # ------------------------------------------------------------------

    def _fill_categorical_nulls(
        self, data: dict[str, pd.DataFrame],
    ) -> None:
        """Replace NaN/None in categorical columns with a sentinel string.

        RDT 1.19.0's LabelEncoder checks ``np.nan in freq.index`` to
        detect null categories, but pandas 3.x stores ``None`` (not
        ``np.nan``) in the value_counts index.  The mismatch causes
        ``reindex`` to produce NaN frequencies → NaN interval bounds →
        ``OverflowError`` in ``np.random.uniform``.

        Filling nulls with a sentinel avoids the code path entirely.
        """
        sentinel = "<NULL>"
        for table_name, col_name in self._categorical_columns:
            if table_name not in data:
                continue
            df = data[table_name]
            if col_name not in df.columns:
                continue
            if df[col_name].isna().any():
                df[col_name] = df[col_name].fillna(sentinel)
                logger.debug(
                    "Filled NaN in categorical column %s.%s with sentinel '%s'.",
                    table_name, col_name, sentinel,
                )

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

        # Preserve JSON few-shot samples for LLM prompting before discarding
        if self._llm_generator is not None:
            for s in samples:
                if s.json_samples:
                    self._json_few_shot[s.table_name] = s.json_samples

        data = {s.table_name: s.data.copy() for s in samples}

        # Immediately discard the originals
        for s in samples:
            del s.data
        del samples
        gc.collect()

        # When LLM handles JSON columns, the sampler still flattens them into
        # virtual columns (e.g. properties__browser).  SDV metadata doesn't
        # know about these columns, so drop them before fitting.
        if self._llm_generator is not None:
            for table_name, schemas in self._json_schemas.items():
                if table_name not in data:
                    continue
                df = data[table_name]
                vcol_prefixes = [js.virtual_col_prefix for js in schemas.values()]
                drop_cols = [
                    c for c in df.columns
                    if any(c.startswith(p) for p in vcol_prefixes)
                ]
                if drop_cols:
                    data[table_name] = df.drop(columns=drop_cols)

        # Drop rows with FK references that don't exist in the parent table.
        # Sampling a subset of rows from each table often creates orphaned FKs.
        if self._relationships:
            try:
                from sdv.utils import drop_unknown_references
                data = drop_unknown_references(data, self._metadata, verbose=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning("SDV drop_unknown_references failed (%s); using manual fallback.", exc)
                data = self._drop_unknown_references_manual(data)

        # Guard against RDT overflow: downgrade any categorical column whose
        # actual distinct count in the sample exceeds the safe threshold.
        self._cap_high_cardinality_categoricals(data)

        # Patch: RDT 1.19.0 LabelEncoder crashes on pandas 3.x when
        # categorical columns contain None/NaN.  pd.Series.reindex no
        # longer matches None↔NaN, producing NaN interval bounds that
        # trigger OverflowError in np.random.uniform.  Fill NaN in
        # categorical columns with a sentinel string so RDT never sees
        # a None value.
        self._fill_categorical_nulls(data)

        if not self._relationships and len(data) > 1:
            self._train_parallel(data)
        else:
            synthesizer = HMASynthesizer(self._metadata)
            if self._constraints:
                try:
                    synthesizer.add_constraints(self._constraints)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Could not add all SDV constraints: %s", exc)

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                synthesizer.fit(data)

            self._synthesizer = synthesizer

        # Clean up training data
        del data
        gc.collect()

    # ------------------------------------------------------------------
    # Parallel per-table training (no relationships)
    # ------------------------------------------------------------------

    def _train_parallel(self, data: dict[str, pd.DataFrame]) -> None:
        """Fit independent per-table synthesizers concurrently.

        Used when no relationships exist: each table's model is trained
        in its own thread, giving near-linear speedup with table count.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from sdv.metadata import Metadata
        from sdv.multi_table import HMASynthesizer

        def _fit_one(table_name: str, df: pd.DataFrame) -> Any:
            table_meta = Metadata()
            table_meta.add_table(table_name)
            for col_name, col_kwargs in self._table_column_defs.get(table_name, []):
                table_meta.add_column(table_name, col_name, **col_kwargs)
            pk = self._pk_map.get(table_name)
            if pk:
                table_meta.set_primary_key(table_name, pk)

            synth = HMASynthesizer(table_meta)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                synth.fit({table_name: df})
            return synth

        max_workers = min(len(data), 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_fit_one, name, df): name
                for name, df in data.items()
            }
            for future in as_completed(futures):
                name = futures[future]
                self._per_table_synths[name] = future.result()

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
        if self._synthesizer is None and not self._per_table_synths:
            raise RuntimeError("Call train() before generate().")

        warnings_list: list[str] = []

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if self._per_table_synths:
                synthetic_data: dict[str, pd.DataFrame] = {}
                for table_name, synth in self._per_table_synths.items():
                    result = synth.sample(scale=scale)
                    synthetic_data[table_name] = result[table_name]
            else:
                synthetic_data = self._synthesizer.sample(scale=scale)

        # Enforce cross-table constraint columns (e.g. site_id co-match)
        synthetic_data = self._enforce_constraint_pairs(synthetic_data)

        # Generate or reconstruct JSON columns
        if self._llm_generator is not None:
            synthetic_data, llm_warnings = self._generate_json_via_llm(synthetic_data)
            warnings_list.extend(llm_warnings)
        else:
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

    def _enforce_constraint_pairs(
        self, synthetic_data: dict[str, pd.DataFrame],
    ) -> dict[str, pd.DataFrame]:
        """Post-processing: for each constraint column pair, overwrite the child
        table's constraint column with the value from the matching parent row.

        This guarantees cross-table co-match (e.g. site_id) even when
        FixedCombinations is unavailable or the training data was noisy.
        """
        for cp in self._constraint_pairs:
            parent_tbl = cp["parent_table"]
            child_tbl = cp["child_table"]
            if parent_tbl not in synthetic_data or child_tbl not in synthetic_data:
                continue

            parent_df = synthetic_data[parent_tbl]
            child_df = synthetic_data[child_tbl]

            p_join = cp["parent_join_col"]
            c_join = cp["child_join_col"]
            p_constraint = cp["parent_constraint_col"]
            c_constraint = cp["child_constraint_col"]

            if p_join not in parent_df.columns or c_join not in child_df.columns:
                continue
            if p_constraint not in parent_df.columns:
                continue

            lookup = parent_df.set_index(p_join)[p_constraint]
            mapped = child_df[c_join].map(lookup)
            # Only overwrite where a mapping exists; leave others untouched
            mask = mapped.notna()
            if mask.any():
                child_df.loc[mask, c_constraint] = mapped[mask]
            synthetic_data[child_tbl] = child_df

        return synthetic_data

    def _generate_json_via_llm(
        self, synthetic_data: dict[str, pd.DataFrame],
    ) -> tuple[dict[str, pd.DataFrame], list[str]]:
        """Generate JSON columns via LLM for all tables with JSON schemas."""
        llm_warnings: list[str] = []
        total_tokens = 0
        total_calls = 0
        total_failed = 0

        for table_name, schemas in self._json_schemas.items():
            if table_name not in synthetic_data:
                continue
            df = synthetic_data[table_name]
            few_shot = self._json_few_shot.get(table_name, {})

            for col_name, js in schemas.items():
                json_series, stats = self._llm_generator.generate_json_column(
                    schema=js,
                    num_rows=len(df),
                    context_df=df,
                    few_shot_samples=few_shot.get(col_name),
                )
                df[js.column_name] = json_series
                total_tokens += stats.total_prompt_tokens + stats.total_completion_tokens
                total_calls += stats.total_api_calls
                total_failed += stats.failed_batches

            # Drop any leftover virtual columns from the sampler's flattening
            vcol_prefixes = [js.virtual_col_prefix for js in schemas.values()]
            drop_cols = [
                c for c in df.columns
                if any(c.startswith(p) for p in vcol_prefixes)
            ]
            if drop_cols:
                df = df.drop(columns=drop_cols)

            synthetic_data[table_name] = df

        if total_calls:
            llm_warnings.append(
                f"LLM JSON generation: {total_calls} API call(s), "
                f"{total_tokens} tokens ({self._llm_generator._model})"
            )
        if total_failed:
            llm_warnings.append(
                f"LLM: {total_failed} batch(es) failed; some JSON values may be null"
            )

        return synthetic_data, llm_warnings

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
    if total_json_rows > 0:
        low_ratio = (fi.distinct_count / total_json_rows) <= _CATEGORICAL_RATIO_THRESHOLD
        low_absolute = fi.distinct_count <= _CATEGORICAL_MAX_DISTINCT
        if low_ratio and low_absolute:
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


# Backward-compatibility alias
SnowflakeSynthesizer = SDVSynthesizer
