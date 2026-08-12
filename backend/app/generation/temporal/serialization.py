"""UTC timestamp normalization at temporal-stage serialization boundaries."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

Int64Array = npt.NDArray[np.int64]
BoolArray = npt.NDArray[np.bool_]


def arrow_timestamps_to_utc_ms(array: pa.Array) -> tuple[Int64Array, BoolArray]:
    """Normalize Arrow string/date/timestamp scalars to UTC epoch milliseconds."""

    values = np.zeros(len(array), dtype=np.int64)
    valid = np.asarray(array.is_valid().to_numpy(zero_copy_only=False), dtype=bool)
    for index, scalar in enumerate(array.to_pylist()):
        if scalar is None:
            continue
        values[index] = _scalar_to_utc_ms(scalar)
    return values, valid


def _scalar_to_utc_ms(value: Any) -> int:
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return int(normalized.astimezone(UTC).timestamp() * 1_000)
    if isinstance(value, date):
        return int(datetime(value.year, value.month, value.day, tzinfo=UTC).timestamp() * 1_000)
    if isinstance(value, (int, np.integer)):
        return int(value)
    text = str(value).strip().replace(" ", "T")
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("timestamp value is not ISO-8601 compatible") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.astimezone(UTC).timestamp() * 1_000)


def utc_ms_to_arrow(
    values_ms: Int64Array,
    valid: BoolArray,
    *,
    semantics: str,
    original_type: pa.DataType,
) -> pa.Array:
    """Render UTC milliseconds using the original physical Arrow type."""

    if values_ms.shape != valid.shape:
        raise ValueError("timestamp values and validity must align")
    materialized: list[object | None] = []
    for value, is_valid in zip(values_ms, valid, strict=True):
        if not is_valid:
            materialized.append(None)
            continue
        stamp = datetime.fromtimestamp(int(value) / 1_000, tz=UTC)
        if semantics == "date_midnight_utc":
            rendered: object = stamp.date()
        else:
            rendered = stamp
        if pa.types.is_string(original_type) or pa.types.is_large_string(original_type):
            rendered = (
                stamp.strftime("%Y-%m-%d")
                if semantics == "date_midnight_utc"
                else stamp.strftime("%Y-%m-%d %H:%M:%S.%f").rstrip("0").rstrip(".")
            )
        materialized.append(rendered)
    try:
        return pa.array(materialized, type=original_type)
    except (pa.ArrowInvalid, pa.ArrowTypeError):
        # External profile providers may expose a logical type but emit a
        # string-shaped base column. Keep the established physical contract.
        return pa.array(materialized)
