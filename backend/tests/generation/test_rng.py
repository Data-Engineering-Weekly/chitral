"""Determinism and stream-independence of derive_rng."""

from __future__ import annotations

import numpy as np

from app.generation.rng import derive_rng


def test_same_namespace_same_stream():
    a = derive_rng(42, "col", "T", "C", 0).random(100)
    b = derive_rng(42, "col", "T", "C", 0).random(100)
    np.testing.assert_array_equal(a, b)


def test_different_seed_different_stream():
    a = derive_rng(42, "col", "T", "C", 0).random(100)
    b = derive_rng(43, "col", "T", "C", 0).random(100)
    assert not np.array_equal(a, b)


def test_different_namespace_different_stream():
    a = derive_rng(42, "col", "T", "C", 0).random(100)
    b = derive_rng(42, "col", "T", "C", 1).random(100)
    c = derive_rng(42, "null", "T", "C", 0).random(100)
    assert not np.array_equal(a, b)
    assert not np.array_equal(a, c)


def test_batch_order_independence():
    """Batch 5's stream doesn't depend on whether batch 4 was drawn first."""
    early = derive_rng(7, "col", "T", "C", 5).random(10)
    _ = derive_rng(7, "col", "T", "C", 4).random(10_000)
    late = derive_rng(7, "col", "T", "C", 5).random(10)
    np.testing.assert_array_equal(early, late)
