"""Independent bounded-memory quality collectors for temporal rules."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

_RESERVOIR_CAP = 50_000


@dataclass(slots=True)
class TemporalRuleCollector:
    """Counts coverage/violations and retains a bounded delay sample."""

    rule_id: str
    evaluated: int = 0
    skipped: int = 0
    violated: int = 0
    minimum_delay_ms: int | None = None
    maximum_delay_ms: int | None = None
    _delays: list[npt.NDArray[np.int64]] = field(default_factory=list, repr=False)
    _retained: int = field(default=0, repr=False)

    def observe(
        self,
        anchor_ms: npt.NDArray[np.int64],
        target_ms: npt.NDArray[np.int64],
        evaluated: npt.NDArray[np.bool_],
        *,
        minimum_delay_ms: int,
        maximum_delay_ms: int,
    ) -> None:
        if not (anchor_ms.shape == target_ms.shape == evaluated.shape):
            raise ValueError("temporal quality arrays must align")
        count = int(evaluated.sum())
        self.evaluated += count
        self.skipped += len(evaluated) - count
        if not count:
            return
        delays = target_ms[evaluated] - anchor_ms[evaluated]
        violations = (delays < minimum_delay_ms) | (delays > maximum_delay_ms)
        self.violated += int(violations.sum())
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
        remaining = _RESERVOIR_CAP - self._retained
        if remaining > 0:
            kept = delays[:remaining].astype(np.int64, copy=True)
            self._delays.append(kept)
            self._retained += len(kept)

    def quantiles(self) -> dict[str, int] | None:
        if not self._delays:
            return None
        values = np.concatenate(self._delays)
        points = np.quantile(values, [0.0, 0.5, 0.9, 0.99, 1.0])
        return {
            name: round(value)
            for name, value in zip(
                ("p0", "p50", "p90", "p99", "p100"),
                points,
                strict=True,
            )
        }

    def as_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "evaluated": self.evaluated,
            "skipped": self.skipped,
            "violated": self.violated,
            "minimum_delay_ms": self.minimum_delay_ms,
            "maximum_delay_ms": self.maximum_delay_ms,
            "delay_quantiles_ms": self.quantiles(),
        }
