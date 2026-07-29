"""
SQLiteSampler — fetches a small row sample from SQLite tables, used to
extract raw JSON examples for LLM few-shot prompting.

Mirrors SnowflakeSampler and returns the same TableSample dataclass.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from app.connectors.base import ConnectorError
from app.connectors.sql_sampler import SqlTableSampler


class SQLiteSampler(SqlTableSampler):
    """Fetches row samples from SQLite tables using ORDER BY RANDOM()."""

    def __init__(self, config: Any) -> None:
        self._config = config

    def _connect(self, database: str) -> sqlite3.Connection:
        del database
        try:
            return sqlite3.connect(self._config.db_path)
        except Exception as exc:
            raise ConnectorError(
                "Could not open SQLite database for sampling.",
                str(exc),
            ) from exc

    def _quote_fqn(self, schema: str, table: str) -> str:
        del schema
        return f'"{table}"'

    def _random_order(self) -> str:
        return "RANDOM()"

    def _limit_placeholder(self) -> str:
        return "?"
