"""Deterministic random stream derivation.

Every random draw in the engine comes from a Generator derived from
``(job_seed, *namespace)`` via SHA-256, so:
  - the same job seed reproduces byte-identical output, and
  - batches are independent streams — generation order (or parallelism)
    cannot change the result.

Namespace conventions:
  ("col",    table, column, batch_idx)  — value sampling
  ("null",   table, column, batch_idx)  — null masks
  ("fanout", parent_table, child_table, child_column) — FK fan-out weights
  ("json",   table, column, batch_idx)  — JSON structural sampling
"""

from __future__ import annotations

import hashlib

import numpy as np
import numpy.typing as npt

UInt64Array = npt.NDArray[np.uint64]
Float64Array = npt.NDArray[np.float64]

_U64_MASK = np.uint64(0xFFFFFFFFFFFFFFFF)


def derive_rng(job_seed: int, *namespace: str | int) -> np.random.Generator:
    """Return an independent Generator for the given namespace."""
    key = "|".join(str(part) for part in (job_seed, *namespace))
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def _namespace_seed(job_seed: int, namespace: tuple[str | int, ...]) -> np.uint64:
    key = "|".join(str(part) for part in (job_seed, *namespace))
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return np.uint64(int.from_bytes(digest[:8], "little"))


def stable_uint64(
    job_seed: int,
    logical_ids: UInt64Array,
    *namespace: str | int,
) -> UInt64Array:
    """Return stateless values keyed by stable logical IDs and a namespace."""

    with np.errstate(over="ignore"):
        values = logical_ids ^ _namespace_seed(job_seed, namespace)
        z = (values + np.uint64(0x9E3779B97F4A7C15)) & _U64_MASK
        z = ((z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)) & _U64_MASK
        z = ((z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)) & _U64_MASK
        return z ^ (z >> np.uint64(31))


def stable_uniform(
    job_seed: int,
    logical_ids: UInt64Array,
    *namespace: str | int,
) -> Float64Array:
    """Return deterministic `[0, 1)` draws invariant to batch boundaries."""

    values = stable_uint64(job_seed, logical_ids, *namespace)
    return (values >> np.uint64(11)).astype(np.float64) * (1.0 / 2**53)
