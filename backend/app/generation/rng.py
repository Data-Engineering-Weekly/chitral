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


def derive_rng(job_seed: int, *namespace: str | int) -> np.random.Generator:
    """Return an independent Generator for the given namespace."""
    key = "|".join(str(part) for part in (job_seed, *namespace))
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))
