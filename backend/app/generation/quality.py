"""Quality evaluation: compare generated statistics against the profile.

A StatsCollector per column accumulates running statistics as batches are
generated (no second pass over the data). evaluate() then scores 0-100 by
comparing collected stats to the source ColumnProfile:

  - numeric/datetime: mean absolute quantile error, normalized by the
    profiled IQR
  - categorical: total-variation distance over top-N frequencies
  - boolean: |true_rate delta|
  - all columns: |null_rate delta|
  - PK / unique columns: generated distinct count must equal the non-null
    count — a violation is a hard failure (column scores 0)
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import numpy as np

from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.connectors.types import is_boolean, is_datetime, is_numerical

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import ColumnProfile

_GRID = np.asarray(PERCENTILE_GRID)

_RESERVOIR_CAP = 50_000
_COUNTER_CAP = 1_000
_UNIQUE_TRACK_CAP = 2_000_000


class StatsCollector:
    """Running statistics for one generated column.

    role: "value" | "pk" | "fk" | "json" — key columns are scored on their
    contract (uniqueness / integrity-by-construction), not on distribution,
    because scaled-up runs legitimately extend key ranges past the profile.
    """

    def __init__(
        self,
        column_name: str,
        track_unique: bool = False,
        role: str = "value",
    ) -> None:
        self.column_name = column_name
        self.role = role
        self.count = 0
        self.null_count = 0
        self._reservoir: np.ndarray | None = None
        self._seen = 0  # non-null numeric values offered to the reservoir
        self._counter: Counter = Counter()
        self._counter_open = True
        self._track_unique = track_unique
        self._unique_set: set | None = set() if track_unique else None
        self.unique_violated = False
        self._true_count = 0
        self._bool_count = 0

    def observe(self, values: np.ndarray, null_mask: np.ndarray | None) -> None:
        """Handle ``observe``.

        Args:
            values: np.ndarray.
            null_mask: np.ndarray | None.

        Returns:
            None.
        """
        n = len(values)
        self.count += n
        if null_mask is not None and null_mask.any():
            self.null_count += int(null_mask.sum())
            non_null = values[~null_mask]
        else:
            non_null = values

        if len(non_null) == 0:
            return

        if non_null.dtype == np.bool_:
            self._true_count += int(non_null.sum())
            self._bool_count += len(non_null)
        elif np.issubdtype(non_null.dtype, np.datetime64):
            epochs = non_null.astype("datetime64[ms]").astype(np.int64) / 1_000.0
            self._observe_numeric(epochs)
        elif np.issubdtype(non_null.dtype, np.number):
            self._observe_numeric(non_null.astype(np.float64))
        else:
            if self._counter_open:
                self._counter.update(non_null.tolist())
                if len(self._counter) > _COUNTER_CAP:
                    self._counter_open = False

        if self._unique_set is not None:
            self._unique_set.update(non_null.tolist())
            if len(self._unique_set) < (self.count - self.null_count):
                self.unique_violated = True
            if len(self._unique_set) > _UNIQUE_TRACK_CAP:
                # beyond the cap rely on by-construction guarantees
                self._unique_set = None

    def _observe_numeric(self, values: np.ndarray) -> None:
        if self._reservoir is None:
            self._reservoir = values[:_RESERVOIR_CAP].copy()
            self._seen = len(values)
            return
        self._seen += len(values)
        space = _RESERVOIR_CAP - len(self._reservoir)
        if space > 0:
            self._reservoir = np.concatenate([self._reservoir, values[:space]])
            values = values[space:]
        if len(values):
            # simple reservoir replacement, deterministic via value-derived idx
            replace_n = min(len(values), _RESERVOIR_CAP // 10)
            idx = np.arange(replace_n) * (len(self._reservoir) // max(replace_n, 1))
            self._reservoir[idx % len(self._reservoir)] = values[:replace_n]

    # -- accessors -----------------------------------------------------

    @property
    def null_rate(self) -> float:
        """Handle null rate.

        Returns:
            float.
        """
        return self.null_count / self.count if self.count else 0.0

    @property
    def true_rate(self) -> float | None:
        """Handle true rate.

        Returns:
            float | None.
        """
        return self._true_count / self._bool_count if self._bool_count else None

    def quantiles(self) -> np.ndarray | None:
        """Handle ``quantiles``.

        Returns:
            np.ndarray | None.
        """
        if self._reservoir is None or len(self._reservoir) == 0:
            return None
        return np.quantile(self._reservoir, _GRID)

    def category_freqs(self) -> dict | None:
        """Handle category freqs.

        Returns:
            dict | None.
        """
        if not self._counter:
            return None
        total = sum(self._counter.values())
        return {k: v / total for k, v in self._counter.items()}


class TupleUniqueCollector:
    """Verifies composite-key tuple distinctness on generated batches.

    Tracks exact tuples up to a cap; beyond it the by-construction guarantee
    (affine bijection over the pool product) is relied upon and the collector
    reports verified_by_construction.
    """

    def __init__(self, table: str, columns: list[str], cap: int = _UNIQUE_TRACK_CAP) -> None:
        self.key = f"{table}: unique({', '.join(columns)})"
        self._cap = cap
        self._seen: set | None = set()
        self.duplicates = 0
        self.verified_by_construction = False

    def observe(self, column_arrays: list[np.ndarray]) -> None:
        """Handle ``observe``.

        Args:
            column_arrays: list[np.ndarray].

        Returns:
            None.
        """
        if self._seen is None:
            return
        for tup in zip(*column_arrays, strict=False):
            if tup in self._seen:
                self.duplicates += 1
            else:
                self._seen.add(tup)
        if len(self._seen) > self._cap:
            self._seen = None
            self.verified_by_construction = True


class PairOrderCollector:
    """Re-verifies an ordering rule (lower <= higher) on generated batches.

    The engine enforces the rule by construction; this collector is the
    independent check — any violation is a hard quality failure.
    """

    def __init__(self, table: str, lower: str, higher: str) -> None:
        self.key = f"{table}: {lower} <= {higher}"
        self.violations = 0

    def observe(
        self,
        lower_values: np.ndarray,
        higher_values: np.ndarray,
        joint_mask: np.ndarray,
    ) -> None:
        """joint_mask: True where both values are non-null."""
        self.violations += int(
            (joint_mask & np.greater(lower_values, higher_values)).sum(),
        )


def evaluate(
    profiles_by_column: dict[str, ColumnProfile],
    collectors: dict[str, StatsCollector],
    pair_collectors: list[PairOrderCollector] | None = None,
    tuple_collectors: list[TupleUniqueCollector] | None = None,
) -> tuple[float, list[str]]:
    """Score 0-100 with per-column warnings for anything under 80."""
    scores: list[float] = []
    warnings: list[str] = []
    hard_violation = False

    for pc in pair_collectors or []:
        if pc.violations:
            warnings.append(
                f"{pc.key}: {pc.violations} ordering violation(s) in generated data",
            )
            scores.append(0.0)
            hard_violation = True

    for tc in tuple_collectors or []:
        if tc.duplicates:
            warnings.append(
                f"{tc.key}: {tc.duplicates} duplicate tuple(s) in generated data",
            )
            scores.append(0.0)
            hard_violation = True

    for key, collector in collectors.items():
        profile = profiles_by_column.get(key)
        if profile is None or collector.count == 0:
            continue

        # (score, weight) — distribution fidelity dominates null-rate fidelity
        col_scores: list[tuple[float, float]] = []

        if collector.unique_violated:
            warnings.append(f"{key}: uniqueness violated in generated data")
            scores.append(0.0)
            hard_violation = True
            continue

        if collector.role in ("pk", "fk", "composite"):
            # keys: uniqueness/integrity hold by construction (and the PK /
            # tuple checks above); composite members' marginal drift is by
            # design — distribution comparison does not apply
            scores.append(100.0)
            continue

        col_scores.append(
            (
                max(0.0, 1.0 - abs(collector.null_rate - profile.null_rate) * 5),
                1.0,
            )
        )

        if is_boolean(profile.data_type):
            gen_rate = collector.true_rate
            if gen_rate is not None and profile.true_rate is not None:
                col_scores.append(
                    (
                        max(0.0, 1.0 - abs(gen_rate - profile.true_rate) * 2),
                        3.0,
                    )
                )
        elif (
            is_numerical(profile.data_type) or is_datetime(profile.data_type)
        ) and profile.quantiles:
            gen_q = collector.quantiles()
            if gen_q is not None:
                prof_q = np.asarray(profile.quantiles, dtype=np.float64)
                iqr = prof_q[15] - prof_q[5]  # p75 - p25 on the 21-point grid
                norm = max(iqr, abs(prof_q[-1] - prof_q[0]) * 0.1, 1e-9)
                mae = float(np.mean(np.abs(gen_q - prof_q)))
                col_scores.append((max(0.0, 1.0 - mae / norm), 3.0))
        elif profile.top_categories:
            gen_freqs = collector.category_freqs()
            if gen_freqs is not None:
                tv = 0.5 * sum(
                    abs(gen_freqs.get(cat, 0.0) - freq)
                    for cat, freq in zip(
                        profile.top_categories,
                        profile.top_category_freqs,
                        strict=False,
                    )
                )
                col_scores.append((max(0.0, 1.0 - tv), 3.0))

        if col_scores:
            total_w = sum(w for _, w in col_scores)
            col_score = 100.0 * sum(s * w for s, w in col_scores) / total_w
            scores.append(col_score)
            if col_score < 80.0:
                warnings.append(f"{key}: fidelity score {col_score:.0f}/100")

    overall = float(np.mean(scores)) if scores else 100.0
    # A violated hard constraint (uniqueness, ordering, composite tuples)
    # must not be averaged away by many healthy columns — cap the score so
    # the failure is unmistakable in the UI.
    if hard_violation:
        overall = min(overall, 25.0)
    return overall, warnings
