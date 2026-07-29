"""
MongoDBRelationshipInferrer — stub (MongoDB has no foreign keys).

Mirrors the SQLite import pattern: always returns an empty relationship list.
Kept for API parity with Postgres/MySQL infer-relationships routes.
"""

from __future__ import annotations

from app.connectors.base import BaseRelationshipInferrer, InferredRelationship
from app.connectors.mongodb.client import MongoDBConfig


class MongoDBRelationshipInferrer(BaseRelationshipInferrer):
    """No-op relationship inferrer for MongoDB collections."""

    def __init__(self, config: MongoDBConfig) -> None:
        self._config = config

    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """Not used — MongoDB has no SQL query history for JOIN mining."""
        return []

    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """Always empty — MongoDB collections have no declared foreign keys."""
        return []
