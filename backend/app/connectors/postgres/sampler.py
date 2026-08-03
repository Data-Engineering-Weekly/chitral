"""
PostgresSampler — fetches a small row sample from PostgreSQL tables, used to
extract raw JSON examples for LLM few-shot prompting.

Mirrors SnowflakeSampler and returns the same TableSample dataclass.
"""

from __future__ import annotations

from typing import Any

from app.connectors.postgres.client import PostgresConfig
from app.connectors.sql_sampler import SqlTableSampler


class PostgresSampler(SqlTableSampler):
    """Fetches row samples from PostgreSQL tables using ORDER BY RANDOM()."""

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def _connect(self, database: str) -> Any:
        if database != self._config.database:
            cfg = PostgresConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=database,
                port=self._config.port,
                sslmode=self._config.sslmode,
            )
            return cfg.connect()
        return self._config.connect()

    def _quote_fqn(self, schema: str, table: str) -> str:
        return f'"{schema}"."{table}"'

    def _random_order(self) -> str:
        return "RANDOM()"

    def _limit_placeholder(self) -> str:
        return "%s"
