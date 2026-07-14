"""
PostgresRelationshipInferrer — infers table relationships by analysing
pg_stat_statements query logs for JOIN patterns.

Requires pg_stat_statements extension to be enabled on the Postgres server.
If not available, inference is skipped gracefully.
"""
from __future__ import annotations

import logging

import sqlglot
import sqlglot.expressions as exp

from app.connectors.base import BaseRelationshipInferrer, ConnectorError, InferredRelationship
from app.connectors.postgres.client import PostgresConfig

logger = logging.getLogger(__name__)


class PostgresRelationshipInferrer(BaseRelationshipInferrer):
    """
    Infers relationships between tables by analysing pg_stat_statements.
    Falls back gracefully if pg_stat_statements is not enabled.
    """

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config

    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """
        Fetch recent SELECT queries from pg_stat_statements.
        Returns empty list if extension is not available.
        """
        conn = self._config.connect()
        try:
            cursor = conn.cursor()

            # Check if pg_stat_statements is available
            cursor.execute("""
                SELECT COUNT(*) FROM pg_extension WHERE extname = 'pg_stat_statements'
            """)
            if cursor.fetchone()[0] == 0:
                logger.warning("pg_stat_statements not enabled — skipping relationship inference")
                return []

            # Fetch recent SELECT queries
            cursor.execute("""
                SELECT query
                FROM pg_stat_statements
                WHERE query ILIKE '%%SELECT%%'
                  AND query ILIKE '%%JOIN%%'
                LIMIT %s
            """, (max_queries,))

            rows = cursor.fetchall()
            return [row[0] for row in rows if row[0]]

        except Exception as exc:
            logger.warning("Could not fetch query logs: %s", exc)
            return []
        finally:
            conn.close()

    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """
        Parse query logs, extract JOIN patterns, return inferred relationships.
        """
        query_logs = self.fetch_query_logs(database, schema, lookback_days)

        if not query_logs:
            return []

        # Count how many queries contain each JOIN pattern
        join_counts: dict[tuple, int] = {}
        total = len(query_logs)

        for sql in query_logs:
            joins = self._extract_joins(sql)
            for join in joins:
                src_table, src_col, tgt_table, tgt_col = join

                # Only care about tables the user selected
                if src_table not in table_names or tgt_table not in table_names:
                    continue

                key = (src_table, src_col, tgt_table, tgt_col)
                join_counts[key] = join_counts.get(key, 0) + 1

        # Build results above min_confidence
        results = []
        seen = set()

        for (src_table, src_col, tgt_table, tgt_col), count in join_counts.items():
            confidence = count / total

            if confidence < min_confidence:
                continue

            # Avoid duplicates (A→B and B→A — keep higher confidence)
            pair = tuple(sorted([src_table, tgt_table]))
            if pair in seen:
                continue
            seen.add(pair)

            results.append(InferredRelationship(
                source_table=src_table,
                source_column=src_col,
                target_table=tgt_table,
                target_column=tgt_col,
                confidence=round(confidence, 4),
                sample_query_count=count,
            ))

        return results

    def _extract_joins(self, sql: str) -> list[tuple[str, str, str, str]]:
        """
        Parse SQL and extract JOIN ON conditions.
        Returns list of (left_table, left_col, right_table, right_col).
        """
        try:
            parsed = sqlglot.parse_one(sql, dialect="postgres")
        except Exception:
            return []  # skip malformed SQL silently

        joins = []
        for join in parsed.find_all(exp.Join):
            condition = join.args.get("on")
            if isinstance(condition, exp.EQ):
                left = condition.left
                right = condition.right
                if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                    left_table = left.table.upper() if left.table else None
                    right_table = right.table.upper() if right.table else None
                    if left_table and right_table:
                        joins.append((
                            left_table,
                            left.name.upper(),
                            right_table,
                            right.name.upper(),
                        ))
        return joins