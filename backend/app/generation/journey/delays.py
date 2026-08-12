"""Stateless bounded transition delay samplers."""

from __future__ import annotations

import numpy as np

from app.generation.journey.types import Int64Array, UInt64Array
from app.generation.rng import stable_uniform
from app.generation.specs.compiler import CompiledDelayDistribution


def sample_transition_delays(
    plan: CompiledDelayDistribution,
    logical_ids: UInt64Array,
    *,
    job_seed: int,
    spec_hash: str,
    transition_id: str,
) -> Int64Array:
    """Sample a delay within the compiler-proven inclusive feasible interval."""

    size = len(logical_ids)
    minimum = plan.minimum_delay_ms
    maximum = plan.maximum_delay_ms
    if plan.distribution_type == "constant":
        assert plan.constant_ms is not None
        values = np.full(size, plan.constant_ms, dtype=np.int64)
    else:
        unit = stable_uniform(
            job_seed,
            logical_ids,
            "journey",
            spec_hash,
            "delay",
            transition_id,
            0,
        )
        if plan.distribution_type == "uniform":
            values = minimum + np.floor(unit * (maximum - minimum + 1)).astype(np.int64)
        elif plan.distribution_type == "empirical_quantiles":
            quantiles = np.asarray([point[0] for point in plan.empirical_quantiles])
            delays = np.asarray([point[1] for point in plan.empirical_quantiles])
            values = np.rint(np.interp(unit, quantiles, delays)).astype(np.int64)
        else:
            assert plan.lognormal_mu is not None and plan.lognormal_sigma is not None
            second = stable_uniform(
                job_seed,
                logical_ids,
                "journey",
                spec_hash,
                "delay",
                transition_id,
                1,
            )
            safe_unit = np.maximum(unit, np.finfo(np.float64).tiny)
            normal = np.sqrt(-2.0 * np.log(safe_unit)) * np.cos(2.0 * np.pi * second)
            exponent = plan.lognormal_mu + plan.lognormal_sigma * normal
            safe_lower = np.log(max(minimum, 1))
            safe_upper = np.log(max(maximum, 1))
            values = np.rint(np.exp(np.clip(exponent, safe_lower, safe_upper))).astype(np.int64)
    return np.clip(values, minimum, maximum).astype(np.int64, copy=False)


def grouped_cumulative_delays(delays: Int64Array, ordinals: Int64Array) -> Int64Array:
    """Convert per-repeat gaps to cumulative self-transition delays."""

    if not len(delays):
        return delays.copy()
    starts = np.flatnonzero(ordinals == 0)
    cumulative = np.cumsum(delays, dtype=np.int64)
    prior = np.zeros(len(starts), dtype=np.int64)
    nonzero = starts > 0
    prior[nonzero] = cumulative[starts[nonzero] - 1]
    return cumulative - np.repeat(prior, np.diff(np.append(starts, len(delays))))
