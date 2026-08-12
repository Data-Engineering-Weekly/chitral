"""Pure semantic normalization and SHA-256 hashing for GenerationSpec."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum

from app.generation.specs.domain import GenerationSpec

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]


def _decimal_text(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            return value
        return int(value)
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, datetime):
        normalized = value.astimezone(UTC)
        return normalized.isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, Enum):
        return _json_value(value.value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    raise TypeError(f"Unsupported canonical value type: {type(value).__name__}")


def canonical_payload(specification: GenerationSpec) -> dict[str, JsonValue]:
    """Return a semantic normal form without changing meaningful pair ordering."""
    data = specification.model_dump(mode="python", exclude_none=False)

    for key, id_key in (
        ("datasets", "dataset_id"),
        ("relationships", "id"),
        ("event_definitions", "id"),
        ("temporal_constraints", "id"),
        ("transitions", "id"),
        ("outputs", "id"),
    ):
        data[key] = sorted(data[key], key=lambda item: str(item[id_key]))

    for event in data["event_definitions"]:
        event["correlation_columns"] = sorted(event["correlation_columns"])
    for transition in data["transitions"]:
        transition["correlation_policy"]["columns"] = sorted(
            transition["correlation_policy"]["columns"],
            key=lambda item: str(item["column"]),
        )
    for output in data["outputs"]:
        output["tables"] = sorted(
            output["tables"],
            key=lambda item: str(item["dataset_id"]),
        )
        for table in output["tables"]:
            table["partition_columns"] = sorted(table["partition_columns"])

    normalized = _json_value(data)
    if not isinstance(normalized, dict):
        raise TypeError("GenerationSpec canonical payload must be an object")
    return normalized


def canonical_bytes(specification: GenerationSpec) -> bytes:
    """Serialize the semantic normal form to stable UTF-8 JSON bytes."""
    return json.dumps(
        canonical_payload(specification),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def content_hash(specification: GenerationSpec) -> str:
    """Return the lowercase SHA-256 hash of canonical bytes."""
    return hashlib.sha256(canonical_bytes(specification)).hexdigest()
