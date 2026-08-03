"""Primary-key and foreign-key generators.

PK generators are unique BY CONSTRUCTION — never by tracking seen values,
which would break independent (parallelizable) batches.

ForeignKeyGenerator reproduces the profiled fan-out *shape*: per-parent
weights are drawn once from the fan-out quantile sketch (or the exact
fan-out histogram when available), a profiled fraction of parents is made
childless, and children then sample parents proportionally to weight.
Referential integrity is guaranteed because children only ever sample
from generated parent keys.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.generation.column_generators import (
    ColumnGenerator,
    StringPatternGenerator,
)

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import ColumnProfile, RelationshipProfile

_GRID = np.asarray(PERCENTILE_GRID)


# ---------------------------------------------------------------------------
# Primary keys
# ---------------------------------------------------------------------------


class SequentialPkGenerator(ColumnGenerator):
    """start + global row index — unique across batches with no state."""

    def __init__(self, start: int) -> None:
        self._start = int(start)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        return self._start + batch_start + np.arange(n, dtype=np.int64)


class UuidPkGenerator(ColumnGenerator):
    """Random UUIDv4-shaped hex. 128 random bits — collision probability is
    negligible at any realistic scale, and each batch's rng stream is
    independent so batches stay parallelizable."""

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        return StringPatternGenerator._uuids(n, rng)


class PatternPkGenerator(ColumnGenerator):
    """String PK shaped like the profiled pattern, unique via global index.

    e.g. profiled 12-char alnum codes → "k3f0a-1048576"-style values whose
    suffix guarantees uniqueness while the prefix keeps the look.
    """

    def __init__(self, profile: ColumnProfile) -> None:
        self._pattern = StringPatternGenerator(
            profile.pattern_class,
            profile.min_length,
            profile.max_length,
            profile.avg_length,
        )
        self._pattern_class = profile.pattern_class

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        counters = batch_start + np.arange(n)
        if self._pattern_class == "digits":
            width = max(self._pattern._max, len(str(batch_start + n)))
            return np.array([str(c).zfill(width) for c in counters], dtype=object)
        prefixes = self._pattern.generate(n, rng=rng, batch_start=batch_start)
        return np.array(
            [f"{p}-{c}" for p, c in zip(prefixes, counters, strict=False)],
            dtype=object,
        )


def build_pk_generator(profile: ColumnProfile) -> ColumnGenerator:
    """Build build pk generator.

    Args:
        profile: 'ColumnProfile'.

    Returns:
        ColumnGenerator.
    """
    if profile.pk_strategy == "sequential":
        return SequentialPkGenerator(
            profile.min_value if profile.min_value is not None else 1,
        )
    if profile.pk_strategy == "uuid":
        return UuidPkGenerator()
    if profile.is_integer:
        return SequentialPkGenerator(
            profile.min_value if profile.min_value is not None else 1,
        )
    return PatternPkGenerator(profile)


# ---------------------------------------------------------------------------
# Foreign keys
# ---------------------------------------------------------------------------


def _fanout_weights(
    rel_profile: RelationshipProfile | None,
    uniforms: np.ndarray,
) -> np.ndarray:
    """Map per-parent uniform draws to fan-out weights."""
    n = len(uniforms)
    if rel_profile is None:
        return np.ones(n, dtype=np.float64)
    if rel_profile.fanout_counts:
        counts = np.asarray(rel_profile.fanout_counts, dtype=np.float64)
        # Rank-based quantile levels: with few synthetic parents, raw
        # uniforms rarely reach the tail of the empirical histogram.
        # Assign each parent the count at its rank quantile so the heaviest
        # real fan-out value maps to the highest-uniform parent.
        ranks = np.argsort(np.argsort(uniforms))
        q_levels = (ranks + 0.5) / n
        return np.quantile(counts, q_levels, method="linear")
    if rel_profile.fanout_quantiles:
        return np.interp(
            uniforms,
            _GRID,
            np.asarray(rel_profile.fanout_quantiles, dtype=np.float64),
        )
    return np.ones(n, dtype=np.float64)


class ForeignKeyGenerator(ColumnGenerator):
    """Sample parent keys honoring the profiled fan-out distribution.

    ``generate`` returns parent *keys*; ``last_indices`` exposes the parent
    row indices of the most recent batch so the engine can copy constraint
    columns (cross-table co-match) from the exact sampled parent rows.
    """

    def __init__(
        self,
        parent_keys: np.ndarray,
        rel_profile: RelationshipProfile | None,
        fanout_rng: np.random.Generator,
        hotness_uniforms: np.ndarray | None = None,
    ) -> None:
        """hotness_uniforms: optional shared per-parent uniform draws
        (correlated fan-out). When provided, every relationship using the
        same vector maps the SAME ranks through its own fan-out sketch —
        a hot parent is hot in every opted-in child table. When None,
        draws come from fanout_rng exactly as before (seed-stable)."""
        self._parent_keys = parent_keys
        self.last_indices: np.ndarray | None = None

        n_parents = len(parent_keys)
        if n_parents == 0:
            self._cum = np.array([1.0])
            return

        if rel_profile is not None and (rel_profile.fanout_counts or rel_profile.fanout_quantiles):
            uniforms = (
                hotness_uniforms if hotness_uniforms is not None else fanout_rng.random(n_parents)
            )
            weights = _fanout_weights(rel_profile, uniforms)
            childless = 1.0 - rel_profile.parents_with_children_ratio
            if childless > 0:
                n_childless = round(childless * n_parents)
                if n_childless >= n_parents:
                    n_childless = n_parents - 1
                if n_childless > 0:
                    idx = fanout_rng.choice(n_parents, size=n_childless, replace=False)
                    weights[idx] = 0.0
        else:
            weights = np.ones(n_parents)

        total = weights.sum()
        if total <= 0:
            weights = np.ones(n_parents)
            total = float(n_parents)
        self._cum = np.cumsum(weights / total)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        if len(self._parent_keys) == 0:
            self.last_indices = np.zeros(n, dtype=np.int64)
            return np.full(n, None, dtype=object)
        idx = np.searchsorted(self._cum, rng.random(n), side="right")
        idx = np.clip(idx, 0, len(self._parent_keys) - 1)
        self.last_indices = idx
        return self._parent_keys[idx]
