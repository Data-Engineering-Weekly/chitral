"""ProfileSynthesizer — profile-driven multi-table synthesis engine.

Implements BaseSynthesizer (the seam for future engines). There is no
model training: generation samples directly
from profiled statistics, in fixed-size batches, with every random draw
derived from (seed, table, column, batch) so output is reproducible and
batches are order-independent.

Tables are generated in topological order. Parent join-column values are
retained in memory (the only state that grows with row count: one array
per referenced parent column) so FK columns sample real generated parent
keys — referential integrity holds by construction.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np
import pyarrow as pa

from app.connectors.base import BaseSynthesizer, SynthesisResult
from app.connectors.snowflake.profiler import (
    OTHER_GROUP,
    ColumnProfile,
    derive_generation_hints,
)
from app.connectors.types import is_numerical
from app.generation import quality
from app.generation.column_generators import build_value_generator
from app.generation.constraints import apply_ordering_rules, parse_table_constraints
from app.generation.graph import resolve_join_columns, topological_sort
from app.generation.json_generators import StructuralJsonGenerator
from app.generation.keys import ForeignKeyGenerator, build_pk_generator
from app.generation.rng import derive_rng

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import RelationshipProfile, TableProfile
    from app.connectors.snowflake.sampler import TableSample
    from app.generation.temporal.direct import DirectTemporalStage
    from app.models import Dataset, Relationship

logger = logging.getLogger(__name__)

BATCH_SIZE = 100_000

# sink callback: (table_name, record_batch) -> None
Sink = Callable[[str, pa.RecordBatch], None]


class ProfileSynthesizer(BaseSynthesizer):
    """Multi-table synthesis from profiled statistics. No ML training."""

    def __init__(
        self,
        datasets: list[Dataset],
        relationships: list[Relationship],
        profiles: list[TableProfile] | None = None,
        rel_profiles: list[RelationshipProfile] | None = None,
        llm_generator: Any = None,
        llm_json_columns: set[tuple[str, str]] | None = None,
        seed: int | None = None,
        row_targets: dict[str, int] | None = None,
        conditioned_profiles: list[Any] | None = None,
        temporal_stage: DirectTemporalStage | None = None,
    ) -> None:
        self._datasets = datasets
        self._relationships = relationships
        self._profiles: dict[str, TableProfile] = {
            p.table_name.upper(): p for p in (profiles or [])
        }
        self._rel_profiles: dict[tuple[str, str, str, str], RelationshipProfile] = {
            (
                rp.parent_table.upper(),
                rp.parent_column.upper(),
                rp.child_table.upper(),
                rp.child_column.upper(),
            ): rp
            for rp in (rel_profiles or [])
        }
        self._llm_generator = llm_generator
        self._llm_json_columns = {(t.upper(), c.upper()) for t, c in (llm_json_columns or set())}
        self._seed = seed if seed is not None else 0
        self._temporal_stage = temporal_stage
        self._row_targets = row_targets or {}
        self._json_few_shot: dict[str, dict[str, list[dict]]] = {}

        id_to_name = {ds.id: ds.name for ds in datasets}
        # (child_table, child_col) -> (parent_table, parent_col)
        self._fk_map: dict[tuple[str, str], tuple[str, str]] = {}
        # constraint pairs grouped by child table
        self._constraint_pairs: dict[str, list[dict]] = {}
        # parent JOIN columns: retained null-free (children sample from them)
        self._retain: set[tuple[str, str]] = set()
        # parent columns read BY PARENT ROW INDEX (constraint co-match,
        # cross-table conditioning): retained full-length WITH null masks so
        # FK indices stay row-aligned with the join-column array.
        self._retain_aligned: set[tuple[str, str]] = set()
        # relationships sharing per-parent hotness (correlated fan-out)
        self._correlated_rels: set[tuple[str, str]] = set()
        self._shared_hotness: dict[tuple[str, str], np.ndarray] = {}

        # Cross-table conditioning: child table -> ConditionedChildProfile
        self._conditioned: dict[str, Any] = {}
        for ccp in conditioned_profiles or []:
            ckey = ccp.child_table.upper()
            if ckey not in self._conditioned:
                self._conditioned[ckey] = ccp
                if ccp.discriminator.groups:
                    self._retain_aligned.add(
                        (ccp.parent_table.upper(), ccp.conditioning_column.upper()),
                    )

        for rel in relationships:
            parent = id_to_name.get(rel.source_id)
            child = id_to_name.get(rel.target_id)
            if not parent or not child:
                continue
            parent_col, child_col = resolve_join_columns(rel)
            if not parent_col or not child_col:
                logger.warning(
                    "Skipping relationship %s->%s: no join columns.",
                    parent,
                    child,
                )
                continue
            self._fk_map[(child.upper(), child_col.upper())] = (parent, parent_col)
            self._retain.add((parent.upper(), parent_col.upper()))
            if getattr(rel, "correlated_fanout", False):
                self._correlated_rels.add((child.upper(), child_col.upper()))

            for cc in getattr(rel, "column_pairs", None) or []:
                if cc.get("role") == "constraint":
                    self._constraint_pairs.setdefault(child.upper(), []).append(
                        {
                            "child_join_col": child_col,
                            "parent_table": parent,
                            "parent_constraint_col": cc["source_column"],
                            "child_constraint_col": cc["target_column"],
                        }
                    )
                    self._retain_aligned.add(
                        (parent.upper(), cc["source_column"].upper()),
                    )

        # retained parent JOIN columns (null-free): (TABLE, COL) -> values
        self._retained_arrays: dict[tuple[str, str], np.ndarray] = {}
        # row-aligned retention: (TABLE, COL) -> (full values, null mask|None)
        self._retained_aligned: dict[
            tuple[str, str],
            tuple[np.ndarray, np.ndarray | None],
        ] = {}
        # join columns that dropped null rows: (TABLE, COL) -> original row
        # indices of the kept values (None when nothing was dropped)
        self._retained_keep_idx: dict[tuple[str, str], np.ndarray | None] = {}
        if self._temporal_stage is not None:
            self._retain_aligned.update(self._temporal_stage.required_aligned_columns)

    # ------------------------------------------------------------------
    # BaseSynthesizer lifecycle
    # ------------------------------------------------------------------

    def train(self, samples: list[TableSample]) -> None:
        """No model to fit. Captures JSON few-shot examples when an LLM
        template tier is configured, then drops the samples (privacy)."""
        if self._llm_generator is not None:
            for s in samples:
                if s.json_samples:
                    self._json_few_shot[s.table_name.upper()] = s.json_samples
        for s in samples:
            if hasattr(s, "data"):
                del s.data
        del samples

    def configure_temporal_stage(self, stage: DirectTemporalStage) -> None:
        """Attach the direct temporal fast path before generation begins."""
        if self._retained_arrays or self._retained_aligned:
            raise RuntimeError("temporal stage must be configured before generation")
        self._temporal_stage = stage
        self._retain_aligned.update(stage.required_aligned_columns)

    @property
    def temporal_retained_bytes(self) -> int:
        """Current direct-temporal anchor state retained by the engine."""
        return sum(
            values.nbytes + (mask.nbytes if mask is not None else 0)
            for values, mask in self._retained_aligned.values()
        )

    def generate(self, scale: float = 1.0) -> SynthesisResult:
        """In-memory generation: returns pandas DataFrames."""
        batches: dict[str, list[pa.RecordBatch]] = {}

        def sink(table: str, batch: pa.RecordBatch) -> None:
            batches.setdefault(table, []).append(batch)

        score, warnings = self.generate_to_sink(sink, scale=scale)

        tables = {name: pa.Table.from_batches(parts).to_pandas() for name, parts in batches.items()}
        return SynthesisResult(
            tables=tables,
            quality_score=score,
            diagnostic_warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Core streaming generation
    # ------------------------------------------------------------------

    def generate_to_sink(
        self,
        sink: Sink,
        scale: float = 1.0,
        progress: Callable[[str], None] | None = None,
    ) -> tuple[float, list[str]]:
        """Generate all tables in topological order, pushing RecordBatches
        to the sink. Returns (quality_score, warnings)."""
        ordered = topological_sort(self._datasets, self._relationships)
        collectors: dict[str, quality.StatsCollector] = {}
        profiles_by_column: dict[str, ColumnProfile] = {}
        pair_collectors: list[quality.PairOrderCollector] = []
        tuple_collectors: list[quality.TupleUniqueCollector] = []
        warnings: list[str] = []
        for ccp in self._conditioned.values():
            warnings.extend(ccp.profiling_warnings)

        for ds in ordered:
            table = ds.name
            profile = self._profiles.get(table.upper())
            if profile is not None and profile.profiling_warnings:
                warnings.extend(profile.profiling_warnings)
            n_rows = self._row_targets.get(table)
            if n_rows is None:
                base_rows = profile.total_rows if profile else 1000
                n_rows = max(round(base_rows * scale), 1)
            if progress:
                progress(f"Generating {n_rows:,} rows for {table}…")
            self._generate_table(
                ds,
                profile,
                n_rows,
                sink,
                collectors,
                profiles_by_column,
                pair_collectors,
                tuple_collectors,
                warnings,
            )

        if progress:
            progress("Scoring quality against profiles…")
        score, q_warnings = quality.evaluate(
            profiles_by_column,
            collectors,
            pair_collectors=pair_collectors,
            tuple_collectors=tuple_collectors,
        )
        return score, warnings + q_warnings

    def _generate_table(
        self,
        ds: Dataset,
        profile: TableProfile | None,
        n_rows: int,
        sink: Sink,
        collectors: dict[str, quality.StatsCollector],
        profiles_by_column: dict[str, ColumnProfile],
        pair_collectors: list[quality.PairOrderCollector],
        tuple_collectors: list[quality.TupleUniqueCollector],
        warnings: list[str],
    ) -> None:
        table = ds.name
        tkey = table.upper()
        json_schemas = profile.json_schemas if profile else {}

        # Build per-column plans once per table
        plans: list[_ColumnPlan] = []
        for f in ds.fields:
            col_profile = profile.get_column(f.name) if profile else None
            if col_profile is None:
                col_profile = _stub_profile(f.name, f.data_type, n_rows)
            plans.append(
                self._build_plan(
                    tkey,
                    f,
                    col_profile,
                    json_schemas,
                    warnings,
                    n_rows,
                )
            )

        # Per-table synthesis_config (ordering rules etc.), validated against
        # the plans — dangling column names are dropped with a warning.
        plans_by_upper = {p.name.upper(): p for p in plans}
        table_constraints = parse_table_constraints(ds, plans_by_upper, warnings)

        # Composite unique groups claim their member plans (role="composite")
        # BEFORE ordering rules are finalized, so rules can't touch members.
        composite_groups = self._build_composite_groups(
            table,
            tkey,
            table_constraints.composite_unique_keys,
            plans_by_upper,
            n_rows,
            warnings,
        )
        for group in composite_groups:
            tuple_collectors.append(
                quality.TupleUniqueCollector(table, group.columns),
            )
        group_tuple_collectors = (
            list(
                zip(composite_groups, tuple_collectors[-len(composite_groups) :], strict=False),
            )
            if composite_groups
            else []
        )

        # Discriminator row context (conditional generation), built after
        # roles are final so key columns are never conditioned.
        disc_ctx = self._build_discriminator_context(
            profile,
            plans_by_upper,
            table,
            tkey,
            collectors,
            profiles_by_column,
            warnings,
        )
        # Cross-table conditioning: group ids derived from the sampled
        # parent rows instead of drawn from rng. Own discriminator wins.
        cond_ctx = self._build_conditioning_context(
            disc_ctx,
            plans_by_upper,
            table,
            tkey,
            collectors,
            profiles_by_column,
            warnings,
        )

        table_constraints.ordering_rules = [
            rule
            for rule in table_constraints.ordering_rules
            if not _rule_touches_composite(rule, plans_by_upper, table, warnings)
        ]
        rule_collectors = {
            (rule.lower, rule.higher): quality.PairOrderCollector(
                table,
                rule.lower,
                rule.higher,
            )
            for rule in table_constraints.ordering_rules
        }
        pair_collectors.extend(rule_collectors.values())

        for plan in plans:
            key = f"{table}.{plan.name}"
            profiles_by_column[key] = plan.profile
            collectors[key] = quality.StatsCollector(
                key,
                track_unique=plan.role in ("pk",)
                or (plan.role == "value" and plan.profile.uniqueness is not None),
                role=plan.role,
            )

        constraint_pairs = self._constraint_pairs.get(tkey, [])
        retained_cols = {col for (t, col) in self._retain if t == tkey}
        aligned_cols = {col for (t, col) in self._retain_aligned if t == tkey}
        retained_parts: dict[str, list[np.ndarray]] = {col: [] for col in retained_cols}
        # original row indices of values kept in retained_parts
        keep_parts: dict[str, list[np.ndarray]] = {col: [] for col in retained_cols}
        keep_dropped: dict[str, bool] = {col: False for col in retained_cols}
        # full-length values + null masks (row-aligned with FK indices)
        aligned_parts: dict[str, list[tuple[np.ndarray, np.ndarray | None]]] = {
            col: [] for col in aligned_cols
        }

        offset = 0
        batch_idx = 0
        while offset < n_rows:
            bn = min(BATCH_SIZE, n_rows - offset)
            arrays: dict[str, np.ndarray] = {}
            masks: dict[str, np.ndarray | None] = {}
            fk_indices: dict[str, np.ndarray] = {}  # child_join_col -> parent idx
            group_ids: np.ndarray | None = None

            # Composite unique groups generate their member columns together
            # (tuple uniqueness via global-index decomposition).
            group_outputs: dict[str, np.ndarray] = {}
            for group in composite_groups:
                group_outputs.update(group.generate(bn, batch_start=offset))
                for col, idx in group.last_parent_indices.items():
                    fk_indices[col.upper()] = idx

            def gen_plan(plan: _ColumnPlan) -> None:
                col_rng = derive_rng(self._seed, "col", tkey, plan.name.upper(), batch_idx)
                values = plan.generator.generate(bn, rng=col_rng, batch_start=offset)

                if group_ids is not None:
                    if disc_ctx is not None and plan is disc_ctx.plan:
                        values = disc_ctx.render_labels(values, group_ids)
                    elif plan.group_variants:
                        for gi, variant in plan.group_variants.items():
                            mask_g = group_ids == gi
                            count = int(mask_g.sum())
                            if count:
                                values[mask_g] = variant.generate(
                                    count,
                                    rng=derive_rng(
                                        self._seed,
                                        "col",
                                        tkey,
                                        plan.name.upper(),
                                        batch_idx,
                                        gi,
                                    ),
                                    batch_start=0,
                                )

                null_rate = 0.0 if plan.role == "pk" else plan.profile.null_rate
                mask = None
                if group_ids is not None and plan.group_null_rates is not None:
                    # -1 sentinel rows (NULL fk / unmatched parent) fall back
                    # to the base null rate — never index with the sentinel.
                    rates = np.where(
                        group_ids >= 0,
                        plan.group_null_rates[np.clip(group_ids, 0, None)],
                        np.nan,
                    )
                    rates = np.where(np.isnan(rates), null_rate, rates)
                    if (rates > 0).any():
                        null_rng = derive_rng(
                            self._seed,
                            "null",
                            tkey,
                            plan.name.upper(),
                            batch_idx,
                        )
                        mask = null_rng.random(bn) < rates
                elif null_rate > 0:
                    null_rng = derive_rng(
                        self._seed,
                        "null",
                        tkey,
                        plan.name.upper(),
                        batch_idx,
                    )
                    mask = null_rng.random(bn) < null_rate

                arrays[plan.name] = values
                masks[plan.name] = mask
                if plan.role == "fk" and plan.generator.last_indices is not None:
                    fk_indices[plan.name.upper()] = plan.generator.last_indices

            # Two passes: keys first so cross-table conditioning can derive
            # the row context from the sampled parent rows; value columns
            # second. Order within a pass cannot affect output — every rng
            # stream is derived per (column, batch) namespace.
            for plan in plans:
                if plan.role in ("pk", "fk"):
                    gen_plan(plan)

            if disc_ctx is not None:
                group_ids = disc_ctx.draw_group_ids(
                    bn,
                    derive_rng(self._seed, "disc", tkey, batch_idx),
                )
            elif cond_ctx is not None:
                fk_idx = fk_indices.get(cond_ctx.fk_col)
                if fk_idx is not None:
                    group_ids = cond_ctx.derive_group_ids(
                        fk_idx,
                        masks.get(cond_ctx.fk_col_name),
                    )

            for plan in plans:
                if plan.role == "composite":
                    arrays[plan.name] = group_outputs[plan.name]
                    masks[plan.name] = None  # NULLs break tuple semantics
                elif plan.role not in ("pk", "fk"):
                    gen_plan(plan)

            # Cross-table co-match: copy constraint columns from the exact
            # parent rows the FK sampled. Aligned arrays are full-length, so
            # FK indices (which index the null-free join array) are first
            # translated back to original parent row indices.
            for cp in constraint_pairs:
                idx = fk_indices.get(cp["child_join_col"].upper())
                parent_tkey = cp["parent_table"].upper()
                aligned = self._retained_aligned.get(
                    (parent_tkey, cp["parent_constraint_col"].upper()),
                )
                if idx is None or aligned is None:
                    continue
                join_ref = self._fk_map.get(
                    (tkey, cp["child_join_col"].upper()),
                )
                keep = None
                if join_ref is not None:
                    keep = self._retained_keep_idx.get(
                        (parent_tkey, join_ref[1].upper()),
                    )
                row_idx = keep[idx] if keep is not None else idx
                child_col = _match_column(arrays, cp["child_constraint_col"])
                if child_col:
                    vals, pmask = aligned
                    arrays[child_col] = vals[row_idx]
                    masks[child_col] = pmask[row_idx] if pmask is not None else None

            if self._temporal_stage is not None:
                self._temporal_stage.process_batch(
                    table,
                    arrays,
                    masks,
                    fk_indices,
                    batch_start=offset,
                    retained_aligned=self._retained_aligned,
                    retained_keep_idx=self._retained_keep_idx,
                )

            # Intra-table ordering rules (lower <= higher), enforced by
            # swapping out-of-order pairs — after co-match copies so the
            # final values are constrained, before observe/emit.
            if table_constraints.ordering_rules:
                apply_ordering_rules(
                    arrays,
                    masks,
                    table_constraints.ordering_rules,
                )
                for rule in table_constraints.ordering_rules:
                    joint = np.ones(bn, dtype=bool)
                    for m in (masks.get(rule.lower), masks.get(rule.higher)):
                        if m is not None:
                            joint &= ~m
                    rule_collectors[(rule.lower, rule.higher)].observe(
                        arrays[rule.lower],
                        arrays[rule.higher],
                        joint,
                    )

            for group, tc in group_tuple_collectors:
                tc.observe([arrays[c] for c in group.columns])

            # Per-group quality spot checks (largest conditioned groups)
            active_ctx = disc_ctx if disc_ctx is not None else cond_ctx
            if active_ctx is not None and group_ids is not None:
                for plan, gi, key in active_ctx.spot_checks:
                    mask_g = group_ids == gi
                    if mask_g.any():
                        col_mask = masks[plan.name]
                        collectors[key].observe(
                            arrays[plan.name][mask_g],
                            col_mask[mask_g] if col_mask is not None else None,
                        )

            # Observe + emit
            pa_arrays = []
            names = []
            for plan in plans:
                values = arrays[plan.name]
                mask = masks[plan.name]
                collectors[f"{table}.{plan.name}"].observe(values, mask)
                pa_arrays.append(_to_arrow(values, mask))
                names.append(plan.name)
                base = plan.name.upper()
                if base in retained_parts:
                    retained_parts[base].append(_masked_values(values, mask))
                    if mask is not None and mask.any():
                        keep_parts[base].append(np.nonzero(~mask)[0] + offset)
                        keep_dropped[base] = True
                    else:
                        keep_parts[base].append(
                            np.arange(bn, dtype=np.int64) + offset,
                        )
                if base in aligned_parts:
                    retained_values = (
                        self._temporal_stage.prepare_retained(table, base, values)
                        if self._temporal_stage is not None
                        else values
                    )
                    aligned_parts[base].append(
                        (retained_values, mask.copy() if mask is not None else None),
                    )
            sink(table, pa.RecordBatch.from_arrays(pa_arrays, names=names))

            offset += bn
            batch_idx += 1

        for col, parts in retained_parts.items():
            if parts:
                self._retained_arrays[(tkey, col)] = np.concatenate(parts)
                self._retained_keep_idx[(tkey, col)] = (
                    np.concatenate(keep_parts[col]) if keep_dropped[col] else None
                )
        for col, parts in aligned_parts.items():
            if parts:
                values = np.concatenate([v for v, _ in parts])
                if any(m is not None for _, m in parts):
                    mask = np.concatenate(
                        [m if m is not None else np.zeros(len(v), dtype=bool) for v, m in parts]
                    )
                else:
                    mask = None
                self._retained_aligned[(tkey, col)] = (values, mask)

    # ------------------------------------------------------------------
    # Discriminator (conditional generation)
    # ------------------------------------------------------------------

    _SPOT_CHECK_GROUPS = 3

    def _build_discriminator_context(
        self,
        profile: TableProfile | None,
        plans_by_upper: dict[str, _ColumnPlan],
        table: str,
        tkey: str,
        collectors: dict[str, quality.StatsCollector],
        profiles_by_column: dict[str, ColumnProfile],
        warnings: list[str],
    ) -> _DiscriminatorContext | None:
        disc = profile.discriminator if profile else None
        if disc is None:
            return None

        disc_plan = plans_by_upper.get(disc.column.upper())
        if (
            disc_plan is None
            or disc_plan.role != "value"
            or (disc_plan.profile.uniqueness is not None)
        ):
            warnings.append(
                f"{table}: discriminator '{disc.column}' is not a plain value "
                "column in this run; conditional generation disabled.",
            )
            return None

        ctx = _DiscriminatorContext(
            disc_plan,
            disc.groups,
            disc.group_freqs,
            disc.groups.index(OTHER_GROUP) if OTHER_GROUP in disc.groups else None,
        )
        ctx.spot_checks = self._attach_group_variants(
            groups=disc.groups,
            group_freqs=disc.group_freqs,
            other_idx=ctx.other_idx,
            stats_for=lambda plan, label: (plan.profile.group_stats or {}).get(label),
            exclude_plan=disc_plan,
            plans_by_upper=plans_by_upper,
            table=table,
            tkey=tkey,
            key_for=lambda plan, label: f"{table}.{plan.name}[{label}]",
            collectors=collectors,
            profiles_by_column=profiles_by_column,
        )
        return ctx

    def _attach_group_variants(
        self,
        groups: list[str],
        group_freqs: list[float],
        other_idx: int | None,
        stats_for,
        exclude_plan,
        plans_by_upper: dict[str, _ColumnPlan],
        table: str,
        tkey: str,
        key_for,
        collectors: dict[str, quality.StatsCollector],
        profiles_by_column: dict[str, ColumnProfile],
    ) -> list[tuple[_ColumnPlan, int, str]]:
        """Attach per-group generator variants + null rates to value plans.

        Shared by within-table (F4) and cross-table (F5) conditioning —
        only the source of GroupStats and the spot-check key format differ.
        Returns the spot-check (plan, group_idx, key) triples for the
        largest named groups.
        """
        spot_order = sorted(
            (gi for gi in range(len(groups)) if gi != other_idx),
            key=lambda gi: group_freqs[gi],
            reverse=True,
        )[: self._SPOT_CHECK_GROUPS]

        spot_checks: list[tuple[_ColumnPlan, int, str]] = []
        for plan in plans_by_upper.values():
            if plan.role != "value" or plan is exclude_plan:
                continue
            variants: dict[int, object] = {}
            null_rates = np.full(len(groups), np.nan)
            for gi, label in enumerate(groups):
                gs = stats_for(plan, label)
                if gs is None:
                    continue
                overlay = _overlay_profile(plan.profile, gs)
                variants[gi] = build_value_generator(
                    overlay,
                    derive_rng(self._seed, "pool", tkey, plan.name.upper(), gi),
                )
                null_rates[gi] = gs.null_rate
                if gi in spot_order:
                    key = key_for(plan, label)
                    profiles_by_column[key] = overlay
                    collectors[key] = quality.StatsCollector(key, role="value")
                    spot_checks.append((plan, gi, key))
            if variants:
                plan.group_variants = variants
                plan.group_null_rates = null_rates
        return spot_checks

    def _build_conditioning_context(
        self,
        disc_ctx: _DiscriminatorContext | None,
        plans_by_upper: dict[str, _ColumnPlan],
        table: str,
        tkey: str,
        collectors: dict[str, quality.StatsCollector],
        profiles_by_column: dict[str, ColumnProfile],
        warnings: list[str],
    ) -> _ParentConditioningContext | None:
        """Cross-table conditioning (F5): row context derived from sampled
        parent rows. The table's own discriminator takes precedence."""
        ccp = self._conditioned.get(tkey)
        if ccp is None or not ccp.discriminator.groups:
            return None
        if disc_ctx is not None:
            warnings.append(
                f"{table}: table has its own discriminator "
                f"'{disc_ctx.plan.name}'; cross-table conditioning on "
                f"{ccp.parent_table}.{ccp.conditioning_column} skipped.",
            )
            return None

        fk_key = ccp.child_fk_column.upper()
        fk_plan = plans_by_upper.get(fk_key)
        fk_ref = self._fk_map.get((tkey, fk_key))
        if fk_plan is None or fk_ref is None:
            warnings.append(
                f"{table}: conditioning FK column '{ccp.child_fk_column}' "
                "not found; cross-table conditioning skipped.",
            )
            return None
        parent_tkey = ccp.parent_table.upper()
        aligned = self._retained_aligned.get(
            (parent_tkey, ccp.conditioning_column.upper()),
        )
        if aligned is None:
            warnings.append(
                f"{table}: parent column {ccp.parent_table}."
                f"{ccp.conditioning_column} was not generated; cross-table "
                "conditioning skipped.",
            )
            return None

        groups = ccp.discriminator.groups
        other_idx = groups.index(OTHER_GROUP) if OTHER_GROUP in groups else None

        # Map each retained parent row to its group index, normalizing the
        # generated values through the same label coercion used for SQL
        # ::VARCHAR labels (string compare on the rendered form).
        parent_profile = self._profiles.get(parent_tkey)
        cond_col_profile = (
            parent_profile.get_column(ccp.conditioning_column) if parent_profile else None
        )
        label_to_gi: dict[str, int] = {}
        for gi, label in enumerate(groups):
            if gi == other_idx:
                continue
            label_to_gi[label] = gi
            if cond_col_profile is not None:
                label_to_gi.setdefault(
                    str(_coerce_label(label, cond_col_profile)),
                    gi,
                )
        default_gi = other_idx if other_idx is not None else -1

        values, pmask = aligned
        parent_group_ids = np.fromiter(
            (label_to_gi.get(str(v), default_gi) for v in values),
            dtype=np.int64,
            count=len(values),
        )
        if pmask is not None:
            parent_group_ids[pmask] = -1

        ctx = _ParentConditioningContext(
            labels=groups,
            other_idx=other_idx,
            fk_col=fk_key,
            fk_col_name=fk_plan.name,
            parent_group_ids=parent_group_ids,
            keep_idx=self._retained_keep_idx.get(
                (parent_tkey, fk_ref[1].upper()),
            ),
        )
        ctx.spot_checks = self._attach_group_variants(
            groups=groups,
            group_freqs=ccp.discriminator.group_freqs,
            other_idx=other_idx,
            stats_for=lambda plan, label: ccp.column_group_stats.get(
                plan.name,
                {},
            ).get(label),
            exclude_plan=None,
            plans_by_upper=plans_by_upper,
            table=table,
            tkey=tkey,
            key_for=lambda plan, label: f"{table}.{plan.name}[{ccp.conditioning_column}={label}]",
            collectors=collectors,
            profiles_by_column=profiles_by_column,
        )
        return ctx

    # ------------------------------------------------------------------
    # Composite unique key groups
    # ------------------------------------------------------------------

    def _build_composite_groups(
        self,
        table: str,
        tkey: str,
        groups: list[list[str]],
        plans_by_upper: dict[str, _ColumnPlan],
        n_rows: int,
        warnings: list[str],
    ) -> list:
        """Validate configured composite keys and build their generators.

        Member plans are claimed with role="composite"; their values come
        from the group generator instead of per-column sampling.
        """
        from app.generation.composite import CompositeUniqueGenerator

        built = []
        for group_idx, cols in enumerate(groups):
            member_plans = [plans_by_upper[c.upper()] for c in cols]

            already = next(
                (p for p in member_plans if p.role == "pk" or p.profile.uniqueness is not None),
                None,
            )
            if already is not None:
                warnings.append(
                    f"{table}: composite key ({', '.join(cols)}) skipped — "
                    f"'{already.name}' is already unique, so tuples are "
                    "unique by inclusion.",
                )
                continue
            if any(p.role == "json" for p in member_plans):
                warnings.append(
                    f"{table}: composite key ({', '.join(cols)}) skipped — "
                    "JSON columns cannot be key members.",
                )
                continue

            fk_parent_arrays: dict[str, np.ndarray] = {}
            missing_parent = False
            for p in member_plans:
                fk_ref = self._fk_map.get((tkey, p.name.upper()))
                if fk_ref is None:
                    continue
                parent_table, parent_col = fk_ref
                parent_keys = self._retained_arrays.get(
                    (parent_table.upper(), parent_col.upper()),
                )
                if parent_keys is None:
                    missing_parent = True
                    break
                fk_parent_arrays[p.name] = parent_keys
                warnings.append(
                    f"{table}: composite key member '{p.name}' is a foreign "
                    "key — referential integrity is preserved, but its "
                    "profiled fan-out shape is replaced by ~uniform sampling.",
                )
            if missing_parent:
                warnings.append(
                    f"{table}: composite key ({', '.join(cols)}) skipped — "
                    "parent table not generated.",
                )
                continue

            for p in member_plans:
                if p.profile.null_rate > 0:
                    warnings.append(
                        f"{table}: composite key member '{p.name}' had a "
                        f"profiled null rate of {p.profile.null_rate:.0%}; "
                        "generated without NULLs to keep tuples comparable.",
                    )
                p.role = "composite"

            built.append(
                CompositeUniqueGenerator(
                    table=tkey,
                    group_idx=group_idx,
                    columns=[p.name for p in member_plans],
                    profiles={p.name: p.profile for p in member_plans},
                    total_rows=n_rows,
                    seed=self._seed,
                    fk_parent_arrays=fk_parent_arrays or None,
                    warnings=warnings,
                )
            )
        return built

    # ------------------------------------------------------------------
    # Column planning
    # ------------------------------------------------------------------

    def _build_plan(
        self,
        tkey: str,
        f: Any,
        col_profile: ColumnProfile,
        json_schemas: dict,
        warnings: list[str],
        n_rows: int = 0,
    ) -> _ColumnPlan:
        name = f.name
        ckey = name.upper()

        fk_ref = self._fk_map.get((tkey, ckey))
        if fk_ref is not None:
            parent_table, parent_col = fk_ref
            parent_keys = self._retained_arrays.get(
                (parent_table.upper(), parent_col.upper()),
            )
            if parent_keys is None:
                warnings.append(
                    f"{tkey}.{name}: parent {parent_table}.{parent_col} not "
                    "generated; falling back to value generation.",
                )
            else:
                rel_profile = self._rel_profiles.get(
                    (parent_table.upper(), parent_col.upper(), tkey, ckey),
                )
                # Correlated fan-out: opted-in siblings of the same parent
                # share one uniform "hotness" vector (namespace keyed by
                # parent only — distinct from the per-relationship stream,
                # so non-opted relationships keep their exact prior draws).
                hotness = None
                if (tkey, ckey) in self._correlated_rels:
                    hot_key = (parent_table.upper(), parent_col.upper())
                    hotness = self._shared_hotness.get(hot_key)
                    if hotness is None or len(hotness) != len(parent_keys):
                        hotness = derive_rng(
                            self._seed,
                            "fanout",
                            parent_table.upper(),
                        ).random(len(parent_keys))
                        self._shared_hotness[hot_key] = hotness
                gen = ForeignKeyGenerator(
                    parent_keys=parent_keys,
                    rel_profile=rel_profile,
                    fanout_rng=derive_rng(
                        self._seed,
                        "fanout",
                        parent_table.upper(),
                        tkey,
                        ckey,
                    ),
                    hotness_uniforms=hotness,
                )
                return _ColumnPlan(name, "fk", gen, col_profile)

        if getattr(f, "is_primary_key", False):
            if col_profile.pk_strategy is None:
                derive_generation_hints(col_profile)
            return _ColumnPlan(name, "pk", build_pk_generator(col_profile), col_profile)

        schema = json_schemas.get(name) or json_schemas.get(name.upper())
        if schema is not None and schema.fields:
            if (tkey, ckey) in self._llm_json_columns and self._llm_generator is not None:
                from app.generation.json_generators import TemplateJsonGenerator

                table_fs = self._json_few_shot.get(tkey, {})
                few_shot = table_fs.get(name) or table_fs.get(name.upper())
                gen = TemplateJsonGenerator(
                    schema,
                    self._llm_generator,
                    few_shot_samples=few_shot,
                )
                if gen.llm_stats is not None:
                    warnings.append(
                        f"{tkey}.{name}: LLM template pool generated "
                        f"({gen.llm_stats.total_api_calls} API call(s), "
                        f"{gen.llm_stats.total_prompt_tokens + gen.llm_stats.total_completion_tokens} tokens)",
                    )
                return _ColumnPlan(name, "json", gen, col_profile)
            return _ColumnPlan(
                name,
                "json",
                StructuralJsonGenerator(schema),
                col_profile,
            )

        pool_rng = derive_rng(self._seed, "pool", tkey, ckey)
        return _ColumnPlan(
            name,
            "value",
            build_value_generator(col_profile, pool_rng, target_rows=n_rows),
            col_profile,
        )


class _ColumnPlan:
    __slots__ = (
        "generator",
        "group_null_rates",
        "group_variants",
        "name",
        "profile",
        "role",
    )

    def __init__(self, name: str, role: str, generator, profile: ColumnProfile):
        self.name = name
        self.role = role
        self.generator = generator
        self.profile = profile
        # Conditional generation (discriminator): group index -> generator,
        # and per-group null rates (NaN -> use the base profile's rate).
        self.group_variants: dict[int, object] | None = None
        self.group_null_rates: np.ndarray | None = None


class _DiscriminatorContext:
    """Per-table row context for conditional generation.

    Each batch draws one group id per row; the discriminator column renders
    the group label, and conditioned columns sample from their group's
    distribution — giving row-coherent cross-column correlation.
    """

    __slots__ = ("cum_freqs", "labels", "other_idx", "plan", "spot_checks")

    def __init__(
        self, plan: _ColumnPlan, labels: list[str], freqs: list[float], other_idx: int | None
    ) -> None:
        self.plan = plan
        self.labels = labels
        total = sum(freqs) or 1.0
        self.cum_freqs = np.cumsum(np.asarray(freqs, dtype=np.float64) / total)
        self.other_idx = other_idx
        # (plan, group_idx, collector_key) triples for quality spot checks
        self.spot_checks: list[tuple[_ColumnPlan, int, str]] = []

    def draw_group_ids(self, n: int, rng: np.random.Generator) -> np.ndarray:
        """Handle draw group ids.

        Args:
            n: int.
            rng: np.random.Generator.

        Returns:
            np.ndarray.
        """
        idx = np.searchsorted(self.cum_freqs, rng.random(n), side="right")
        return np.clip(idx, 0, len(self.labels) - 1)

    def render_labels(self, base_values: np.ndarray, group_ids: np.ndarray) -> np.ndarray:
        """Named groups get their label (type-coerced); '__other__' rows
        keep the base generator's value (tail of the distribution)."""
        out = base_values.astype(object)
        profile = self.plan.profile
        for gi, label in enumerate(self.labels):
            if gi == self.other_idx:
                continue
            out[group_ids == gi] = _coerce_label(label, profile)
        return out


class _ParentConditioningContext:
    """Cross-table row context: each child row inherits the group of the
    parent row its FK sampled (no rng draw — derived, deterministic)."""

    __slots__ = (
        "fk_col",
        "fk_col_name",
        "keep_idx",
        "labels",
        "other_idx",
        "parent_group_ids",
        "spot_checks",
    )

    def __init__(
        self,
        labels: list[str],
        other_idx: int | None,
        fk_col: str,
        fk_col_name: str,
        parent_group_ids: np.ndarray,
        keep_idx: np.ndarray | None,
    ) -> None:
        self.labels = labels
        self.other_idx = other_idx
        self.fk_col = fk_col  # UPPER, for fk_indices lookup
        self.fk_col_name = fk_col_name  # original case, for masks lookup
        self.parent_group_ids = parent_group_ids
        self.keep_idx = keep_idx  # null-free join array -> orig rows
        self.spot_checks: list[tuple[_ColumnPlan, int, str]] = []

    def derive_group_ids(
        self,
        fk_idx: np.ndarray,
        fk_null_mask: np.ndarray | None,
    ) -> np.ndarray:
        """Handle derive group ids.

        Args:
            fk_idx: np.ndarray.
            fk_null_mask: np.ndarray | None.

        Returns:
            np.ndarray.
        """
        row_idx = self.keep_idx[fk_idx] if self.keep_idx is not None else fk_idx
        gids = self.parent_group_ids[row_idx]
        if fk_null_mask is not None:
            gids = np.where(fk_null_mask, -1, gids)
        return gids


def _coerce_label(label: str, profile: ColumnProfile):
    try:
        if profile.is_integer:
            return int(float(label))
        if is_numerical(profile.data_type):
            return float(label)
    except (ValueError, TypeError):
        pass
    return label


def _overlay_profile(base: ColumnProfile, gs) -> ColumnProfile:
    """Base column profile with one group's stats overlaid (for the
    per-group variant generator and spot-check comparison)."""
    overlay = copy.copy(base)
    overlay.null_rate = gs.null_rate
    overlay.group_stats = None
    overlay.uniqueness = None
    overlay.pk_strategy = None
    if gs.quantiles:
        overlay.quantiles = gs.quantiles
    if gs.top_categories:
        overlay.top_categories = gs.top_categories
        overlay.top_category_freqs = gs.top_category_freqs
    if gs.true_rate is not None:
        overlay.true_rate = gs.true_rate
    return overlay


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _rule_touches_composite(
    rule,
    plans_by_upper: dict,
    table: str,
    warnings: list[str],
) -> bool:
    """Ordering rules can't swap values into/out of composite key members."""
    for name in (rule.lower, rule.higher):
        plan = plans_by_upper.get(name.upper())
        if plan is not None and plan.role == "composite":
            warnings.append(
                f"{table}: ordering rule {rule.lower}<={rule.higher} skipped "
                f"('{name}' is a composite unique key member)",
            )
            return True
    return False


def _stub_profile(name: str, data_type: str, total_rows: int) -> ColumnProfile:
    return ColumnProfile(
        column_name=name,
        data_type=data_type or "VARCHAR",
        total_rows=total_rows,
        null_count=0,
        null_rate=0.0,
        distinct_count=total_rows,
        cardinality_ratio=1.0,
    )


def _match_column(arrays: dict[str, np.ndarray], name: str) -> str | None:
    if name in arrays:
        return name
    upper = name.upper()
    for k in arrays:
        if k.upper() == upper:
            return k
    return None


def _masked_values(values: np.ndarray, mask: np.ndarray | None) -> np.ndarray:
    """Values with nulls removed — retained parent keys must be sampleable."""
    if mask is None or not mask.any():
        return values
    return values[~mask]


def _to_arrow(values: np.ndarray, mask: np.ndarray | None) -> pa.Array:
    if values.dtype == object:
        if mask is not None and mask.any():
            values = values.copy()
            values[mask] = None
        return pa.array(values)
    return pa.array(values, mask=mask if mask is not None else None)
