"""JSON/VARIANT column generators — the two tiers.

Fidelity scope: only TOP-LEVEL key paths are generated to match the
profile (presence rates, type polymorphism via type_mix, per-path value
distributions). Nested paths (depth >= 2) keep their discovered key
structure but carry random values — fidelity investment stops at the
first level, which also lets the profilers skip per-path stat queries
for nested keys.

StructuralJsonGenerator (default): reproduces the profiled structure
directly from JsonColumnSchema. No flattening round-trip, no LLM, fully
deterministic.

TemplateJsonGenerator (opt-in per column): calls the LLM ONCE per job for
a small pool of semantically coherent templates, then scales by sampling
a template per row and mutating its profiled TOP-LEVEL slots with
structurally generated values (nested template values are kept verbatim).
LLM cost is O(1) per column, not O(rows).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import numpy as np

from app.connectors.snowflake.json_flattener import _set_nested
from app.generation.column_generators import (
    ColumnGenerator,
    StringPatternGenerator,
)

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema, JsonFieldInfo

logger = logging.getLogger(__name__)

_PATH_GRID_FALLBACK = (0.0, 1000.0)


def _json_default(o):
    """Make numpy scalars JSON-serializable."""
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.bool_):
        return bool(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def is_top_level(key_path: str) -> bool:
    """Depth-1 path — the fidelity boundary for JSON generation."""
    return "." not in key_path


# Nested paths: structure kept, values random (not profile-matched).
_NESTED_PRESENCE_RATE = 0.5


class StructuralJsonGenerator(ColumnGenerator):
    """Generate JSON strings matching the discovered schema.

    Per batch and per key path:
      1. presence mask: rng < presence_rate
      2. type pick per present row from type_mix (polymorphism preserved —
         the same path can be a string on one row and a number on the next,
         exactly as profiled)
      3. value per (row, type): top_values when profiled, else the per-path
         numeric quantiles / string length stats
    """

    def __init__(self, schema: JsonColumnSchema) -> None:
        self._fields = schema.fields
        # top-level paths: profile-faithful sampler; nested: random values
        self._samplers = [
            _PathSampler(fi) if is_top_level(fi.key_path) else _RandomPathSampler(fi)
            for fi in schema.fields
        ]

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        per_path: list[tuple[JsonFieldInfo, np.ndarray, np.ndarray]] = []
        for fi, sampler in zip(self._fields, self._samplers, strict=False):
            presence = fi.presence_rate if is_top_level(fi.key_path) else _NESTED_PRESENCE_RATE
            present = rng.random(n) < presence
            count = int(present.sum())
            values = sampler.sample(count, rng) if count else np.empty(0, dtype=object)
            per_path.append((fi, present, values))

        out = np.empty(n, dtype=object)
        cursors = [0] * len(per_path)
        for row in range(n):
            obj: dict = {}
            for j, (fi, present, values) in enumerate(per_path):
                if present[row]:
                    _set_nested(obj, fi.key_path, values[cursors[j]])
                    cursors[j] += 1
            out[row] = json.dumps(obj, default=_json_default) if obj else "{}"
        return out


class _RandomPathSampler:
    """Random values for a nested key path.

    The discovered key structure (and value type, so a number doesn't turn
    into a string) is kept; everything else — presence, value distribution —
    is random rather than profile-matched. Deterministic given the rng
    stream, like every other generator.
    """

    def __init__(self, fi: JsonFieldInfo) -> None:
        vtype = fi.value_type if fi.value_type in ("number", "boolean") else "string"
        self._vtype = vtype
        self._string_gen = StringPatternGenerator(None, 4, 12, 8.0)

    def sample(self, n: int, rng: np.random.Generator) -> np.ndarray:
        """Sample ``sample``.

        Args:
            n: int.
            rng: np.random.Generator.

        Returns:
            np.ndarray.
        """
        if self._vtype == "number":
            return np.round(rng.random(n) * 1000.0, 4).astype(object)
        if self._vtype == "boolean":
            return (rng.random(n) < 0.5).astype(object)
        return self._string_gen.generate(n, rng=rng)


class _PathSampler:
    """Value sampler for one key path, honoring type_mix polymorphism."""

    def __init__(self, fi: JsonFieldInfo) -> None:
        self._fi = fi
        mix = fi.type_mix or {fi.value_type if fi.value_type != "mixed" else "string": 1.0}
        types = sorted(mix)  # deterministic order
        probs = np.asarray([mix[t] for t in types], dtype=np.float64)
        probs = probs / probs.sum() if probs.sum() > 0 else np.full(len(types), 1 / len(types))
        self._types = types
        self._type_cum = np.cumsum(probs)

        if fi.top_values:
            freqs = np.asarray(fi.top_freqs, dtype=np.float64).clip(min=0)
            total = freqs.sum()
            self._top_cum = np.cumsum(freqs / total) if total > 0 else None
            self._top_values = np.asarray(fi.top_values, dtype=object)
        else:
            self._top_cum = None
            self._top_values = None

        self._string_gen = StringPatternGenerator(
            None,
            1,
            max(int(fi.avg_length or 8) * 2, 2),
            fi.avg_length or 8,
        )

    def sample(self, n: int, rng: np.random.Generator) -> np.ndarray:
        """Sample ``sample``.

        Args:
            n: int.
            rng: np.random.Generator.

        Returns:
            np.ndarray.
        """
        type_idx = np.searchsorted(self._type_cum, rng.random(n), side="right")
        type_idx = np.clip(type_idx, 0, len(self._types) - 1)

        if self._top_cum is not None:
            # profiled values, coerced to the picked type per row
            vi = np.searchsorted(self._top_cum, rng.random(n), side="right")
            raw = self._top_values[np.clip(vi, 0, len(self._top_values) - 1)]
            return np.array(
                [_coerce(raw[i], self._types[type_idx[i]]) for i in range(n)], dtype=object
            )

        out = np.empty(n, dtype=object)
        for t_i, t in enumerate(self._types):
            mask = type_idx == t_i
            count = int(mask.sum())
            if not count:
                continue
            if t == "number":
                out[mask] = list(self._numbers(count, rng))
            elif t == "boolean":
                out[mask] = list(rng.random(count) < 0.5)
            else:
                out[mask] = list(self._string_gen.generate(count, rng=rng))
        return out

    def _numbers(self, n: int, rng: np.random.Generator) -> np.ndarray:
        q = self._fi.numeric_quantiles
        if q:
            grid = np.linspace(0.0, 1.0, len(q))
            values = np.interp(rng.random(n), grid, np.asarray(q, dtype=np.float64))
        else:
            values = np.interp(
                rng.random(n),
                (0.0, 1.0),
                _PATH_GRID_FALLBACK,
            )
        if all(float(v).is_integer() for v in (q or [])) and q:
            return np.rint(values).astype(np.int64)
        return np.round(values, 4)


class TemplateJsonGenerator(ColumnGenerator):
    """LLM-template tier: semantic coherence at structural-generation cost.

    At construction (once per job): ask the LLM for ``n_templates``
    example values, parse them into dicts. Per batch: pick a template per
    row, deep-copy it, and overwrite every profiled key path with a value
    from the structural per-path sampler — distributions stay faithful
    while non-profiled keys keep the LLM's semantic coherence.

    Falls back to pure structural generation if the LLM call fails or
    yields no parseable templates.
    """

    DEFAULT_TEMPLATE_POOL = 100

    def __init__(
        self,
        schema: JsonColumnSchema,
        llm_generator: Any,
        few_shot_samples: list[dict] | None = None,
        n_templates: int = DEFAULT_TEMPLATE_POOL,
    ) -> None:
        self._schema = schema
        # mutate only top-level slots; nested template values stay verbatim
        self._samplers = {
            fi.key_path: _PathSampler(fi) for fi in schema.fields if is_top_level(fi.key_path)
        }
        self._fallback = StructuralJsonGenerator(schema)
        self._templates = self._fetch_templates(
            llm_generator,
            few_shot_samples,
            n_templates,
        )
        self.llm_stats = getattr(self, "llm_stats", None)

    def _fetch_templates(
        self,
        llm_generator: Any,
        few_shot: list[dict] | None,
        n: int,
    ) -> list[dict]:
        try:
            series, stats = llm_generator.generate_json_column(
                schema=self._schema,
                num_rows=n,
                context_df=None,
                few_shot_samples=few_shot,
            )
            self.llm_stats = stats
        except Exception:
            logger.warning(
                "LLM template generation failed for column '%s'; "
                "falling back to structural generation.",
                self._schema.column_name,
            )
            return []

        templates: list[dict] = []
        for raw in series:
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(parsed, dict) and parsed:
                templates.append(parsed)
        if not templates:
            logger.warning(
                "No parseable LLM templates for column '%s'; using structural tier.",
                self._schema.column_name,
            )
        return templates

    def generate(self, n, *, rng, batch_start=0):
        """Generate ``generate``.

        Args:
            n: Any.
        """
        if not self._templates:
            return self._fallback.generate(n, rng=rng, batch_start=batch_start)

        template_idx = rng.integers(0, len(self._templates), n)

        # Pre-sample mutated values per path (vectorized), then assemble.
        path_values: dict[str, np.ndarray] = {
            path: sampler.sample(n, rng) for path, sampler in self._samplers.items()
        }

        out = np.empty(n, dtype=object)
        for row in range(n):
            obj = json.loads(json.dumps(self._templates[template_idx[row]]))
            for path, values in path_values.items():
                if _path_exists(obj, path):
                    _set_nested(obj, path, values[row])
            out[row] = json.dumps(obj, default=_json_default)
        return out


def _path_exists(obj: dict, dotted_path: str) -> bool:
    current = obj
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def _coerce(value, type_name: str):
    if type_name == "number":
        try:
            f = float(value)
            return int(f) if f.is_integer() else f
        except (TypeError, ValueError):
            return value
    if type_name == "boolean":
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("true", "1", "yes")
    return str(value)
