"""Shared FOREIGN KEY inference from information_schema metadata."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.connectors.base import BaseRelationshipInferrer, InferredRelationship

_FK_CONFIDENCE = 1.0
_FK_SAMPLE_COUNT = 1


class InformationSchemaFkInferrer(BaseRelationshipInferrer, ABC):
    """Base class for Postgres/MySQL inferrers that read declared FK constraints."""

    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """Not used — FK inferrers read ``information_schema`` directly."""
        del database, schema, lookback_days, max_queries
        return []

    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """Return FK relationships where both child and parent are in ``table_names``.

        SynthLayer convention: source = parent (referenced), target = child (FK).
        ``lookback_days`` is ignored (kept for ``BaseRelationshipInferrer`` compatibility).

        Args:
            database: Database/catalog to connect to.
            schema: Schema namespace for FK lookup.
            table_names: Imported tables to constrain the result set.
            lookback_days: Unused; present for interface compatibility.
            min_confidence: Threshold; values above 1.0 yield an empty list.

        Returns:
            Deduplicated inferred relationships sorted by child table/column.
        """
        del lookback_days
        if not table_names or min_confidence > _FK_CONFIDENCE:
            return []

        schema = self._resolve_schema(schema, database)
        table_set = {name.lower() for name in table_names}
        lookup_names = list(table_set)
        rows = self._fetch_fk_rows(database, schema, lookup_names)
        return self._rows_to_relationships(rows, table_set)

    @abstractmethod
    def _resolve_schema(self, schema: str, database: str) -> str:
        """Return the schema name used in information_schema queries."""

    @abstractmethod
    def _fetch_fk_rows(
        self,
        database: str,
        schema: str,
        lookup_names: list[str],
    ) -> list[tuple[str, str, str, str, int]]:
        """Return ``(child_table, child_col, parent_table, parent_col, ordinal)`` rows."""

    def _rows_to_relationships(
        self,
        rows: list[tuple[str, str, str, str, int]],
        table_set: set[str],
    ) -> list[InferredRelationship]:
        """Map raw FK rows to ``InferredRelationship`` objects."""
        relationships: list[InferredRelationship] = []
        seen: set[tuple[str, str, str, str]] = set()

        for child_table, child_col, parent_table, parent_col, _ordinal in rows:
            if parent_table.lower() not in table_set:
                continue
            if child_table.lower() not in table_set:
                continue

            key = (parent_table, parent_col, child_table, child_col)
            if key in seen:
                continue
            seen.add(key)

            relationships.append(
                InferredRelationship(
                    source_table=parent_table,
                    source_column=parent_col,
                    target_table=child_table,
                    target_column=child_col,
                    confidence=_FK_CONFIDENCE,
                    sample_query_count=_FK_SAMPLE_COUNT,
                ),
            )

        return sorted(
            relationships,
            key=lambda r: (r.target_table, r.target_column),
        )
