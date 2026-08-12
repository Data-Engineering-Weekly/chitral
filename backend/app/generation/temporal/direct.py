"""Vectorized in-stream fast path for direct field-to-field temporal rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from app.generation.specs.compiler import GenerationPlan
from app.generation.temporal.quality import TemporalRuleCollector
from app.generation.temporal.stage import (
    ResolvedAnchor,
    TemporalBatch,
    TemporalGenerationStage,
    TemporalRulePlan,
    TemporalStageError,
    TemporalStagePlan,
)

if TYPE_CHECKING:
    from app.generation.contracts import CancellationSignal


class _NeverCancelled:
    deadline = None

    def checkpoint(self) -> None:
        return


@dataclass(frozen=True, slots=True)
class _DirectRule:
    rule_id: str
    parent_table: str
    parent_join_column: str
    parent_timestamp_column: str
    child_table: str
    child_join_column: str
    child_timestamp_column: str
    minimum_delay_ms: int
    maximum_delay_ms: int
    null_behavior: str
    target_timestamp_semantics: str


class DirectTemporalStage:
    """Applies direct parent-child temporal rules before batch observation."""

    def __init__(
        self,
        plan: GenerationPlan,
        *,
        seed: int,
        cancellation: CancellationSignal | None = None,
    ) -> None:
        if not self.supports(plan):
            raise TemporalStageError(
                "TEMPORAL_DIRECT_PATH_UNSUPPORTED",
                "The compiled plan requires the general staged temporal executor.",
            )
        datasets = {item.dataset_id: item.table_name for item in plan.datasets}
        relationships = {
            (item.source_dataset_id, item.target_dataset_id): item for item in plan.relationships
        }
        rules: list[_DirectRule] = []
        for rule in plan.temporal_constraints:
            _, anchor_dataset, anchor_column = rule.anchor_ref.split(":", 2)
            _, target_dataset, target_column = rule.target_ref.split(":", 2)
            relationship = relationships[(anchor_dataset, target_dataset)]
            join_pairs = [pair for pair in relationship.column_pairs if pair[2] == "join_key"]
            if len(join_pairs) != 1:
                raise TemporalStageError(
                    "TEMPORAL_DIRECT_PATH_UNSUPPORTED",
                    "The direct fast path requires one join-key pair.",
                )
            parent_join, child_join, _ = join_pairs[0]
            rules.append(
                _DirectRule(
                    rule.constraint_id,
                    datasets[anchor_dataset].upper(),
                    parent_join.upper(),
                    anchor_column.upper(),
                    datasets[target_dataset].upper(),
                    child_join.upper(),
                    target_column,
                    rule.minimum_delay_ms,
                    rule.maximum_delay_ms,
                    rule.null_behavior,
                    rule.target_timestamp_semantics,
                )
            )
        self._rules_by_child: dict[str, list[_DirectRule]] = {}
        for direct_rule in rules:
            self._rules_by_child.setdefault(direct_rule.child_table, []).append(direct_rule)
        self.required_aligned_columns = {
            (rule.parent_table, rule.parent_timestamp_column) for rule in rules
        }
        self._stage = TemporalGenerationStage(job_seed=seed)
        self._cancellation = cancellation or _NeverCancelled()

    @staticmethod
    def supports(plan: GenerationPlan) -> bool:
        if plan.temporal_state.strategy == "sqlite_spill":
            return False
        relationships = {
            (item.source_dataset_id, item.target_dataset_id): item for item in plan.relationships
        }
        for rule in plan.temporal_constraints:
            if not rule.anchor_ref.startswith("field:") or not rule.target_ref.startswith("field:"):
                return False
            _, anchor_dataset, _ = rule.anchor_ref.split(":", 2)
            _, target_dataset, _ = rule.target_ref.split(":", 2)
            relationship = relationships.get((anchor_dataset, target_dataset))
            if relationship is None:
                return False
            join_pairs = [pair for pair in relationship.column_pairs if pair[2] == "join_key"]
            if len(join_pairs) != 1:
                return False
        return bool(plan.temporal_constraints)

    @property
    def collectors(self) -> dict[str, TemporalRuleCollector]:
        return self._stage.collectors

    def prepare_retained(
        self,
        table: str,
        column: str,
        values: np.ndarray,
    ) -> np.ndarray:
        """Keep required anchors as UTC integers rather than timestamp strings."""
        if (table.upper(), column.upper()) in self.required_aligned_columns:
            return _timestamps_to_ms(values)
        return values

    def process_batch(
        self,
        table: str,
        arrays: dict[str, np.ndarray],
        masks: dict[str, np.ndarray | None],
        fk_indices: dict[str, np.ndarray],
        *,
        batch_start: int,
        retained_aligned: dict[tuple[str, str], tuple[np.ndarray, np.ndarray | None]],
        retained_keep_idx: dict[tuple[str, str], np.ndarray | None],
    ) -> None:
        self._cancellation.checkpoint()
        rules = self._rules_by_child.get(table.upper())
        if not rules:
            return
        target_columns = {rule.child_timestamp_column for rule in rules}
        if len(target_columns) != 1:
            raise TemporalStageError(
                "TEMPORAL_DIRECT_PATH_UNSUPPORTED",
                "Direct fast-path rules in one table must share a target column.",
            )
        target_column = next(iter(target_columns))
        actual_target = _actual_column(arrays, target_column)
        preferred = _timestamps_to_ms(arrays[actual_target])
        preferred_valid = _valid_mask(len(preferred), masks[actual_target])
        anchors: dict[str, ResolvedAnchor] = {}
        for rule in rules:
            parent = retained_aligned.get((rule.parent_table, rule.parent_timestamp_column))
            indices = fk_indices.get(rule.child_join_column)
            if parent is None or indices is None:
                raise TemporalStageError(
                    "TEMPORAL_ANCHOR_UNAVAILABLE",
                    "A required direct parent timestamp anchor is unavailable.",
                    rule_id=rule.rule_id,
                )
            parent_values, parent_mask = parent
            keep = retained_keep_idx.get((rule.parent_table, rule.parent_join_column))
            row_indices = keep[indices] if keep is not None else indices
            anchor_values = _timestamps_to_ms(parent_values[row_indices])
            anchor_valid = _valid_mask(
                len(anchor_values), None if parent_mask is None else parent_mask[row_indices]
            )
            anchors[rule.rule_id] = ResolvedAnchor(anchor_values, anchor_valid)
        output = self._stage.process_batch(
            TemporalStagePlan(
                target_ref=f"field:{table}:{actual_target}",
                timestamp_semantics=rules[0].target_timestamp_semantics,
                rules=tuple(
                    TemporalRulePlan(
                        rule.rule_id,
                        rule.minimum_delay_ms,
                        rule.maximum_delay_ms,
                        rule.null_behavior,
                    )
                    for rule in rules
                ),
            ),
            TemporalBatch(
                logical_row_ids=batch_start + np.arange(len(preferred), dtype=np.int64),
                preferred_ms=preferred,
                preferred_valid=preferred_valid,
                anchors=anchors,
            ),
            batch_index=0,
            cancellation=self._cancellation,
        )
        arrays[actual_target] = _render_like(
            output.values_ms,
            arrays[actual_target],
            date_only=rules[0].target_timestamp_semantics == "date_midnight_utc",
        )
        masks[actual_target] = ~output.valid if not output.valid.all() else None


def _actual_column(arrays: dict[str, np.ndarray], expected: str) -> str:
    match = next((name for name in arrays if name.upper() == expected.upper()), None)
    if match is None:
        raise TemporalStageError(
            "TEMPORAL_COLUMN_UNAVAILABLE",
            "A direct temporal target column is unavailable.",
        )
    return match


def _valid_mask(size: int, null_mask: np.ndarray | None) -> np.ndarray:
    return np.ones(size, dtype=bool) if null_mask is None else ~null_mask


def _timestamps_to_ms(values: np.ndarray) -> np.ndarray:
    if np.issubdtype(values.dtype, np.integer):
        return values.astype(np.int64, copy=False)
    try:
        return values.astype("datetime64[ms]").astype(np.int64)
    except (TypeError, ValueError) as exc:
        raise TemporalStageError(
            "TEMPORAL_TIMESTAMP_INVALID",
            "A generated timestamp cannot be normalized to UTC milliseconds.",
        ) from exc


def _render_like(values_ms: np.ndarray, original: np.ndarray, *, date_only: bool) -> np.ndarray:
    del original
    stamps = values_ms.astype("datetime64[ms]")
    if date_only:
        return stamps.astype("datetime64[D]")
    return stamps
