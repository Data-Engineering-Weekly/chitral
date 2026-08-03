"""
LLM-powered JSON column generator for semi-structured (JSON/VARIANT) columns.

Uses OpenAI structured outputs to produce semantically coherent JSON values
that respect the statistical profile discovered by ``discover_json_schema()``.

Pipeline:
    1. Build prompts from ``JsonColumnSchema`` metadata (key paths, types,
       top values, presence rates) plus optional few-shot examples.
    2. Batch API calls (default 50 rows/call) with bounded concurrency.
    3. Parse, validate, and assemble results into a ``pd.Series``.

Privacy: prompts contain only aggregate statistics and (optionally) a handful
of sampled JSON values.  Set ``LLM_INCLUDE_FEW_SHOT=false`` to omit samples.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from app.connectors.snowflake.json_flattener import JsonColumnSchema

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None  # type: ignore[assignment, misc]

logger = logging.getLogger(__name__)

_MAX_RETRIES = 2
_RETRY_BACKOFF = (1.0, 3.0)
_MAX_CONTEXT_COLUMNS = 5
_DEFAULT_TEMPERATURE = 0.8


@dataclass
class GenerationStats:
    """Cumulative token/call statistics for a single JSON column generation."""

    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_api_calls: int = 0
    failed_batches: int = 0
    model: str = ""


class LLMJsonGenerator:
    """Generates synthetic JSON column values using OpenAI structured outputs."""

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        max_concurrent: int = 5,
        batch_size: int = 50,
    ) -> None:
        if OpenAI is None:
            raise RuntimeError("openai is not installed. Run: uv sync --extra connectors")

        self._client = OpenAI(api_key=api_key)
        self._model = model
        self._max_concurrent = max_concurrent
        self._batch_size = batch_size

    def generate_json_column(
        self,
        schema: JsonColumnSchema,
        num_rows: int,
        context_df: pd.DataFrame | None = None,
        few_shot_samples: list[dict] | None = None,
    ) -> tuple[pd.Series, GenerationStats]:
        """Generate a Series of JSON strings for a single column.

        Args:
            schema: Profiled JSON column schema with key paths, types, etc.
            num_rows: Number of JSON values to generate.
            context_df: Synthetic flat columns for semantic consistency.
            few_shot_samples: Example JSON dicts for few-shot prompting.

        Returns:
            (Series of JSON strings, GenerationStats).
        """
        stats = GenerationStats(model=self._model)
        if num_rows == 0:
            return pd.Series([], dtype=object), stats

        batches = _compute_batch_ranges(num_rows, self._batch_size)
        all_rows: list[str | None] = [None] * num_rows

        system_msg = _build_system_message()

        def _run_batch(start: int, end: int) -> tuple[int, int, list[str | None]]:
            batch_size = end - start
            ctx_slice = context_df.iloc[start:end] if context_df is not None else None
            user_msg = _build_user_message(
                schema,
                batch_size,
                ctx_slice,
                few_shot_samples,
            )
            result, batch_stats = self._call_api_with_retry(
                system_msg,
                user_msg,
                batch_size,
                schema,
            )
            return start, end, result, batch_stats

        with ThreadPoolExecutor(max_workers=self._max_concurrent) as pool:
            futures = [pool.submit(_run_batch, start, end) for start, end in batches]
            for future in as_completed(futures):
                start, end, result, batch_stats = future.result()
                all_rows[start:end] = result
                stats.total_prompt_tokens += batch_stats.total_prompt_tokens
                stats.total_completion_tokens += batch_stats.total_completion_tokens
                stats.total_api_calls += batch_stats.total_api_calls
                stats.failed_batches += batch_stats.failed_batches

        return pd.Series(all_rows, dtype=object), stats

    def _call_api_with_retry(
        self,
        system_msg: str,
        user_msg: str,
        batch_size: int,
        schema: JsonColumnSchema,
    ) -> tuple[list[str | None], GenerationStats]:
        """Call OpenAI with retries on parse failures."""
        stats = GenerationStats(model=self._model)

        for attempt in range(_MAX_RETRIES + 1):
            try:
                response = self._client.chat.completions.create(
                    model=self._model,
                    messages=[
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": user_msg},
                    ],
                    response_format={"type": "json_object"},
                    temperature=_DEFAULT_TEMPERATURE,
                )
                stats.total_api_calls += 1

                if response.usage:
                    stats.total_prompt_tokens += response.usage.prompt_tokens
                    stats.total_completion_tokens += response.usage.completion_tokens

                content = response.choices[0].message.content or "{}"
                parsed = json.loads(content)
                rows = parsed.get("rows", [])

                if not isinstance(rows, list):
                    raise ValueError("Response 'rows' is not a list")

                validated = [
                    json.dumps(obj) if _validate_object(obj, schema) else None for obj in rows
                ]

                # Pad or trim to exact batch_size
                if len(validated) < batch_size:
                    validated.extend([None] * (batch_size - len(validated)))
                validated = validated[:batch_size]

                return validated, stats

            except Exception as exc:
                if attempt < _MAX_RETRIES:
                    logger.warning(
                        "LLM batch attempt %d failed (%s), retrying…",
                        attempt + 1,
                        exc,
                    )
                    time.sleep(_RETRY_BACKOFF[min(attempt, len(_RETRY_BACKOFF) - 1)])
                else:
                    logger.error("LLM batch failed after %d retries: %s", _MAX_RETRIES + 1, exc)
                    stats.failed_batches += 1
                    return [None] * batch_size, stats

        return [None] * batch_size, stats  # unreachable, but satisfies type checker


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------


def _build_system_message() -> str:
    return (
        "You are a synthetic data generator. You produce realistic JSON objects "
        "that match a given schema. Each object must be internally consistent — "
        "related fields should have values that make sense together.\n"
        'Return ONLY a JSON object with a key "rows" containing an array of generated objects.\n'
        "Do not include any explanation, markdown, or text outside the JSON."
    )


def _build_user_message(
    schema: JsonColumnSchema,
    batch_size: int,
    context_rows: pd.DataFrame | None,
    few_shot_samples: list[dict] | None,
) -> str:
    parts: list[str] = [f"Generate {batch_size} JSON objects matching this schema:\n"]

    # --- Fields section ---
    parts.append("Fields:")
    for fi in schema.fields:
        line = f"- {fi.key_path} ({fi.value_type}"
        if fi.top_values and fi.top_freqs:
            line += ", categorical"
        elif fi.value_type == "number":
            line += ", numeric"
        line += f", {fi.presence_rate * 100:.0f}% present)"

        if fi.top_values and fi.top_freqs:
            dist_parts = [
                f'"{v}" ({f * 100:.0f}%)'
                for v, f in zip(fi.top_values[:8], fi.top_freqs[:8], strict=False)
            ]
            line += ": " + ", ".join(dist_parts)
        elif fi.value_type == "number" and fi.top_values:
            try:
                nums = [float(v) for v in fi.top_values if v]
                if nums:
                    line += f": range approximately {min(nums):.0f}-{max(nums):.0f}"
            except (ValueError, TypeError):
                pass

        parts.append(line)

    # --- Examples section ---
    if few_shot_samples:
        parts.append("\nExamples:")
        for sample in few_shot_samples[:3]:
            parts.append(json.dumps(sample, ensure_ascii=False))

    # --- Context section ---
    if context_rows is not None and not context_rows.empty:
        ctx_cols = _select_context_columns(context_rows)
        if ctx_cols:
            parts.append(
                "\nContext (each generated object should be consistent with its corresponding row):"
            )
            for i, (_, row) in enumerate(context_rows.iterrows()):
                vals = ", ".join(f"{c}={row[c]}" for c in ctx_cols if pd.notna(row[c]))
                if vals:
                    parts.append(f"Row {i}: {vals}")

    # --- Rules section ---
    parts.append("\nRules:")
    parts.append("1. Respect the approximate frequency distribution for categorical fields.")
    parts.append(
        "2. For fields with presence < 100%, randomly omit the field from some objects at roughly the stated rate."
    )
    parts.append(
        "3. Related fields must be semantically consistent (e.g., Safari pairs with macOS/iOS, not Windows)."
    )
    parts.append("4. Do not copy the examples verbatim — generate new realistic variations.")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_object(obj: Any, schema: JsonColumnSchema) -> bool:
    """Check that a generated JSON object is structurally valid."""
    if not isinstance(obj, dict):
        return False

    for fi in schema.fields:
        parts = fi.key_path.split(".")
        val = obj
        for p in parts:
            if isinstance(val, dict):
                val = val.get(p)
            else:
                val = None
                break

        if val is None:
            continue

        if fi.value_type == "number" and not isinstance(val, (int, float)):
            try:
                float(val)
            except (ValueError, TypeError):
                return False

        if fi.value_type == "boolean" and not isinstance(val, bool):
            return False

    return True


# ---------------------------------------------------------------------------
# Context column selection
# ---------------------------------------------------------------------------


def _select_context_columns(df: pd.DataFrame) -> list[str]:
    """Pick up to 5 low-cardinality, non-ID columns for prompt context."""
    candidates: list[tuple[str, int]] = []
    n_rows = max(len(df), 1)

    for col in df.columns:
        col_lower = col.lower()
        if col_lower == "id" or col_lower.endswith("_id") or col_lower.startswith("id_"):
            continue
        if df[col].isna().all():
            continue

        n_distinct = df[col].nunique()
        ratio = n_distinct / n_rows
        if ratio > 0.5:
            continue

        candidates.append((col, n_distinct))

    candidates.sort(key=lambda x: x[1])
    return [c[0] for c in candidates[:_MAX_CONTEXT_COLUMNS]]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compute_batch_ranges(total: int, batch_size: int) -> list[tuple[int, int]]:
    """Split total rows into (start, end) batch ranges."""
    ranges = []
    for start in range(0, total, batch_size):
        end = min(start + batch_size, total)
        ranges.append((start, end))
    return ranges
