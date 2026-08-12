"""Bounded independent journey allocation, delay, and correlation collectors."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.generation.journey.types import Int64Array, TransitionQuality

_DELAY_CAP = 50_000


@dataclass(slots=True)
class TransitionCollector:
    transition_id: str
    eligible: int = 0
    selected_predecessors: int = 0
    emitted_successors: int = 0
    delay_violations: int = 0
    minimum_delay_ms: int | None = None
    maximum_delay_ms: int | None = None
    _delays: list[Int64Array] = field(default_factory=list, repr=False)
    _retained: int = field(default=0, repr=False)

    def observe(
        self,
        *,
        eligible: int,
        selected_predecessors: int,
        delays: Int64Array,
        minimum_delay_ms: int,
        maximum_delay_ms: int,
    ) -> None:
        self.eligible += eligible
        self.selected_predecessors += selected_predecessors
        self.emitted_successors += len(delays)
        if not len(delays):
            return
        violated = (delays < minimum_delay_ms) | (delays > maximum_delay_ms)
        self.delay_violations += int(violated.sum())
        observed_min = int(delays.min())
        observed_max = int(delays.max())
        self.minimum_delay_ms = (
            observed_min
            if self.minimum_delay_ms is None
            else min(self.minimum_delay_ms, observed_min)
        )
        self.maximum_delay_ms = (
            observed_max
            if self.maximum_delay_ms is None
            else max(self.maximum_delay_ms, observed_max)
        )
        remaining = _DELAY_CAP - self._retained
        if remaining > 0:
            retained = delays[:remaining].copy()
            self._delays.append(retained)
            self._retained += len(retained)

    def result(self) -> TransitionQuality:
        quantiles: dict[str, int] | None = None
        if self._delays:
            values = np.concatenate(self._delays)
            sampled = np.quantile(values, [0.0, 0.5, 0.9, 0.99, 1.0])
            quantiles = {
                key: round(value)
                for key, value in zip(("p0", "p50", "p90", "p99", "p100"), sampled, strict=True)
            }
        return TransitionQuality(
            transition_id=self.transition_id,
            eligible=self.eligible,
            selected_predecessors=self.selected_predecessors,
            emitted_successors=self.emitted_successors,
            selection_rate=(self.selected_predecessors / self.eligible if self.eligible else 0.0),
            minimum_delay_ms=self.minimum_delay_ms,
            maximum_delay_ms=self.maximum_delay_ms,
            delay_quantiles_ms=quantiles,
            delay_violations=self.delay_violations,
        )
