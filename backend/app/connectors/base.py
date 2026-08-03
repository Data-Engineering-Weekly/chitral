"""
Abstract base classes for all data warehouse connectors.

Three independent abstractions:
- BaseConnector             — schema introspection (tables, columns)
- BaseRelationshipInferrer  — relationship discovery from query logs
- BaseSynthesizer           — synthetic data generation

Keeping them separate allows mix-and-match:
  e.g. SnowflakeConnector + SnowflakeRelationshipInferrer + ProfileSynthesizer today,
       BigQueryConnector   + BigQueryRelationshipInferrer  + REaLTabSynthesizer tomorrow.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from app.connectors.snowflake.profiler import RelationshipProfile, TableProfile
    from app.connectors.snowflake.sampler import TableSample
    from app.models import Dataset, Relationship


# ---------------------------------------------------------------------------
# Shared data types
# ---------------------------------------------------------------------------


@dataclass
class TableInfo:
    """Table Info."""

    name: str
    schema: str
    database: str
    row_count: int | None = None
    comment: str | None = None


@dataclass
class FieldInfo:
    """Field Info."""

    name: str
    data_type: str  # raw warehouse type, e.g. "NUMBER(38,0)"
    is_nullable: bool
    is_primary_key: bool
    comment: str | None = None
    # Declared single-column UNIQUE constraint/index. A hint only — some
    # warehouses (Snowflake) declare but do not enforce uniqueness, so the
    # profiler's statistical detection (ColumnProfile.uniqueness) is
    # authoritative for generation.
    is_unique: bool = False
    # NOTE: no foreign_key field — FK constraints are not used for relationship inference


@dataclass
class InferredRelationship:
    """Inferred Relationship."""

    source_table: str
    source_column: str
    target_table: str
    target_column: str
    confidence: float  # 0.0–1.0 based on JOIN frequency
    sample_query_count: int  # number of distinct queries that produced this JOIN


# ---------------------------------------------------------------------------
# ConnectorError — wrap all warehouse errors before reaching the API layer
# ---------------------------------------------------------------------------


class ConnectorError(Exception):
    """Raised by connector implementations for errors that should reach the user."""

    def __init__(self, user_message: str, technical_detail: str = ""):
        self.user_message = user_message
        self.technical_detail = technical_detail
        super().__init__(user_message)


# ---------------------------------------------------------------------------
# BaseConnector — schema introspection
# ---------------------------------------------------------------------------


class BaseConnector(ABC):
    """Read-only schema introspection. Never executes user queries."""

    @abstractmethod
    def test_connection(self) -> bool:
        """Return True if the connection succeeds, raise ConnectorError otherwise."""
        ...

    @abstractmethod
    def list_databases(self) -> list[str]:
        """Return a list of accessible database names."""
        ...

    @abstractmethod
    def list_schemas(self, database: str) -> list[str]:
        """Return a list of schema names within the given database."""
        ...

    @abstractmethod
    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """Return all base tables in the given database.schema."""
        ...

    @abstractmethod
    def describe_table(self, database: str, schema: str, table: str) -> list[FieldInfo]:
        """Return column metadata for the given table."""
        ...


# ---------------------------------------------------------------------------
# BaseRelationshipInferrer — query log analysis
# ---------------------------------------------------------------------------


class BaseRelationshipInferrer(ABC):
    """
    Infers relationships between tables by analysing historical query logs.
    Each warehouse implementation reads its own query history source.
    """

    @abstractmethod
    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """
        Return a list of raw SQL query strings from the warehouse's query history.
        Implementations must filter to SELECT statements only.
        """
        ...

    @abstractmethod
    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """
        Parse fetched query logs, extract JOIN patterns, compute confidence scores,
        and return inferred relationships above min_confidence threshold.
        """
        ...


# ---------------------------------------------------------------------------
# BaseProfiler — aggregate profiling (shared concurrent wrapper)
# ---------------------------------------------------------------------------


class BaseProfiler:
    """Provides concurrent ``profile_tables`` from single-table ``profile_table``.

    Subclasses must implement ``profile_table``.  The ``profile_tables``
    method handles the one-vs-many dispatch and bounded concurrency so
    that Snowflake and SQLite profilers share the same logic.
    """

    def profile_table(
        self,
        database: str,
        schema: str,
        table: str,
        column_types: dict[str, str] | None = None,
        discriminator_column: str | None = None,
    ) -> TableProfile:
        """Profile profile table.

        Args:
            database: str.
            schema: str.
            table: str.
            column_types: dict[str, str] | None.
            discriminator_column: str | None.

        Returns:
            'TableProfile'.
        """
        raise NotImplementedError

    def profile_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        column_types_map: dict[str, dict[str, str]] | None = None,
        discriminator_map: dict[str, str] | None = None,
    ) -> list[TableProfile]:
        """Profile profile tables.

        Args:
            database: str.
            schema: str.
            table_names: list[str].
            column_types_map: dict[str, dict[str, str]] | None.
            discriminator_map: dict[str, str] | None.

        Returns:
            'list[TableProfile]'.
        """
        column_types_map = column_types_map or {}
        discriminator_map = discriminator_map or {}
        if len(table_names) <= 1:
            return [
                self.profile_table(
                    database=database,
                    schema=schema,
                    table=table,
                    column_types=column_types_map.get(table),
                    discriminator_column=discriminator_map.get(table),
                )
                for table in table_names
            ]

        from concurrent.futures import ThreadPoolExecutor, as_completed

        max_workers = min(len(table_names), 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_table = {
                pool.submit(
                    self.profile_table,
                    database=database,
                    schema=schema,
                    table=table,
                    column_types=column_types_map.get(table),
                    discriminator_column=discriminator_map.get(table),
                ): table
                for table in table_names
            }
            results: dict[str, TableProfile] = {}
            for future in as_completed(future_to_table):
                table = future_to_table[future]
                results[table] = future.result()

        return [results[t] for t in table_names]

    def profile_relationships(
        self,
        database: str,
        schema: str,
        rel_specs: list[tuple[str, str, str, str]],
    ) -> list[RelationshipProfile]:
        """Profile FK fan-out distributions for the given relationships.

        Each spec is ``(parent_table, parent_column, child_table, child_column)``.
        Optional: profilers that don't implement it fall back to engine
        defaults (the profile-driven generator uses a uniform fan-out).
        """
        raise NotImplementedError

    def profile_conditioned_children(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, Any] | None = None,
    ) -> list[Any]:
        """Cross-table conditioning: child column stats bucketed by a PARENT
        attribute over the join. Each spec is ``(parent_table,
        parent_key_col, conditioning_col, child_table, child_fk_col)``.
        Optional: profilers that don't implement it simply skip conditioning.
        """
        raise NotImplementedError


# ---------------------------------------------------------------------------
# ProfileProvider — pluggable source of profiling statistics
# ---------------------------------------------------------------------------


class ProfileProvider(ABC):
    """Abstract source of table/relationship profiles for synthesis.

    The generation engine consumes profiles exclusively through this
    interface. The default implementation (:class:`ConnectorProfileProvider`)
    runs SynthLayer's aggregate SQL profilers, but an organization with an
    existing profiling/metadata system (data catalog, dbt artifacts,
    observability store, …) can implement this interface and return
    ``TableProfile`` / ``RelationshipProfile`` objects built from statistics
    it already has — no warehouse queries required.
    """

    @abstractmethod
    def get_table_profiles(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        column_types_map: dict[str, dict[str, str]] | None = None,
        discriminator_map: dict[str, str] | None = None,
    ) -> list[TableProfile]:
        """Return one TableProfile per requested table, in request order.

        discriminator_map (table -> column) requests per-group conditional
        statistics; providers that can't supply them may ignore the hint.
        """
        ...

    @abstractmethod
    def get_relationship_profiles(
        self,
        database: str,
        schema: str,
        rel_specs: list[tuple[str, str, str, str]],
    ) -> list[RelationshipProfile]:
        """Return fan-out profiles for ``(parent_table, parent_col, child_table, child_col)`` specs.

        May return fewer entries than specs (or an empty list) when fan-out
        statistics are unavailable; the engine falls back to uniform fan-out.
        """
        ...

    def get_conditioned_child_profiles(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, TableProfile] | None = None,
    ) -> list[Any]:
        """Cross-table conditioning profiles (ConditionedChildProfile).

        Each spec is ``(parent_table, parent_key_col, conditioning_col,
        child_table, child_fk_col)``. NON-abstract with an empty default so
        existing external providers keep working — returning [] simply
        disables cross-table conditioning.
        """
        return []


class ConnectorProfileProvider(ProfileProvider):
    """Default ProfileProvider backed by a connector's :class:`BaseProfiler`."""

    def __init__(self, profiler: BaseProfiler) -> None:
        self._profiler = profiler

    def get_table_profiles(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        column_types_map: dict[str, dict[str, str]] | None = None,
        discriminator_map: dict[str, str] | None = None,
    ) -> list[TableProfile]:
        """Return get table profiles.

        Args:
            database: str.
            schema: str.
            table_names: list[str].
            column_types_map: dict[str, dict[str, str]] | None.
            discriminator_map: dict[str, str] | None.

        Returns:
            'list[TableProfile]'.
        """
        return self._profiler.profile_tables(
            database=database,
            schema=schema,
            table_names=table_names,
            column_types_map=column_types_map,
            discriminator_map=discriminator_map,
        )

    def get_relationship_profiles(
        self,
        database: str,
        schema: str,
        rel_specs: list[tuple[str, str, str, str]],
    ) -> list[RelationshipProfile]:
        """Return get relationship profiles.

        Args:
            database: str.
            schema: str.
            rel_specs: 'list[tuple[str, str, str, str]]'.

        Returns:
            'list[RelationshipProfile]'.
        """
        if not rel_specs:
            return []
        try:
            return self._profiler.profile_relationships(
                database=database,
                schema=schema,
                rel_specs=rel_specs,
            )
        except NotImplementedError:
            return []

    def get_conditioned_child_profiles(
        self,
        database: str,
        schema: str,
        specs: list[tuple[str, str, str, str, str]],
        table_profiles: dict[str, TableProfile] | None = None,
    ) -> list[Any]:
        """Return get conditioned child profiles.

        Args:
            database: str.
            schema: str.
            specs: 'list[tuple[str, str, str, str, str]]'.
            table_profiles: 'dict[str, TableProfile] | None'.

        Returns:
            'list[Any]'.
        """
        if not specs:
            return []
        try:
            return self._profiler.profile_conditioned_children(
                database=database,
                schema=schema,
                specs=specs,
                table_profiles=table_profiles,
            )
        except NotImplementedError:
            return []


# ---------------------------------------------------------------------------
# SynthesisResult — shared output type
# ---------------------------------------------------------------------------


@dataclass
class SynthesisResult:
    """Output from a synthesizer's ``generate()`` method."""

    tables: dict[str, pd.DataFrame]  # table_name → generated synthetic DataFrame
    quality_score: float  # 0–100, from quality evaluation
    diagnostic_warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# BaseSynthesizer — synthetic data generation
# ---------------------------------------------------------------------------


class BaseSynthesizer(ABC):
    """Abstract interface for multi-table synthetic data generators.

    Concrete implementations (e.g. ``ProfileSynthesizer``) translate profiled
    metadata + sampled rows into synthetic DataFrames.  The API layer and
    orchestration code depend only on this interface, making it possible to
    swap synthesis engines without touching the rest of the pipeline.

    Lifecycle:
        1. ``__init__`` — receive dataset/relationship metadata and profiles.
        2. ``train``    — fit the model on real-data samples.
        3. ``generate`` — produce synthetic DataFrames.
    """

    @abstractmethod
    def __init__(
        self,
        datasets: list[Dataset],
        relationships: list[Relationship],
        profiles: list[TableProfile] | None = None,
    ) -> None: ...

    @abstractmethod
    def train(self, samples: list[TableSample]) -> None:
        """Fit the model on real-data samples.

        Implementations should delete / free the sample data after fitting
        to uphold the privacy guarantee (real rows are never retained).
        """
        ...

    @abstractmethod
    def generate(self, scale: float = 1.0) -> SynthesisResult:
        """Produce synthetic DataFrames at the given scale.

        Args:
            scale: Multiplier relative to training set size (1.0 = same count).

        Returns:
            SynthesisResult with tables, quality score, and any warnings.
        """
        ...
