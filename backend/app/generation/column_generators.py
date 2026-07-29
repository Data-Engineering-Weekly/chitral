"""Per-column value generators driven by ColumnProfile statistics.

Contract: ``generate(n, rng=..., batch_start=...) -> np.ndarray`` returns n
non-null values. Null injection is centralized in the engine (one "null"
rng stream per column), so generators never produce missing values.

``batch_start`` is the global row index of the batch's first row; most
generators ignore it, but unique-by-construction variants use it to
guarantee cross-batch distinctness without any shared state.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import numpy as np

from app.connectors.snowflake.profiler import PERCENTILE_GRID
from app.connectors.types import base_type

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import ColumnProfile

logger = logging.getLogger(__name__)

_GRID = np.asarray(PERCENTILE_GRID)

_ALNUM = np.array(list("abcdefghijklmnopqrstuvwxyz0123456789"))
_DIGITS = np.array(list("0123456789"))
_HEX = np.array(list("0123456789abcdef"))


class ColumnGenerator:
    """Base interface; subclasses override generate()."""

    def generate(
        self,
        n: int,
        *,
        rng: np.random.Generator,
        batch_start: int = 0,
    ) -> np.ndarray:
        """Generate ``generate``.

        Args:
            n: int.

        Returns:
            np.ndarray.
        """
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Numeric / datetime / boolean
# ---------------------------------------------------------------------------


class NumericQuantileGenerator(ColumnGenerator):
    """Inverse-CDF sampling over the profiled quantile sketch."""

    def __init__(self, quantiles: list[float], is_integer: bool) -> None:
        self._quantiles = np.asarray(quantiles, dtype=np.float64)
        self._is_integer = is_integer

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        values = np.interp(rng.random(n), _GRID, self._quantiles)
        if self._is_integer:
            return np.rint(values).astype(np.int64)
        return values


class GaussianFallbackGenerator(ColumnGenerator):
    """Normal(mean, std) clipped to [min, max] — used when a profile has
    moments but no quantile sketch (e.g. a minimal external provider)."""

    def __init__(
        self,
        mean: float,
        stddev: float | None,
        min_value: float,
        max_value: float,
        is_integer: bool,
    ) -> None:
        self._mean = mean
        self._stddev = stddev if stddev else max((max_value - min_value) / 6, 1e-9)
        self._min = min_value
        self._max = max_value
        self._is_integer = is_integer

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        values = np.clip(
            rng.normal(self._mean, self._stddev, n),
            self._min,
            self._max,
        )
        if self._is_integer:
            return np.rint(values).astype(np.int64)
        return values


class DatetimeGenerator(ColumnGenerator):
    """Inverse-CDF over epoch-second quantiles, formatted as strings."""

    def __init__(self, epoch_quantiles: list[float], lb_type: str) -> None:
        self._quantiles = np.asarray(epoch_quantiles, dtype=np.float64)
        self._date_only = base_type(lb_type) == "DATE"

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        return self._format(np.interp(rng.random(n), _GRID, self._quantiles))

    def _format(self, epochs: np.ndarray) -> np.ndarray:
        stamps = epochs.astype(np.int64).astype("datetime64[s]")
        if self._date_only:
            return np.datetime_as_string(stamps.astype("datetime64[D]")).astype(object)
        return np.char.replace(
            np.datetime_as_string(stamps, unit="s"),
            "T",
            " ",
        ).astype(object)


class BooleanGenerator(ColumnGenerator):
    """Boolean Generator. Extends ColumnGenerator."""

    def __init__(self, true_rate: float) -> None:
        self._true_rate = true_rate

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        return rng.random(n) < self._true_rate


class ConstantGenerator(ColumnGenerator):
    """Constant Generator. Extends ColumnGenerator."""

    def __init__(self, value) -> None:
        self._value = value

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        out = np.empty(n, dtype=object)
        out[:] = self._value
        return out


# ---------------------------------------------------------------------------
# Strings
# ---------------------------------------------------------------------------


def _random_strings(
    rng: np.random.Generator,
    n: int,
    lengths: np.ndarray,
    alphabet: np.ndarray,
) -> np.ndarray:
    """n strings with the given per-row lengths from the alphabet."""
    max_len = int(lengths.max()) if n else 0
    if max_len == 0:
        return np.full(n, "", dtype=object)
    chars = alphabet[rng.integers(0, len(alphabet), size=(n, max_len))]
    out = np.empty(n, dtype=object)
    for i in range(n):
        out[i] = "".join(chars[i, : lengths[i]])
    return out


class StringPatternGenerator(ColumnGenerator):
    """Strings matching the profiled pattern class and length distribution."""

    def __init__(
        self,
        pattern_class: str | None,
        min_length: int | None,
        max_length: int | None,
        avg_length: float | None,
    ) -> None:
        self._pattern = pattern_class
        self._min = max(int(min_length or 1), 1)
        self._max = max(int(max_length or 12), self._min)
        self._avg = float(avg_length or (self._min + self._max) / 2)

    def _lengths(self, n: int, rng: np.random.Generator) -> np.ndarray:
        spread = max((self._max - self._min) / 4, 0.5)
        lengths = np.rint(rng.normal(self._avg, spread, n))
        return np.clip(lengths, self._min, self._max).astype(np.int64)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        if self._pattern == "uuid":
            return self._uuids(n, rng)
        if self._pattern == "email":
            local = _random_strings(rng, n, self._lengths(n, rng).clip(3, 12), _ALNUM)
            domains = np.array(
                ["example.com", "example.org", "synth.dev", "mail.test"],
                dtype=object,
            )[rng.integers(0, 4, n)]
            return np.char.add(np.char.add(local.astype(str), "@"), domains.astype(str)).astype(
                object
            )
        if self._pattern == "digits":
            return _random_strings(rng, n, self._lengths(n, rng), _DIGITS)
        if self._pattern == "hex":
            return _random_strings(rng, n, self._lengths(n, rng), _HEX)
        return _random_strings(rng, n, self._lengths(n, rng), _ALNUM)

    @staticmethod
    def _uuids(n: int, rng: np.random.Generator) -> np.ndarray:
        chars = _HEX[rng.integers(0, 16, size=(n, 32))]
        out = np.empty(n, dtype=object)
        for i in range(n):
            s = "".join(chars[i])
            out[i] = f"{s[:8]}-{s[8:12]}-{s[12:16]}-{s[16:20]}-{s[20:32]}"
        return out


class CategoricalGenerator(ColumnGenerator):
    """Weighted sampling over profiled categories, with a synthesized
    tail pool absorbing the residual probability mass.

    The tail pool is built once in __init__ from the provided rng (callers
    pass a batch-independent stream) so every batch samples from the same
    tail values.
    """

    _MAX_TAIL_POOL = 10_000

    def __init__(
        self,
        top_values: list,
        top_freqs: list[float],
        distinct_count: int,
        tail_generator: ColumnGenerator | None,
        pool_rng: np.random.Generator,
    ) -> None:
        values = list(top_values)
        freqs = np.asarray(top_freqs, dtype=np.float64).clip(min=0)
        tail_mass = max(0.0, 1.0 - float(freqs.sum()))
        tail_size = min(
            max(distinct_count - len(values), 0),
            self._MAX_TAIL_POOL,
        )

        if tail_mass > 1e-9 and tail_size > 0 and tail_generator is not None:
            tail_pool = tail_generator.generate(tail_size, rng=pool_rng)
            per_tail = tail_mass / tail_size
            values = values + list(tail_pool)
            freqs = np.concatenate([freqs, np.full(tail_size, per_tail)])

        total = freqs.sum()
        self._values = np.asarray(values, dtype=object)
        self._probs = (
            freqs / total if total > 0 else np.full(len(values), 1.0 / max(len(values), 1))
        )
        self._cum = np.cumsum(self._probs)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        idx = np.searchsorted(self._cum, rng.random(n), side="right")
        return self._values[np.clip(idx, 0, len(self._values) - 1)]


class KnownValuePoolGenerator(ColumnGenerator):
    """Sample from a known set of real values (categorical residual mass).

    Used when a free-text column has no pattern_class: residual probability
    must stay inside the profiled value vocabulary, never alphanumeric noise.
    """

    def __init__(self, values: list) -> None:
        pool = list(dict.fromkeys(values))
        self._values = np.asarray(pool if pool else [""], dtype=object)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        return self._values[rng.integers(0, len(self._values), n)]


# ---------------------------------------------------------------------------
# Unique (non-PK) variants — collision-free BY CONSTRUCTION
# ---------------------------------------------------------------------------


class StratifiedUniqueNumericGenerator(ColumnGenerator):
    """Distinct continuous values that preserve the profiled distribution.

    Instead of n random CDF probabilities, each global row index gets a
    stratified probability ``(global_idx + jitter) / total_rows`` — evenly
    spaced points (with sub-stratum jitter) through the inverse CDF stay
    distribution-shaped while remaining strictly increasing, so values are
    distinct across all batches without tracking state.
    """

    def __init__(self, quantiles: list[float], total_rows: int) -> None:
        self._quantiles = np.asarray(quantiles, dtype=np.float64)
        self._total = max(total_rows, 1)

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        idx = batch_start + np.arange(n, dtype=np.float64)
        probs = (idx + rng.random(n) * 0.999) / self._total
        return np.interp(np.clip(probs, 0.0, 1.0), _GRID, self._quantiles)


class SmallUniquePoolGenerator(ColumnGenerator):
    """Unique column whose ENTIRE value set was profiled (small dimension
    columns, e.g. 8 channel names): emit a seeded permutation of the real
    values, falling back to counter-suffixed extras past the pool size.
    Keeps tiny lookup tables realistic instead of alnum noise."""

    def __init__(self, values: list, pool_rng: np.random.Generator) -> None:
        pool = np.asarray(list(dict.fromkeys(values)), dtype=object)
        self._pool = pool[pool_rng.permutation(len(pool))]

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        idx = batch_start + np.arange(n)
        out = np.empty(n, dtype=object)
        in_pool = idx < len(self._pool)
        out[in_pool] = self._pool[idx[in_pool]]
        for i in np.nonzero(~in_pool)[0]:
            out[i] = f"{self._pool[idx[i] % len(self._pool)]}-{idx[i]}"
        return out


class CounterSuffixUniqueStringGenerator(ColumnGenerator):
    """Pattern-shaped strings made unique by a global-index suffix."""

    def __init__(self, inner: StringPatternGenerator, pattern_class: str | None) -> None:
        self._inner = inner
        self._pattern = pattern_class

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        counters = batch_start + np.arange(n)
        if self._pattern == "email":
            return np.array(
                [f"user{c}@synth.example" for c in counters],
                dtype=object,
            )
        if self._pattern == "digits":
            width = max(self._inner._max, len(str(batch_start + n)))
            return np.array(
                [str(c).zfill(width) for c in counters],
                dtype=object,
            )
        base = self._inner.generate(n, rng=rng, batch_start=batch_start)
        return np.array(
            [f"{v}-{c}" for v, c in zip(base, counters, strict=False)],
            dtype=object,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def build_value_generator(
    profile: ColumnProfile,
    pool_rng: np.random.Generator,
    target_rows: int | None = None,
) -> ColumnGenerator:
    """Generator for a regular (non-PK, non-FK) column from its profile.

    pool_rng seeds any batch-independent precomputation (categorical tail
    pools) — pass a stream namespaced to (table, column) but NOT batch.
    target_rows is the ACTUAL generation row count — unique-by-construction
    generators stratify over it, not the profiled count, so scaled-up runs
    (target > profiled rows) stay collision-free.
    """
    from app.connectors.types import is_boolean, is_datetime, is_numerical

    lb_type = profile.data_type
    stratify_rows = max(profile.total_rows, target_rows or 0)

    if profile.distinct_count <= 1 and profile.top_categories:
        return ConstantGenerator(profile.top_categories[0])

    if is_boolean(lb_type):
        return BooleanGenerator(
            profile.true_rate if profile.true_rate is not None else 0.5,
        )

    if is_numerical(lb_type):
        gen = _numeric_generator(profile)
        if profile.uniqueness and profile.quantiles and not profile.is_integer:
            return StratifiedUniqueNumericGenerator(
                profile.quantiles,
                stratify_rows,
            )
        return gen

    if is_datetime(lb_type):
        if profile.quantiles:
            if profile.uniqueness:
                # stratified epochs, formatted like the plain generator
                inner = DatetimeGenerator(profile.quantiles, lb_type)
                strat = StratifiedUniqueNumericGenerator(
                    profile.quantiles,
                    stratify_rows,
                )
                return _ComposedDatetime(strat, inner)
            return DatetimeGenerator(profile.quantiles, lb_type)
        return ConstantGenerator(profile.min_datetime)

    # Strings (and JSON columns without a discovered schema)
    pattern_gen = StringPatternGenerator(
        profile.pattern_class,
        profile.min_length,
        profile.max_length,
        profile.avg_length,
    )
    if profile.uniqueness:
        # Small dimension column whose full value set was profiled →
        # permute the real values instead of synthesizing noise.
        if profile.top_categories and len(profile.top_categories) >= profile.distinct_count:
            return SmallUniquePoolGenerator(profile.top_categories, pool_rng)
        return CounterSuffixUniqueStringGenerator(pattern_gen, profile.pattern_class)
    if profile.top_categories:
        # Free-text categoricals (no uuid/email/digits/hex): any residual
        # mass stays inside the profiled value set. Pattern-classified
        # columns keep pattern-shaped tails (emails, digit codes, …).
        if profile.pattern_class is None:
            tail_generator: ColumnGenerator | None = KnownValuePoolGenerator(
                profile.top_categories,
            )
        else:
            tail_generator = pattern_gen
        return CategoricalGenerator(
            top_values=profile.top_categories,
            top_freqs=profile.top_category_freqs,
            distinct_count=profile.distinct_count,
            tail_generator=tail_generator,
            pool_rng=pool_rng,
        )
    return pattern_gen


class _ComposedDatetime(ColumnGenerator):
    """Stratified-unique epochs rendered through DatetimeGenerator's formatter."""

    def __init__(
        self,
        strat: StratifiedUniqueNumericGenerator,
        formatter: DatetimeGenerator,
    ) -> None:
        self._strat = strat
        self._formatter = formatter

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        epochs = self._strat.generate(n, rng=rng, batch_start=batch_start)
        return self._formatter._format(epochs)


def _numeric_generator(profile: ColumnProfile) -> ColumnGenerator:
    if profile.quantiles:
        return NumericQuantileGenerator(profile.quantiles, profile.is_integer)
    if profile.mean_value is not None and profile.min_value is not None:
        return GaussianFallbackGenerator(
            profile.mean_value,
            profile.stddev_value,
            profile.min_value,
            profile.max_value,
            profile.is_integer,
        )
    return ConstantGenerator(0)
