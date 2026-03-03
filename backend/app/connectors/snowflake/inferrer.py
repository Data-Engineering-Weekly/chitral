"""
SnowflakeRelationshipInferrer — discovers JOIN-based relationships from query history.

Uses sqlglot 29.0.1 to parse Snowflake SQL and extract column-level JOIN conditions.
Tries SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY first; falls back to
INFORMATION_SCHEMA.QUERY_HISTORY if ACCOUNT_USAGE is not accessible.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from app.connectors.base import BaseRelationshipInferrer, ConnectorError, InferredRelationship
from app.connectors.snowflake.client import SnowflakeConfig

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helpers for JOIN extraction
# ---------------------------------------------------------------------------

def _build_alias_map(parsed: Any) -> dict[str, str]:
    """
    Walk the AST and return {alias_upper → real_table_name_upper}.

    Covers:
    - FROM orders AS o  → {"O": "ORDERS"}
    - Non-aliased: FROM orders  → {"ORDERS": "ORDERS"}
    - CTEs are registered as alias → CTE_ALIAS (ignored by real-table filter)
    - Subquery aliases don't map to real tables and are skipped automatically
      because exp.Table nodes are only emitted for real table references.
    """
    import sqlglot.expressions as exp

    alias_map: dict[str, str] = {}
    for table in parsed.find_all(exp.Table):
        real = table.name.upper() if table.name else None
        alias = table.alias_or_name.upper() if table.alias_or_name else None
        if real and alias:
            alias_map[alias] = real
            alias_map[real] = real  # also map real → real for unaliased refs
    return alias_map


def _collect_eq_conditions(condition: Any) -> list[Any]:
    """
    Recursively collect all EQ nodes from a condition tree.
    Handles:
    - Simple: a.id = b.id
    - Compound AND: a.id = b.id AND a.type = b.type
    - Deeply nested ANDs
    """
    import sqlglot.expressions as exp

    if isinstance(condition, exp.EQ):
        return [condition]
    if isinstance(condition, exp.And):
        result: list[Any] = []
        for child in condition.flatten():
            if isinstance(child, exp.EQ):
                result.append(child)
        return result
    return []


def _extract_joins(sql: str) -> list[tuple[str, str, str, str]]:
    """
    Parse a SQL string and return explicit JOIN conditions as
    list of (left_table, left_col, right_table, right_col).

    Handles:
    - Simple JOIN ON:       JOIN b ON a.id = b.a_id
    - Compound ON:          JOIN b ON a.id = b.id AND a.type = b.type
    - USING clause:         JOIN b USING (id)
    - Aliased tables:       FROM orders o JOIN customers c ON o.cid = c.id
                            → returns ("ORDERS", "CID", "CUSTOMERS", "ID")
    - CTEs:                 WITH cte AS (...) SELECT ... — joins inside CTE are extracted
    - Subqueries:           Inline views — find_all traverses recursively
    - Schema-qualified:     PUBLIC.ORDERS — strip done in infer_relationships, not here

    Uses sqlglot 29.0.x with the Snowflake dialect.
    Silently skips any malformed SQL.
    """
    try:
        import sqlglot
        import sqlglot.expressions as exp
    except ImportError:
        logger.warning("sqlglot is not installed — relationship inference disabled")
        return []

    try:
        parsed = sqlglot.parse_one(sql, dialect="snowflake")
    except Exception:  # includes sqlglot.errors.ParseError
        return []

    if parsed is None:
        return []

    # Build alias → real table name map across the entire AST (including CTEs)
    alias_map = _build_alias_map(parsed)

    def resolve(name: str) -> str:
        upper = name.upper()
        return alias_map.get(upper, upper)

    joins: list[tuple[str, str, str, str]] = []

    for join in parsed.find_all(exp.Join):
        on_condition = join.args.get("on")
        using_cols = join.args.get("using")

        # ---- USING clause ------------------------------------------------
        if using_cols and not on_condition:
            join_table_expr = join.this
            if not isinstance(join_table_expr, exp.Table):
                continue
            join_table = resolve(join_table_expr.alias_or_name)

            # In sqlglot 29, the arg key is 'from_' (with underscore), not 'from'
            parent_select = join.find_ancestor(exp.Select)
            if not parent_select:
                continue
            from_clause = parent_select.args.get("from_") or parent_select.args.get("from")
            if not from_clause:
                continue

            # from_clause may be a From expression or a Table directly
            if isinstance(from_clause, exp.Table):
                left_table_expr = from_clause
            elif hasattr(from_clause, "this") and isinstance(from_clause.this, exp.Table):
                left_table_expr = from_clause.this
            else:
                continue

            left_table = resolve(left_table_expr.alias_or_name)
            if not left_table or not join_table or left_table == join_table:
                continue

            cols = using_cols if isinstance(using_cols, list) else [using_cols]
            for col in cols:
                col_name = col.name.upper() if hasattr(col, "name") else str(col).upper()
                joins.append((left_table, col_name, join_table, col_name))
            continue

        # ---- ON clause (simple or compound AND) --------------------------
        if not on_condition:
            continue

        for eq in _collect_eq_conditions(on_condition):
            left, right = eq.left, eq.right
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue

            lt_raw = left.table.upper() if left.table else None
            rt_raw = right.table.upper() if right.table else None

            if not lt_raw or not rt_raw:
                continue  # unqualified column refs — can't determine table

            lt = resolve(lt_raw)
            rt = resolve(rt_raw)
            lc = left.name.upper()
            rc = right.name.upper()

            joins.append((lt, lc, rt, rc))

    return joins


# ---------------------------------------------------------------------------
# SnowflakeRelationshipInferrer
# ---------------------------------------------------------------------------

class SnowflakeRelationshipInferrer(BaseRelationshipInferrer):
    """
    Infers table relationships by analysing Snowflake query history.
    Confidence = join_seen_in_N_queries / total_queries_sampled.
    """

    def __init__(self, config: SnowflakeConfig) -> None:
        self._config = config

    def _get_connection(self) -> Any:
        """Reuse the same connection helper logic as SnowflakeConnector."""
        try:
            import snowflake.connector
        except ImportError as exc:
            raise ConnectorError(
                "Snowflake connector is not installed. "
                "Run: uv sync --extra connectors",
                str(exc),
            )
        params: dict[str, Any] = {
            "account": self._config.account,
            "user": self._config.user,
            "password": self._config.password,
            "warehouse": self._config.warehouse,
            "login_timeout": 10,
            "network_timeout": 60,  # query log fetching can be slow
        }
        if self._config.role:
            params["role"] = self._config.role
        if self._config.database:
            params["database"] = self._config.database
        try:
            return snowflake.connector.connect(**params)
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to Snowflake.",
                str(exc),
            ) from exc

    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """
        Fetch recent SELECT queries from Snowflake query history.
        Tries ACCOUNT_USAGE first (99 days history), falls back to
        INFORMATION_SCHEMA (7 days, live).
        Returns empty list if neither is accessible.
        """
        conn = self._get_connection()
        try:
            # Primary: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY (requires elevated role)
            account_usage_sql = f"""
                SELECT QUERY_TEXT
                FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
                WHERE EXECUTION_STATUS = 'SUCCESS'
                  AND QUERY_TYPE = 'SELECT'
                  AND DATABASE_NAME = %(database)s
                  AND SCHEMA_NAME = %(schema)s
                  AND START_TIME >= DATEADD('day', -{lookback_days}, CURRENT_TIMESTAMP())
                ORDER BY START_TIME DESC
                LIMIT {max_queries}
            """
            try:
                cursor = conn.cursor()
                cursor.execute(account_usage_sql, {
                    "database": database.upper(),
                    "schema": schema.upper(),
                })
                return [row[0] for row in cursor.fetchall() if row[0]]
            except Exception as account_err:
                logger.info(
                    "ACCOUNT_USAGE.QUERY_HISTORY not accessible (%s), "
                    "falling back to INFORMATION_SCHEMA.QUERY_HISTORY",
                    account_err,
                )

            # Fallback: INFORMATION_SCHEMA.QUERY_HISTORY (last 7 days)
            info_sql = f"""
                SELECT QUERY_TEXT
                FROM TABLE({database}.INFORMATION_SCHEMA.QUERY_HISTORY(
                    DATEADD('days', -{min(lookback_days, 7)}, CURRENT_TIMESTAMP()),
                    CURRENT_TIMESTAMP()
                ))
                WHERE EXECUTION_STATUS = 'SUCCESS'
                  AND QUERY_TYPE = 'SELECT'
                  AND DATABASE_NAME = %(database)s
                  AND SCHEMA_NAME = %(schema)s
                ORDER BY START_TIME DESC
                LIMIT {max_queries}
            """
            try:
                cursor = conn.cursor()
                cursor.execute(info_sql, {
                    "database": database.upper(),
                    "schema": schema.upper(),
                })
                return [row[0] for row in cursor.fetchall() if row[0]]
            except Exception as info_err:
                logger.warning(
                    "Query history not accessible (%s). "
                    "Relationship inference will be skipped.",
                    info_err,
                )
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
        Parse query logs, extract JOIN patterns, compute confidence scores.
        Only returns relationships where both tables are in table_names.
        Deduplicates (A→B) vs (B→A) by keeping the higher-confidence direction.
        """
        query_logs = self.fetch_query_logs(database, schema, lookback_days)
        if not query_logs:
            return []

        table_set = {t.upper() for t in table_names}
        total_queries = len(query_logs)

        # join_counts[(src, src_col, tgt, tgt_col)] = number of queries containing this join
        join_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)

        for sql in query_logs:
            # collect unique joins per query (don't double-count same join in one query)
            seen_in_query: set[tuple[str, str, str, str]] = set()
            for lt, lc, rt, rc in _extract_joins(sql):
                # Strip schema prefix if present (e.g. "PUBLIC.ORDERS" → "ORDERS")
                lt_base = lt.split(".")[-1]
                rt_base = rt.split(".")[-1]
                if lt_base in table_set and rt_base in table_set:
                    key = (lt_base, lc, rt_base, rc)
                    seen_in_query.add(key)
            for key in seen_in_query:
                join_counts[key] += 1

        # Build relationships above min_confidence
        # Deduplicate (A→B) and (B→A): keep the direction with more occurrences
        seen_pairs: dict[frozenset[str], InferredRelationship] = {}

        for (src, src_col, tgt, tgt_col), count in join_counts.items():
            confidence = count / total_queries
            if confidence < min_confidence:
                continue

            pair_key = frozenset({f"{src}.{src_col}", f"{tgt}.{tgt_col}"})
            rel = InferredRelationship(
                source_table=src,
                source_column=src_col,
                target_table=tgt,
                target_column=tgt_col,
                confidence=round(confidence, 4),
                sample_query_count=count,
            )
            existing = seen_pairs.get(pair_key)
            if existing is None or rel.confidence > existing.confidence:
                seen_pairs[pair_key] = rel

        return sorted(seen_pairs.values(), key=lambda r: r.confidence, reverse=True)
