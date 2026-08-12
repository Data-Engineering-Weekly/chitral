"""Canonical Chitral type classification constants.

Centralized here so that profiler, synthesizer, and connector modules share
a single source of truth.  Import sets and helper functions from this module
instead of redefining them locally.
"""

from __future__ import annotations

NUMERICAL_TYPES: frozenset[str] = frozenset(
    {
        "INTEGER",
        "BIGINT",
        "INT",
        "FLOAT",
        "DOUBLE",
        "REAL",
        "DECIMAL",
        "NUMBER",
    }
)

DATETIME_TYPES: frozenset[str] = frozenset(
    {
        "DATE",
        "TIMESTAMP",
        "DATETIME",
        "TIMESTAMP_NTZ",
        "TIMESTAMP_TZ",
        "TIMESTAMP_LTZ",
    }
)

BOOLEAN_TYPES: frozenset[str] = frozenset(
    {
        "BOOLEAN",
        "BOOL",
    }
)

JSON_TYPES: frozenset[str] = frozenset(
    {
        "JSON",
        "VARIANT",
        "OBJECT",
        "ARRAY",
    }
)

STRING_TYPES: frozenset[str] = frozenset(
    {
        "CHAR",
        "CHARACTER",
        "STRING",
        "TEXT",
        "VARCHAR",
    }
)


def base_type(raw: str) -> str:
    """Extract the base type name, e.g. ``'NUMBER(38,0)'`` -> ``'NUMBER'``."""
    return raw.upper().split("(")[0].strip()


def is_numerical(data_type: str) -> bool:
    """Handle is numerical.

    Args:
        data_type: str.

    Returns:
        bool.
    """
    return base_type(data_type) in NUMERICAL_TYPES


def is_datetime(data_type: str) -> bool:
    """Handle is datetime.

    Args:
        data_type: str.

    Returns:
        bool.
    """
    return base_type(data_type) in DATETIME_TYPES


def is_boolean(data_type: str) -> bool:
    """Handle is boolean.

    Args:
        data_type: str.

    Returns:
        bool.
    """
    return base_type(data_type) in BOOLEAN_TYPES


def is_json(data_type: str) -> bool:
    """Handle is json.

    Args:
        data_type: str.

    Returns:
        bool.
    """
    return base_type(data_type) in JSON_TYPES


def is_string(data_type: str) -> bool:
    """Return whether a connector-normalized type is textual."""
    return base_type(data_type) in STRING_TYPES
