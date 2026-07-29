"""Per-table synthesis constraints from Dataset.synthesis_config.

parse_table_constraints() validates the stored config against the dataset's
CURRENT fields and the engine's column plans — config references columns by
name, and field renames/deletes can leave dangling references, so anything
invalid is dropped with a job warning rather than failing the run.

apply_ordering_rules() enforces `lower <= higher` exactly, by swapping the
two values on out-of-order rows (np.minimum/np.maximum). The swap preserves
the union multiset of the two columns, so each column's marginal stays close
to profile when the distributions are similar; quality scoring quantifies
any drift. Datetime columns generate as ISO strings, which compare
lexicographically in chronological order, so one code path covers numeric
and datetime rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass
class OrderingRuleSpec:
    """Ordering Rule Spec."""

    lower: str  # actual column name as generated (original case)
    higher: str


@dataclass
class TableConstraints:
    """Table Constraints."""

    ordering_rules: list[OrderingRuleSpec] = field(default_factory=list)
    composite_unique_keys: list[list[str]] = field(default_factory=list)
    discriminator_column: str | None = None


# Column-plan roles that ordering rules must not touch: swapping values
# between columns breaks key semantics and by-construction uniqueness.
_ORDERING_INCOMPATIBLE_ROLES = {"pk", "fk", "json", "composite"}


def parse_table_constraints(
    ds: Any,
    plans_by_upper: dict[str, Any],
    warnings: list[str],
) -> TableConstraints:
    """Validate ds.synthesis_config against current fields + column plans.

    plans_by_upper: UPPER column name -> _ColumnPlan (role + profile).
    """
    config = getattr(ds, "synthesis_config", None) or {}
    table = ds.name
    out = TableConstraints()

    def resolve(name: str) -> Any | None:
        return plans_by_upper.get(name.upper())

    for rule in config.get("ordering_rules") or []:
        lower, higher = rule.get("lower", ""), rule.get("higher", "")
        lo_plan, hi_plan = resolve(lower), resolve(higher)
        if lo_plan is None or hi_plan is None:
            warnings.append(
                f"{table}: ordering rule {lower}<={higher} skipped "
                "(column not found — renamed or removed?)",
            )
            continue
        bad = next(
            (
                p
                for p in (lo_plan, hi_plan)
                if p.role in _ORDERING_INCOMPATIBLE_ROLES or p.profile.uniqueness is not None
            ),
            None,
        )
        if bad is not None:
            reason = (
                f"role {bad.role}" if bad.role in _ORDERING_INCOMPATIBLE_ROLES else "unique column"
            )
            warnings.append(
                f"{table}: ordering rule {lower}<={higher} skipped ({reason})",
            )
            continue
        out.ordering_rules.append(
            OrderingRuleSpec(lower=lo_plan.name, higher=hi_plan.name),
        )

    for group in config.get("composite_unique_keys") or []:
        resolved = [resolve(c) for c in group]
        if any(p is None for p in resolved):
            warnings.append(
                f"{table}: composite unique key ({', '.join(group)}) skipped (column not found)",
            )
            continue
        out.composite_unique_keys.append([p.name for p in resolved])

    disc = config.get("discriminator_column")
    if disc:
        plan = resolve(disc)
        if plan is None:
            warnings.append(
                f"{table}: discriminator column '{disc}' not found; ignored.",
            )
        else:
            out.discriminator_column = plan.name

    return out


def apply_ordering_rules(
    arrays: dict[str, np.ndarray],
    masks: dict[str, np.ndarray | None],
    rules: list[OrderingRuleSpec],
) -> int:
    """Swap out-of-order (lower, higher) pairs in place. Returns rows fixed.

    Only rows where BOTH values are non-null are touched — SQL ordering
    constraints don't apply across NULLs.
    """
    fixed = 0
    for rule in rules:
        lo = arrays.get(rule.lower)
        hi = arrays.get(rule.higher)
        if lo is None or hi is None:
            continue

        joint = np.ones(len(lo), dtype=bool)
        for mask in (masks.get(rule.lower), masks.get(rule.higher)):
            if mask is not None:
                joint &= ~mask

        out_of_order = joint & np.greater(lo, hi)
        n = int(out_of_order.sum())
        if n:
            lo_vals = lo[out_of_order]
            lo[out_of_order] = hi[out_of_order]
            hi[out_of_order] = lo_vals
            fixed += n
    return fixed
