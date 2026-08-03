"""
MySQLSampler — fetches a small row sample from MySQL tables, used to
extract raw JSON examples for LLM few-shot prompting.

Mirrors SnowflakeSampler and returns the same TableSample dataclass.
"""

from __future__ import annotations

from typing import Any

from app.connectors.mysql.client import MySQLConfig, resolve_mysql_schema
from app.connectors.sql_sampler import SqlTableSampler


class MySQLSampler(SqlTableSampler):
    """Fetches row samples from MySQL tables using ORDER BY RAND()."""

    def __init__(self, config: MySQLConfig) -> None:
        self._config = config

    def _connect(self, database: str) -> Any:
        if database != self._config.database:
            cfg = MySQLConfig(
                host=self._config.host,
                user=self._config.user,
                password=self._config.password,
                database=database,
                port=self._config.port,
                ssl=self._config.ssl,
            )
            return cfg.connect()
        return self._config.connect()

    def _resolve_schema(self, schema: str, database: str) -> str:
        return resolve_mysql_schema(schema, database)

    def _quote_fqn(self, schema: str, table: str) -> str:
        return f"`{schema}`.`{table}`"

    def _random_order(self) -> str:
        return "RAND()"

    def _limit_placeholder(self) -> str:
        return "%s"
