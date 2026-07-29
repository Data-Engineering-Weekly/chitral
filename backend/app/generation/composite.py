"""Composite unique keys — exact, by construction.

Each member column gets a fixed value pool of size m_j. A row's tuple is
chosen by its PERMUTED global index: g' = (a*g + b) mod P with P = prod(m_j)
and gcd(a, P) == 1 — an affine bijection on [0, P), so any total_rows <= P
yields provably distinct tuples, statelessly and independent of batch order
(the engine's no-seen-set design). Mixed-radix digits of g' index the pools.

Trade-off (by design, documented to the user via a job warning): member
columns' marginals become ~uniform over their pools. Numeric/datetime pools
are quantile-spaced so their distributions stay roughly profile-shaped;
categorical top-N frequency weighting is flattened. FK members draw their
pool from the generated parent keys (referential integrity holds), replacing
the profiled fan-out shape with ~uniform.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING

import numpy as np

from app.connectors.base import ConnectorError
from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.connectors.types import is_boolean, is_datetime, is_numerical
from app.generation.column_generators import (
    DatetimeGenerator,
    StringPatternGenerator,
)
from app.generation.rng import derive_rng

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import ColumnProfile

logger = logging.getLogger(__name__)

_GRID = np.asarray(PERCENTILE_GRID)

POOL_CAP = 100_000
# Above this modulus, vectorized int64 affine arithmetic could overflow
# (a < P, g < P → a*g < P^2 must fit in int64); fall back to Python ints.
_VECTOR_SAFE_MODULUS = 2**31


class CompositeUniqueGenerator:
    """Table-level generator for one composite unique key group.

    generate(n, batch_start) returns {column: values}; FK members also
    populate last_parent_indices[column] with the sampled parent row
    indices so cross-table constraint co-match keeps working.
    """

    def __init__(
        self,
        table: str,
        group_idx: int,
        columns: list[str],
        profiles: dict[str, ColumnProfile],
        total_rows: int,
        seed: int,
        fk_parent_arrays: dict[str, np.ndarray] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        self.columns = columns
        self.last_parent_indices: dict[str, np.ndarray] = {}
        self._fk_members = set(fk_parent_arrays or {})
        warnings = warnings if warnings is not None else []

        pools: dict[str, np.ndarray] = {}
        parent_idx_pools: dict[str, np.ndarray] = {}
        capacities: dict[str, int] = {}

        for col in columns:
            profile = profiles[col]
            pool_rng = derive_rng(seed, "cuk", table, group_idx, col.upper())
            if fk_parent_arrays and col in fk_parent_arrays:
                values, parent_idx = _fk_pool(fk_parent_arrays[col], pool_rng)
                pools[col] = values
                parent_idx_pools[col] = parent_idx
                capacities[col] = len(values)  # bounded by distinct parents
            elif is_boolean(profile.data_type):
                pools[col] = np.array([True, False], dtype=object)
                capacities[col] = 2
            else:
                pools[col] = _value_pool(
                    profile,
                    _initial_size(profile),
                    pool_rng,
                )
                capacities[col] = POOL_CAP

        # Grow growable pools until prod(m_j) >= total_rows
        sizes = {col: len(pools[col]) for col in columns}
        while _product(sizes.values()) < total_rows:
            growable = [
                c
                for c in columns
                if sizes[c] < capacities[c]
                and c not in self._fk_members
                and not is_boolean(profiles[c].data_type)
            ]
            if not growable:
                raise ConnectorError(
                    f"Composite unique key ({', '.join(columns)}) on '{table}' "
                    f"cannot produce {total_rows:,} distinct tuples — the "
                    f"member value pools max out at "
                    f"{_product(sizes.values()):,} combinations. Reduce the "
                    "row target or add a higher-cardinality column to the key.",
                )
            grow = max(growable, key=lambda c: profiles[c].distinct_count)
            new_size = min(sizes[grow] * 2, capacities[grow])
            pool_rng = derive_rng(seed, "cuk", table, group_idx, grow.upper())
            pools[grow] = _value_pool(profiles[grow], new_size, pool_rng)
            if len(pools[grow]) <= sizes[grow]:
                capacities[grow] = sizes[grow]  # cannot actually grow further
                continue
            sizes[grow] = len(pools[grow])
            warnings.append(
                f"{table}: composite key ({', '.join(columns)}) pool for "
                f"'{grow}' expanded to {sizes[grow]:,} values (beyond profiled "
                "distinct count) to cover the requested rows.",
            )

        # Shuffle each pool once so digit order doesn't expose value ranking
        for col in columns:
            perm_rng = derive_rng(seed, "cuk-shuffle", table, group_idx, col.upper())
            perm = perm_rng.permutation(len(pools[col]))
            pools[col] = pools[col][perm]
            if col in parent_idx_pools:
                parent_idx_pools[col] = parent_idx_pools[col][perm]

        self._pools = pools
        self._parent_idx_pools = parent_idx_pools
        self._sizes = [len(pools[c]) for c in columns]
        self._modulus = _product(self._sizes)

        # Affine bijection parameters (a coprime to P)
        param_rng = derive_rng(seed, "cuk-affine", table, group_idx)
        self._offset = int(param_rng.integers(0, self._modulus))
        a = int(param_rng.integers(1, self._modulus))
        while math.gcd(a, self._modulus) != 1:
            a = int(param_rng.integers(1, self._modulus))
        self._multiplier = a

        self._strides = []
        stride = 1
        for size in self._sizes:
            self._strides.append(stride)
            stride *= size

        if self._modulus >= _VECTOR_SAFE_MODULUS:
            logger.warning(
                "Composite key (%s) on %s uses a modulus >= 2^31; "
                "per-row Python-int arithmetic (slower) engaged.",
                ", ".join(columns),
                table,
            )

    def generate(self, n: int, *, batch_start: int = 0) -> dict[str, np.ndarray]:
        """Generate ``generate``.

        Args:
            n: int.

        Returns:
            dict[str, np.ndarray].
        """
        g = np.arange(batch_start, batch_start + n, dtype=np.int64)
        if self._modulus < _VECTOR_SAFE_MODULUS:
            permuted = (self._multiplier * g + self._offset) % self._modulus
            digit_arrays = [
                ((permuted // stride) % size).astype(np.int64)
                for stride, size in zip(self._strides, self._sizes, strict=False)
            ]
        else:
            # Python-int slow path: exact for arbitrarily large moduli
            a, b, p = self._multiplier, self._offset, self._modulus
            permuted_list = [(a * int(gi) + b) % p for gi in g]
            digit_arrays = [
                np.array([(pi // stride) % size for pi in permuted_list], dtype=np.int64)
                for stride, size in zip(self._strides, self._sizes, strict=False)
            ]

        out: dict[str, np.ndarray] = {}
        self.last_parent_indices = {}
        for col, digits in zip(self.columns, digit_arrays, strict=False):
            out[col] = self._pools[col][digits]
            if col in self._parent_idx_pools:
                self.last_parent_indices[col] = self._parent_idx_pools[col][digits]
        return out


# ---------------------------------------------------------------------------
# Pool construction
# ---------------------------------------------------------------------------


def _product(values) -> int:
    out = 1
    for v in values:
        out *= int(v)
    return out


def _initial_size(profile: ColumnProfile) -> int:
    return max(2, min(profile.distinct_count or 2, POOL_CAP))


def _fk_pool(
    parent_keys: np.ndarray,
    pool_rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    """Deduped parent keys + the parent row index of each pool entry."""
    values, first_idx = np.unique(parent_keys, return_index=True)
    return values.astype(object), first_idx.astype(np.int64)


def _value_pool(
    profile: ColumnProfile,
    size: int,
    pool_rng: np.random.Generator,
) -> np.ndarray:
    """size distinct values shaped like the profiled column."""
    size = max(2, min(size, POOL_CAP))

    if is_numerical(profile.data_type) and profile.quantiles:
        q = np.asarray(profile.quantiles, dtype=np.float64)
        values = np.interp((np.arange(size) + 0.5) / size, _GRID, q)
        if profile.is_integer:
            ints = np.unique(np.rint(values).astype(np.int64))
            return _extend_ints(ints, size).astype(object)
        return _dedupe_floats(values, size).astype(object)

    if is_datetime(profile.data_type) and profile.quantiles:
        from app.connectors.types import base_type

        q = np.asarray(profile.quantiles, dtype=np.float64)
        # Dedupe at OUTPUT precision: DATE columns render whole days, so
        # distinct epoch-seconds can collapse to identical date strings —
        # which would silently break tuple distinctness.
        unit = 86_400 if base_type(profile.data_type) == "DATE" else 1
        ticks = np.unique(
            np.rint(
                np.interp((np.arange(size) + 0.5) / size, _GRID, q) / unit,
            ).astype(np.int64),
        )
        ticks = _extend_ints(ticks, size)
        formatter = DatetimeGenerator(profile.quantiles, profile.data_type)
        return formatter._format((ticks * unit).astype(np.float64))

    # Strings: profiled categories first, pattern-shaped tail with a
    # counter suffix guaranteeing distinctness.
    values: list = list(dict.fromkeys(profile.top_categories))[:size]
    if len(values) < size:
        pattern = StringPatternGenerator(
            profile.pattern_class,
            profile.min_length,
            profile.max_length,
            profile.avg_length,
        )
        needed = size - len(values)
        prefixes = pattern.generate(needed, rng=pool_rng)
        existing = set(values)
        for i, prefix in enumerate(prefixes):
            candidate = prefix if prefix not in existing else f"{prefix}-{i}"
            while candidate in existing:
                candidate = f"{candidate}x"
            values.append(candidate)
            existing.add(candidate)
    return np.array(values, dtype=object)


def _extend_ints(values: np.ndarray, size: int) -> np.ndarray:
    """Pad a deduped int array up to size with values beyond the max."""
    if len(values) >= size:
        return values[:size]
    start = int(values.max()) + 1 if len(values) else 1
    extra = np.arange(start, start + (size - len(values)), dtype=np.int64)
    return np.concatenate([values, extra])


def _dedupe_floats(values: np.ndarray, size: int) -> np.ndarray:
    unique = np.unique(values)
    if len(unique) >= size:
        return unique[:size]
    # flat quantile regions collapsed — spread duplicates past the max
    span = max(float(unique.max() - unique.min()), 1.0)
    step = span / max(size, 1) / 1000.0
    extra = unique.max() + step * np.arange(1, size - len(unique) + 1)
    return np.concatenate([unique, extra])
