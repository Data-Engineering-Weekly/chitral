"""Pure GenerationSpec compiler with deterministic structured diagnostics."""

from __future__ import annotations

import heapq
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.connectors.types import (
    base_type,
    is_boolean,
    is_datetime,
    is_json,
    is_numerical,
    is_string,
)
from app.generation.specs.canonical import canonical_bytes, content_hash
from app.generation.specs.diagnostics import (
    Diagnostic,
    DiagnosticSeverity,
    sort_diagnostics,
)
from app.generation.specs.domain import (
    BoundedLognormalDelay,
    ConstantDelay,
    CorrelationAction,
    EmpiricalDelay,
    EventDefinition,
    EventRepresentation,
    EventTimestampReference,
    FieldTimestampReference,
    GenerationMode,
    GenerationSpec,
    NotAfterConstraint,
    NotBeforeConstraint,
    OutputTableMapping,
    RelationalCycleStrategy,
    SameOrAfterConstraint,
    Transition,
    TransitionSelection,
    UniformDelay,
    WithinConstraint,
    WritePolicy,
)
from app.generation.specs.symbols import PathStatus, SemanticSymbolTable


@dataclass(frozen=True, slots=True)
class CompilerLimits:
    max_payload_bytes: int = 1_048_576
    max_string_length: int = 4096
    max_datasets: int = 50
    max_relationships: int = 200
    max_event_definitions: int = 100
    max_temporal_constraints: int = 200
    max_transitions: int = 200
    max_outputs: int = 20
    max_graph_nodes: int = 150
    max_graph_edges: int = 600
    max_duration_ms: int = 315_360_000_000
    max_occurrences: int = 10_000
    temporal_anchor_memory_limit_bytes: int = 268_435_456
    max_journey_expansion_rows: int = 1_000_000_000


@dataclass(frozen=True, slots=True)
class FieldSnapshot:
    name: str
    data_type: str
    is_primary_key: bool = False
    temporal_profile_available: bool = False


@dataclass(frozen=True, slots=True)
class DatasetSnapshot:
    id: str
    name: str
    fields: tuple[FieldSnapshot, ...]


@dataclass(frozen=True, slots=True)
class ColumnPairSnapshot:
    source_column: str
    target_column: str
    role: str = "join_key"


@dataclass(frozen=True, slots=True)
class RelationshipSnapshot:
    id: str
    source_dataset_id: str
    target_dataset_id: str
    column_pairs: tuple[ColumnPairSnapshot, ...]


@dataclass(frozen=True, slots=True)
class CompilerContext:
    datasets: tuple[DatasetSnapshot, ...]
    relationships: tuple[RelationshipSnapshot, ...]
    profile_refs: frozenset[tuple[str, str]]


class CompiledDataset(BaseModel):
    dataset_id: str
    source_name: str
    table_name: str
    field_names: tuple[str, ...]
    field_types: tuple[tuple[str, str], ...] = ()
    primary_key_fields: tuple[str, ...] = ()
    output_rows: int | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledRelationship(BaseModel):
    relationship_id: str
    source_dataset_id: str
    target_dataset_id: str
    column_pairs: tuple[tuple[str, str, str], ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledOutputTable(BaseModel):
    dataset_id: str
    table_name: str
    partition_columns: tuple[str, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledOutput(BaseModel):
    output_type: Literal["parquet", "lakehouse"]
    output_id: str
    destination_id: str | None = None
    namespace: str | None = None
    write_policy: WritePolicy = WritePolicy.CREATE
    tables: tuple[CompiledOutputTable, ...]

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledEventDefinition(BaseModel):
    event_id: str
    dataset_id: str
    representation: EventRepresentation
    timestamp_column: str
    timestamp_semantics: str
    actor_dataset_id: str
    actor_key_pairs: tuple[tuple[str, str], ...]
    actor_relationship_path: tuple[str, ...]
    correlation_columns: tuple[str, ...]
    discriminator: tuple[str, str | int | float | bool] | None
    min_occurrences: int
    max_occurrences: int

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledTemporalConstraint(BaseModel):
    constraint_id: str
    rule_type: str
    anchor_ref: str
    target_ref: str
    minimum_delay_ms: int
    maximum_delay_ms: int
    null_behavior: str
    anchor_timestamp_semantics: str = "instant_utc"
    target_timestamp_semantics: str = "instant_utc"

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledDelayDistribution(BaseModel):
    distribution_type: Literal["constant", "uniform", "empirical_quantiles", "bounded_lognormal"]
    minimum_delay_ms: int
    maximum_delay_ms: int
    constant_ms: int | None = None
    empirical_quantiles: tuple[tuple[float, int], ...] = ()
    lognormal_mu: float | None = None
    lognormal_sigma: float | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledCorrelationRule(BaseModel):
    column: str
    action: CorrelationAction

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompiledTransition(BaseModel):
    transition_id: str
    from_event_id: str
    to_event_id: str
    probability: float
    selection: TransitionSelection
    group_id: str | None
    delay: CompiledDelayDistribution
    minimum_occurrences: int
    maximum_occurrences: int
    actor_action: CorrelationAction
    correlation_rules: tuple[CompiledCorrelationRule, ...]
    is_self_transition: bool

    model_config = ConfigDict(extra="forbid", frozen=True)


class RelationalDependencyEdge(BaseModel):
    edge_type: Literal["relational"] = "relational"
    edge_id: str
    source_node_id: str
    target_node_id: str

    model_config = ConfigDict(extra="forbid", frozen=True)


class TemporalDependencyEdge(BaseModel):
    edge_type: Literal["temporal"] = "temporal"
    edge_id: str
    source_node_id: str
    target_node_id: str
    rule_type: str

    model_config = ConfigDict(extra="forbid", frozen=True)


class DependencyView(BaseModel):
    relational_nodes: tuple[str, ...] = ()
    relational_edges: tuple[RelationalDependencyEdge, ...] = ()
    temporal_nodes: tuple[str, ...] = ()
    temporal_edges: tuple[TemporalDependencyEdge, ...] = ()
    temporal_order: tuple[str, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)


class TemporalStatePlan(BaseModel):
    estimated_anchor_rows: int | None = None
    estimated_anchor_bytes: int | None = None
    memory_limit_bytes: int = 268_435_456
    strategy: Literal["none", "memory", "sqlite_spill"] = "none"

    model_config = ConfigDict(extra="forbid", frozen=True)


class JourneyStatePlan(BaseModel):
    event_order: tuple[str, ...] = ()
    estimated_maximum_rows: int | None = None
    maximum_expansion_rows: int = 1_000_000_000
    collision_dataset_ids: tuple[str, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)


class GenerationPlan(BaseModel):
    schema_version: int = 1
    spec_hash: str
    mode: GenerationMode
    profile_id: str
    profile_version: str
    privacy_policy_ref: str = "unknown"
    datasets: tuple[CompiledDataset, ...]
    relationships: tuple[CompiledRelationship, ...]
    relational_order: tuple[str, ...]
    events: tuple[CompiledEventDefinition, ...] = ()
    temporal_constraints: tuple[CompiledTemporalConstraint, ...] = ()
    dependency_view: DependencyView = DependencyView()
    temporal_state: TemporalStatePlan = TemporalStatePlan()
    transitions: tuple[CompiledTransition, ...] = ()
    journey_state: JourneyStatePlan = JourneyStatePlan()
    outputs: tuple[CompiledOutput, ...] = ()
    event_ids: tuple[str, ...]
    temporal_rule_ids: tuple[str, ...]
    transition_ids: tuple[str, ...]
    output_ids: tuple[str, ...]
    estimated_rows: int | None
    graph_nodes: int
    graph_edges: int
    cycle_strategy: RelationalCycleStrategy

    model_config = ConfigDict(extra="forbid", frozen=True)


class CompilationResult(BaseModel):
    plan: GenerationPlan | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    valid: bool = False

    model_config = ConfigDict(extra="forbid", frozen=True)


def _error(
    code: str,
    message: str,
    path: str,
    **details: str | int | float | bool | None,
) -> Diagnostic:
    return Diagnostic(code=code, message=message, path=path, details=details)


def _warning(code: str, message: str, path: str) -> Diagnostic:
    return Diagnostic(
        code=code,
        message=message,
        path=path,
        severity=DiagnosticSeverity.WARNING,
    )


def _collection_limit_diagnostics(
    specification: GenerationSpec,
    limits: CompilerLimits,
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    checks = (
        ("datasets", len(specification.datasets), limits.max_datasets),
        ("relationships", len(specification.relationships), limits.max_relationships),
        ("event_definitions", len(specification.event_definitions), limits.max_event_definitions),
        (
            "temporal_constraints",
            len(specification.temporal_constraints),
            limits.max_temporal_constraints,
        ),
        ("transitions", len(specification.transitions), limits.max_transitions),
        ("outputs", len(specification.outputs), limits.max_outputs),
    )
    for path, actual, maximum in checks:
        if actual > maximum:
            diagnostics.append(
                _error(
                    "COLLECTION_LIMIT_EXCEEDED",
                    f"{path} exceeds the configured limit.",
                    path,
                    actual=actual,
                    maximum=maximum,
                )
            )

    nodes = len(specification.datasets) + len(specification.event_definitions)
    edges = (
        len(specification.relationships)
        + len(specification.temporal_constraints)
        + len(specification.transitions)
    )
    if nodes > limits.max_graph_nodes:
        diagnostics.append(
            _error(
                "GRAPH_NODE_LIMIT_EXCEEDED",
                "Specification graph exceeds the configured node limit.",
                "",
                actual=nodes,
                maximum=limits.max_graph_nodes,
            )
        )
    if edges > limits.max_graph_edges:
        diagnostics.append(
            _error(
                "GRAPH_EDGE_LIMIT_EXCEEDED",
                "Specification graph exceeds the configured edge limit.",
                "",
                actual=edges,
                maximum=limits.max_graph_edges,
            )
        )
    return diagnostics


def _walk_strings(value: object, path: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, str):
        found.append((path, value))
    elif isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            found.extend(_walk_strings(item, child))
    elif isinstance(value, (tuple, list)):
        for index, item in enumerate(value):
            found.extend(_walk_strings(item, f"{path}[{index}]"))
    return found


def _duration_values(specification: GenerationSpec) -> list[tuple[str, int]]:
    values: list[tuple[str, int]] = []
    for index, rule in enumerate(specification.temporal_constraints):
        if isinstance(rule, (NotBeforeConstraint, WithinConstraint)):
            values.append((f"temporal_constraints[{index}].min_delay_ms", rule.min_delay_ms))
        if isinstance(rule, (NotAfterConstraint, WithinConstraint)):
            values.append((f"temporal_constraints[{index}].max_delay_ms", rule.max_delay_ms))
    for index, transition in enumerate(specification.transitions):
        delay = transition.delay_distribution
        prefix = f"transitions[{index}].delay_distribution"
        if isinstance(delay, ConstantDelay):
            values.append((f"{prefix}.value_ms", delay.value_ms))
        elif isinstance(delay, (UniformDelay, EmpiricalDelay, BoundedLognormalDelay)):
            values.extend(((f"{prefix}.min_ms", delay.min_ms), (f"{prefix}.max_ms", delay.max_ms)))
    return values


def _stable_topological_order(
    node_ids: set[str],
    edges: list[tuple[str, str]],
) -> tuple[str, ...] | None:
    """Return a stable Kahn order in O((V + E) log V) time.

    The heap cost is intentional: lexicographic tie-breaking makes plans
    deterministic across database row order and Python processes.
    """
    children: dict[str, set[str]] = defaultdict(set)
    indegree = {node_id: 0 for node_id in node_ids}
    for source, target in edges:
        if target not in children[source]:
            children[source].add(target)
            indegree[target] += 1
    ready = [node_id for node_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    result: list[str] = []
    while ready:
        node_id = heapq.heappop(ready)
        result.append(node_id)
        for child in sorted(children[node_id]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    return tuple(result) if len(result) == len(node_ids) else None


def _reference_key(reference: EventTimestampReference | FieldTimestampReference) -> str:
    if isinstance(reference, EventTimestampReference):
        return f"event:{reference.event_id}"
    return f"field:{reference.dataset_id}:{reference.column}"


def _discriminator_value_matches(data_type: str, value: str | int | float | bool) -> bool:
    if is_string(data_type):
        return isinstance(value, str)
    if is_boolean(data_type):
        return isinstance(value, bool)
    if is_numerical(data_type):
        if isinstance(value, bool):
            return False
        if base_type(data_type) in {"INTEGER", "BIGINT", "INT"}:
            return isinstance(value, int)
        return isinstance(value, (int, float))
    return False


def _timestamp_semantics(data_type: str) -> str:
    return "date_midnight_utc" if base_type(data_type) == "DATE" else "instant_utc"


def _reference_timestamp_semantics(
    reference: EventTimestampReference | FieldTimestampReference,
    events_by_id: Mapping[str, EventDefinition],
    symbols: SemanticSymbolTable,
) -> str:
    if isinstance(reference, EventTimestampReference):
        event = events_by_id.get(reference.event_id)
        field = (
            symbols.field(event.dataset_id, event.timestamp_column) if event is not None else None
        )
    else:
        field = symbols.field(reference.dataset_id, reference.column)
    return _timestamp_semantics(field.data_type) if field is not None else "unresolved"


def _temporal_state_plan(
    specification: GenerationSpec,
    compiled_events: list[CompiledEventDefinition],
    memory_limit_bytes: int,
) -> TemporalStatePlan:
    if not specification.temporal_constraints:
        return TemporalStatePlan(memory_limit_bytes=memory_limit_bytes)
    rows_by_dataset = {item.dataset_id: item.output_rows for item in specification.datasets}
    events = {item.event_id: item for item in compiled_events}
    estimated_rows = 0
    estimated_bytes = 0
    unknown = False
    for reference in {_reference_key(rule.anchor) for rule in specification.temporal_constraints}:
        if reference.startswith("event:"):
            event = events.get(reference.removeprefix("event:"))
            if event is None:
                unknown = True
                continue
            dataset_id = event.dataset_id
            key_count = len(event.actor_key_pairs) + len(event.correlation_columns)
        else:
            _, dataset_id, _ = reference.split(":", 2)
            key_count = 1
        rows = rows_by_dataset.get(dataset_id)
        if rows is None:
            unknown = True
            continue
        estimated_rows += rows
        estimated_bytes += rows * (24 + 32 * max(key_count, 1))
    return TemporalStatePlan(
        estimated_anchor_rows=None if unknown else estimated_rows,
        estimated_anchor_bytes=None if unknown else estimated_bytes,
        memory_limit_bytes=memory_limit_bytes,
        strategy=("sqlite_spill" if unknown or estimated_bytes > memory_limit_bytes else "memory"),
    )


def _constraint_interval(
    rule: NotBeforeConstraint | NotAfterConstraint | WithinConstraint | SameOrAfterConstraint,
    maximum_horizon_ms: int,
) -> tuple[int, int]:
    if isinstance(rule, NotBeforeConstraint):
        return rule.min_delay_ms, maximum_horizon_ms
    if isinstance(rule, NotAfterConstraint):
        return 0, rule.max_delay_ms
    if isinstance(rule, WithinConstraint):
        return rule.min_delay_ms, rule.max_delay_ms
    return 0, maximum_horizon_ms


def _compiled_delay(
    transition: Transition,
    *,
    feasible_minimum_ms: int,
    feasible_maximum_ms: int,
) -> CompiledDelayDistribution:
    delay = transition.delay_distribution
    if isinstance(delay, ConstantDelay):
        return CompiledDelayDistribution(
            distribution_type="constant",
            minimum_delay_ms=feasible_minimum_ms,
            maximum_delay_ms=feasible_maximum_ms,
            constant_ms=delay.value_ms,
        )
    if isinstance(delay, UniformDelay):
        return CompiledDelayDistribution(
            distribution_type="uniform",
            minimum_delay_ms=feasible_minimum_ms,
            maximum_delay_ms=feasible_maximum_ms,
        )
    if isinstance(delay, EmpiricalDelay):
        return CompiledDelayDistribution(
            distribution_type="empirical_quantiles",
            minimum_delay_ms=feasible_minimum_ms,
            maximum_delay_ms=feasible_maximum_ms,
            empirical_quantiles=tuple(
                (float(point.quantile), point.delay_ms) for point in delay.quantiles
            ),
        )
    return CompiledDelayDistribution(
        distribution_type="bounded_lognormal",
        minimum_delay_ms=feasible_minimum_ms,
        maximum_delay_ms=feasible_maximum_ms,
        lognormal_mu=delay.mu,
        lognormal_sigma=delay.sigma,
    )


def _journey_row_estimate(
    specification: GenerationSpec,
    event_order: tuple[str, ...],
) -> int | None:
    """Return a conservative expanded-row bound for known table row counts."""

    rows_by_dataset = {item.dataset_id: item.output_rows for item in specification.datasets}
    events = {item.id: item for item in specification.event_definitions}
    if any(rows_by_dataset.get(event.dataset_id) is None for event in events.values()):
        return None
    counts = {
        event_id: int(rows_by_dataset[events[event_id].dataset_id] or 0) for event_id in event_order
    }
    outbound: dict[str, list[Transition]] = defaultdict(list)
    self_transitions: dict[str, Transition] = {}
    for transition in specification.transitions:
        if transition.from_event_id == transition.to_event_id:
            self_transitions[transition.from_event_id] = transition
        else:
            outbound[transition.from_event_id].append(transition)
    total = 0
    for event_id in event_order:
        count = counts[event_id]
        self_transition = self_transitions.get(event_id)
        if self_transition is not None and self_transition.occurrence is not None:
            count *= 1 + self_transition.occurrence.max_occurrences
        counts[event_id] = count
        total += count
        for transition in outbound[event_id]:
            maximum = (
                transition.occurrence.max_occurrences if transition.occurrence is not None else 1
            )
            counts[transition.to_event_id] += count * maximum
    return total


def _propagated_interval_diagnostics(
    *,
    node_ids: set[str],
    edges: list[tuple[str, str, int, int]],
    topological_order: tuple[str, ...],
    maximum_horizon_ms: int,
) -> list[Diagnostic]:
    """Intersect bounds for every reachable ancestor without recursion.

    The saturated per-ancestor maps make multi-path contradictions explicit.
    Worst-case cost is O(VE), bounded by the configured Phase 2 graph limits.
    """
    outgoing: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
    for source, target, lower, upper in edges:
        outgoing[source].append((target, lower, upper))
    for values in outgoing.values():
        values.sort(key=lambda item: (item[0], item[1], item[2]))

    intervals: dict[str, dict[str, tuple[int, int]]] = {
        node_id: {node_id: (0, 0)} for node_id in node_ids
    }
    diagnostics: list[Diagnostic] = []
    contradictions: set[tuple[str, str]] = set()
    for source in topological_order:
        for target, edge_lower, edge_upper in outgoing[source]:
            for ancestor, (path_lower, path_upper) in sorted(intervals[source].items()):
                candidate = (
                    path_lower + edge_lower,
                    min(maximum_horizon_ms, path_upper + edge_upper),
                )
                existing = intervals[target].get(ancestor)
                merged = (
                    candidate
                    if existing is None
                    else (max(existing[0], candidate[0]), min(existing[1], candidate[1]))
                )
                intervals[target][ancestor] = merged
                if merged[0] > merged[1] and (ancestor, target) not in contradictions:
                    contradictions.add((ancestor, target))
                    diagnostics.append(
                        _error(
                            "TEMPORAL_CONSTRAINT_CONTRADICTION",
                            "Propagated temporal constraints produce an empty interval.",
                            "temporal_constraints",
                            anchor=ancestor,
                            target=target,
                            minimum=merged[0],
                            maximum=merged[1],
                        )
                    )
    return diagnostics


def compile_spec(
    specification: GenerationSpec,
    context: CompilerContext,
    limits: CompilerLimits | None = None,
) -> CompilationResult:
    """Resolve an immutable specification against an immutable metadata snapshot."""
    active_limits = limits or CompilerLimits()
    diagnostics = _collection_limit_diagnostics(specification, active_limits)
    payload_size = len(canonical_bytes(specification))
    if payload_size > active_limits.max_payload_bytes:
        diagnostics.append(
            _error(
                "SPEC_PAYLOAD_TOO_LARGE",
                "Canonical specification payload exceeds the configured limit.",
                "",
                actual=payload_size,
                maximum=active_limits.max_payload_bytes,
            )
        )
    for path, value in _walk_strings(specification.model_dump(mode="python")):
        if len(value) > active_limits.max_string_length:
            diagnostics.append(
                _error(
                    "STRING_LIMIT_EXCEEDED",
                    "String exceeds the configured limit.",
                    path,
                    actual=len(value),
                    maximum=active_limits.max_string_length,
                )
            )
    for path, duration in _duration_values(specification):
        if duration > active_limits.max_duration_ms:
            diagnostics.append(
                _error(
                    "DURATION_LIMIT_EXCEEDED",
                    "Duration exceeds the configured horizon.",
                    path,
                    actual=duration,
                    maximum=active_limits.max_duration_ms,
                )
            )

    for index, event in enumerate(specification.event_definitions):
        if event.occurrence.max_occurrences > active_limits.max_occurrences:
            diagnostics.append(
                _error(
                    "OCCURRENCE_LIMIT_EXCEEDED",
                    "Event occurrence bound exceeds the configured limit.",
                    f"event_definitions[{index}].occurrence.max_occurrences",
                    actual=event.occurrence.max_occurrences,
                    maximum=active_limits.max_occurrences,
                )
            )
    for index, transition in enumerate(specification.transitions):
        if (
            transition.occurrence is not None
            and transition.occurrence.max_occurrences > active_limits.max_occurrences
        ):
            diagnostics.append(
                _error(
                    "OCCURRENCE_LIMIT_EXCEEDED",
                    "Transition occurrence bound exceeds the configured limit.",
                    f"transitions[{index}].occurrence.max_occurrences",
                    actual=transition.occurrence.max_occurrences,
                    maximum=active_limits.max_occurrences,
                )
            )

    profile_key = (specification.profile_ref.id, specification.profile_ref.version)
    if profile_key not in context.profile_refs:
        diagnostics.append(
            _error(
                "PROFILE_NOT_FOUND",
                "The referenced immutable profile version is unavailable.",
                "profile_ref",
            )
        )

    datasets_by_id = {item.id: item for item in context.datasets}
    relationships_by_id = {item.id: item for item in context.relationships}
    selected_ids = {item.dataset_id for item in specification.datasets}
    compiled_datasets: list[CompiledDataset] = []
    field_names_by_dataset: dict[str, set[str]] = {}
    for index, selected in enumerate(specification.datasets):
        snapshot = datasets_by_id.get(selected.dataset_id)
        if snapshot is None:
            diagnostics.append(
                _error(
                    "DATASET_NOT_FOUND",
                    "A selected dataset is unavailable.",
                    f"datasets[{index}].dataset_id",
                    dataset_id=selected.dataset_id,
                )
            )
            continue
        field_names = {field.name for field in snapshot.fields}
        field_names_by_dataset[selected.dataset_id] = field_names
        compiled_datasets.append(
            CompiledDataset(
                dataset_id=selected.dataset_id,
                source_name=snapshot.name,
                table_name=selected.table_name,
                field_names=tuple(sorted(field_names)),
                field_types=tuple(
                    sorted((field.name, field.data_type) for field in snapshot.fields)
                ),
                primary_key_fields=tuple(
                    sorted(field.name for field in snapshot.fields if field.is_primary_key)
                ),
                output_rows=selected.output_rows,
            )
        )

    compiled_outputs: list[CompiledOutput] = []
    compiled_datasets_by_id = {item.dataset_id: item for item in compiled_datasets}
    for output_index, output in enumerate(specification.outputs):
        path = f"outputs[{output_index}]"
        mappings = output.tables or tuple(
            OutputTableMapping(
                dataset_id=dataset.dataset_id,
                table_name=dataset.table_name,
                partition_columns=(),
            )
            for dataset in compiled_datasets
        )
        compiled_mappings: list[CompiledOutputTable] = []
        seen_dataset_ids: set[str] = set()
        seen_table_names: set[str] = set()
        for mapping_index, mapping in enumerate(mappings):
            mapping_path = f"{path}.tables[{mapping_index}]"
            dataset_id = mapping.dataset_id
            table_name = mapping.table_name
            partition_columns = tuple(mapping.partition_columns)
            dataset = compiled_datasets_by_id.get(dataset_id)
            if dataset is None:
                diagnostics.append(
                    _error(
                        "OUTPUT_DATASET_NOT_FOUND",
                        "Output mapping dataset is unavailable.",
                        f"{mapping_path}.dataset_id",
                    )
                )
                continue
            folded_name = table_name.casefold()
            if dataset_id in seen_dataset_ids or folded_name in seen_table_names:
                diagnostics.append(
                    _error(
                        "OUTPUT_MAPPING_COLLISION",
                        "Output mappings must use each dataset and table name once.",
                        mapping_path,
                    )
                )
                continue
            for partition_index, column in enumerate(partition_columns):
                if column not in dataset.field_names:
                    diagnostics.append(
                        _error(
                            "FIELD_NOT_FOUND",
                            "Output partition field is unavailable.",
                            f"{mapping_path}.partition_columns[{partition_index}]",
                        )
                    )
            seen_dataset_ids.add(dataset_id)
            seen_table_names.add(folded_name)
            compiled_mappings.append(
                CompiledOutputTable(
                    dataset_id=dataset_id,
                    table_name=table_name,
                    partition_columns=partition_columns,
                )
            )
        if set(compiled_datasets_by_id) != seen_dataset_ids:
            diagnostics.append(
                _error(
                    "OUTPUT_TABLE_SET_INCOMPLETE",
                    "Output must map every selected physical table exactly once.",
                    f"{path}.tables",
                )
            )
        compiled_outputs.append(
            CompiledOutput(
                output_type=output.output_type,
                output_id=output.id,
                destination_id=getattr(output, "destination_id", None),
                namespace=getattr(output, "namespace", None),
                write_policy=getattr(output, "write_policy", WritePolicy.CREATE),
                tables=tuple(sorted(compiled_mappings, key=lambda item: item.dataset_id)),
            )
        )

    compiled_relationships: list[CompiledRelationship] = []
    resolved_relationships: list[RelationshipSnapshot] = []
    relational_edges: list[tuple[str, str]] = []
    for index, relationship_selection in enumerate(specification.relationships):
        relationship_snapshot = relationships_by_id.get(relationship_selection.id)
        path = f"relationships[{index}]"
        if relationship_snapshot is None:
            diagnostics.append(
                _error("RELATIONSHIP_NOT_FOUND", "A relationship is unavailable.", f"{path}.id")
            )
            continue
        if (
            relationship_snapshot.source_dataset_id != relationship_selection.source_dataset_id
            or relationship_snapshot.target_dataset_id != relationship_selection.target_dataset_id
        ):
            diagnostics.append(
                _error(
                    "RELATIONSHIP_ENDPOINT_MISMATCH",
                    "Relationship endpoints do not match the immutable reference.",
                    path,
                )
            )
            continue
        if (
            not {
                relationship_snapshot.source_dataset_id,
                relationship_snapshot.target_dataset_id,
            }
            <= selected_ids
        ):
            diagnostics.append(
                _error(
                    "RELATIONSHIP_OUTSIDE_SELECTION",
                    "Relationship endpoints must both be selected datasets.",
                    path,
                )
            )
            continue
        for pair_index, pair in enumerate(relationship_snapshot.column_pairs):
            source_fields = field_names_by_dataset.get(
                relationship_snapshot.source_dataset_id,
                set(),
            )
            target_fields = field_names_by_dataset.get(
                relationship_snapshot.target_dataset_id,
                set(),
            )
            if pair.source_column not in source_fields:
                diagnostics.append(
                    _error(
                        "FIELD_NOT_FOUND",
                        "Relationship source field is unavailable.",
                        f"{path}.column_pairs[{pair_index}].source_column",
                    )
                )
            if pair.target_column not in target_fields:
                diagnostics.append(
                    _error(
                        "FIELD_NOT_FOUND",
                        "Relationship target field is unavailable.",
                        f"{path}.column_pairs[{pair_index}].target_column",
                    )
                )
        compiled_relationships.append(
            CompiledRelationship(
                relationship_id=relationship_snapshot.id,
                source_dataset_id=relationship_snapshot.source_dataset_id,
                target_dataset_id=relationship_snapshot.target_dataset_id,
                column_pairs=tuple(
                    (pair.source_column, pair.target_column, pair.role)
                    for pair in relationship_snapshot.column_pairs
                ),
            )
        )
        resolved_relationships.append(relationship_snapshot)
        relational_edges.append(
            (
                relationship_snapshot.source_dataset_id,
                relationship_snapshot.target_dataset_id,
            )
        )

    relational_order = _stable_topological_order(set(selected_ids), relational_edges)
    if relational_order is None:
        if specification.relationship_policy.cycle_strategy is RelationalCycleStrategy.REJECT:
            diagnostics.append(
                _error(
                    "RELATIONAL_CYCLE_UNSUPPORTED",
                    "Relational cycle requires an explicit supported cycle strategy.",
                    "relationships",
                )
            )
        else:
            ordered = sorted(
                specification.datasets,
                key=lambda item: (
                    item.ordinal if item.ordinal is not None else 1_000_000,
                    item.dataset_id,
                ),
            )
            relational_order = tuple(item.dataset_id for item in ordered)
            diagnostics.append(
                _warning(
                    "LEGACY_RELATIONAL_CYCLE_ORDER",
                    "Relational cycle uses legacy request order for compatibility.",
                    "relationships",
                )
            )

    symbols = SemanticSymbolTable.build(context.datasets, resolved_relationships)

    events_by_id = {event.id: event for event in specification.event_definitions}
    compiled_events: list[CompiledEventDefinition] = []
    for index, event in enumerate(specification.event_definitions):
        path = f"event_definitions[{index}]"
        fields = field_names_by_dataset.get(event.dataset_id)
        if event.dataset_id not in selected_ids or fields is None:
            diagnostics.append(
                _error(
                    "EVENT_DATASET_NOT_FOUND",
                    "Event dataset must be selected and resolvable.",
                    f"{path}.dataset_id",
                )
            )
            continue
        expected_discriminator = event.representation is EventRepresentation.DISCRIMINATOR
        if expected_discriminator != (event.discriminator is not None):
            diagnostics.append(
                _error(
                    "INVALID_EVENT_REPRESENTATION",
                    "Event representation and discriminator metadata conflict.",
                    path,
                )
            )
        timestamp_field = symbols.field(event.dataset_id, event.timestamp_column)
        if timestamp_field is None:
            diagnostics.append(
                _error(
                    "FIELD_NOT_FOUND",
                    "Event timestamp field is unavailable.",
                    f"{path}.timestamp_column",
                    field=event.timestamp_column,
                )
            )
            timestamp_semantics = "unresolved"
        elif not is_datetime(timestamp_field.data_type):
            diagnostics.append(
                _error(
                    "INVALID_TIMESTAMP_TYPE",
                    "Event timestamp must use a normalized date or timestamp type.",
                    f"{path}.timestamp_column",
                    data_type=timestamp_field.data_type,
                )
            )
            timestamp_semantics = "unresolved"
        else:
            timestamp_semantics = _timestamp_semantics(timestamp_field.data_type)
            if not timestamp_field.temporal_profile_available:
                diagnostics.append(
                    _warning(
                        "TIMESTAMP_PROFILE_FALLBACK_REQUIRED",
                        "Timestamp distribution is unavailable; Phase 3 must use its "
                        "documented bounded fallback.",
                        f"{path}.timestamp_column",
                    )
                )

        for field_name in event.actor.event_key_columns:
            if symbols.field(event.dataset_id, field_name) is None:
                diagnostics.append(
                    _error(
                        "FIELD_NOT_FOUND",
                        "Event actor key field is unavailable.",
                        f"{path}.actor.event_key_columns",
                        field=field_name,
                    )
                )
        for field_name in event.correlation_columns:
            correlation_field = symbols.field(event.dataset_id, field_name)
            if correlation_field is None:
                diagnostics.append(
                    _error(
                        "FIELD_NOT_FOUND",
                        "Event correlation field is unavailable.",
                        f"{path}.correlation_columns",
                        field=field_name,
                    )
                )
            elif is_json(correlation_field.data_type) or not any(
                predicate(correlation_field.data_type)
                for predicate in (is_string, is_numerical, is_boolean, is_datetime)
            ):
                diagnostics.append(
                    _error(
                        "INVALID_CORRELATION_TYPE",
                        "Correlation fields must use a normalized scalar type.",
                        f"{path}.correlation_columns",
                        field=field_name,
                        data_type=correlation_field.data_type,
                    )
                )

        discriminator_value: tuple[str, str | int | float | bool] | None = None
        if event.discriminator is not None:
            discriminator_field = symbols.field(event.dataset_id, event.discriminator.column)
            if discriminator_field is None:
                diagnostics.append(
                    _error(
                        "FIELD_NOT_FOUND",
                        "Event discriminator field is unavailable.",
                        f"{path}.discriminator.column",
                        field=event.discriminator.column,
                    )
                )
            elif not _discriminator_value_matches(
                discriminator_field.data_type,
                event.discriminator.value,
            ):
                diagnostics.append(
                    _error(
                        "DISCRIMINATOR_VALUE_TYPE_MISMATCH",
                        "Discriminator value is incompatible with the normalized column type.",
                        f"{path}.discriminator.value",
                        data_type=discriminator_field.data_type,
                    )
                )
            discriminator_value = (event.discriminator.column, event.discriminator.value)

        actor_fields = field_names_by_dataset.get(event.actor.entity_dataset_id)
        actor_dataset_selected = event.actor.entity_dataset_id in selected_ids
        if actor_fields is None or not actor_dataset_selected:
            diagnostics.append(
                _error(
                    "ACTOR_DATASET_NOT_FOUND",
                    "Actor dataset must be selected and resolvable.",
                    f"{path}.actor.entity_dataset_id",
                )
            )
        else:
            for field_name in event.actor.entity_key_columns:
                if field_name not in actor_fields:
                    diagnostics.append(
                        _error(
                            "FIELD_NOT_FOUND",
                            "Actor key field is unavailable.",
                            f"{path}.actor.entity_key_columns",
                            field=field_name,
                        )
                    )

        actor_path = symbols.unique_relational_path(
            event.actor.entity_dataset_id,
            event.dataset_id,
            selected_dataset_ids=selected_ids,
            topological_order=relational_order,
        )
        if actor_path.status is PathStatus.MISSING:
            diagnostics.append(
                _error(
                    "ACTOR_RELATIONAL_PATH_MISSING",
                    "Actor dataset has no directed relational path to the event dataset.",
                    f"{path}.actor",
                )
            )
        elif actor_path.status is PathStatus.AMBIGUOUS:
            diagnostics.append(
                _error(
                    "ACTOR_RELATIONAL_PATH_AMBIGUOUS",
                    "Actor dataset has multiple relational paths to the event dataset.",
                    f"{path}.actor",
                )
            )
        elif actor_path.status is PathStatus.CYCLIC:
            diagnostics.append(
                _error(
                    "ACTOR_RELATIONAL_PATH_UNRESOLVED",
                    "Actor path cannot be resolved through a cyclic relational graph.",
                    f"{path}.actor",
                )
            )
        elif actor_path.status is PathStatus.SAME_DATASET:
            if event.actor.entity_key_columns != event.actor.event_key_columns:
                diagnostics.append(
                    _error(
                        "ACTOR_KEY_MAPPING_MISMATCH",
                        "Same-dataset actor mappings must reference the same ordered keys.",
                        f"{path}.actor",
                    )
                )
        else:
            first = actor_path.relationships[0]
            last = actor_path.relationships[-1]
            source_keys = tuple(
                pair.source_column for pair in first.column_pairs if pair.role == "join_key"
            )
            event_keys = tuple(
                pair.target_column for pair in last.column_pairs if pair.role == "join_key"
            )
            if (
                source_keys != event.actor.entity_key_columns
                or event_keys != event.actor.event_key_columns
            ):
                diagnostics.append(
                    _error(
                        "ACTOR_KEY_MAPPING_MISMATCH",
                        "Actor keys must match the ordered join keys at the relational path ends.",
                        f"{path}.actor",
                    )
                )

        compiled_events.append(
            CompiledEventDefinition(
                event_id=event.id,
                dataset_id=event.dataset_id,
                representation=event.representation,
                timestamp_column=event.timestamp_column,
                timestamp_semantics=timestamp_semantics,
                actor_dataset_id=event.actor.entity_dataset_id,
                actor_key_pairs=tuple(
                    zip(
                        event.actor.entity_key_columns,
                        event.actor.event_key_columns,
                        strict=True,
                    )
                ),
                actor_relationship_path=tuple(item.id for item in actor_path.relationships),
                correlation_columns=tuple(sorted(event.correlation_columns)),
                discriminator=discriminator_value,
                min_occurrences=event.occurrence.min_occurrences,
                max_occurrences=event.occurrence.max_occurrences,
            )
        )

    temporal_bounds: dict[tuple[str, str], tuple[int, int]] = {}
    temporal_edges: list[tuple[str, str]] = []
    temporal_weighted_edges: list[tuple[str, str, int, int]] = []
    compiled_temporal_constraints: list[CompiledTemporalConstraint] = []
    temporal_node_ids = {f"event:{event_id}" for event_id in events_by_id}
    for index, rule in enumerate(specification.temporal_constraints):
        path = f"temporal_constraints[{index}]"
        for side, reference in (("anchor", rule.anchor), ("target", rule.target)):
            if isinstance(reference, EventTimestampReference):
                if reference.event_id not in events_by_id:
                    diagnostics.append(
                        _error(
                            "EVENT_NOT_FOUND",
                            "Temporal reference points to an unavailable event.",
                            f"{path}.{side}.event_id",
                        )
                    )
            else:
                field = symbols.field(reference.dataset_id, reference.column)
                if reference.dataset_id not in selected_ids or field is None:
                    diagnostics.append(
                        _error(
                            "FIELD_NOT_FOUND",
                            "Temporal reference points to an unavailable selected field.",
                            f"{path}.{side}",
                        )
                    )
                elif not is_datetime(field.data_type):
                    diagnostics.append(
                        _error(
                            "INVALID_TIMESTAMP_TYPE",
                            "Temporal field references require a date or timestamp type.",
                            f"{path}.{side}",
                            data_type=field.data_type,
                        )
                    )
        anchor_key = _reference_key(rule.anchor)
        target_key = _reference_key(rule.target)
        temporal_node_ids.update((anchor_key, target_key))
        lower, upper = _constraint_interval(rule, active_limits.max_duration_ms)
        key = (anchor_key, target_key)
        existing_lower, existing_upper = temporal_bounds.get(
            key,
            (0, active_limits.max_duration_ms),
        )
        temporal_bounds[key] = (max(existing_lower, lower), min(existing_upper, upper))
        temporal_edges.append(key)
        temporal_weighted_edges.append((anchor_key, target_key, lower, upper))
        compiled_temporal_constraints.append(
            CompiledTemporalConstraint(
                constraint_id=rule.id,
                rule_type=rule.rule_type,
                anchor_ref=anchor_key,
                target_ref=target_key,
                minimum_delay_ms=lower,
                maximum_delay_ms=upper,
                null_behavior=rule.null_behavior.value,
                anchor_timestamp_semantics=_reference_timestamp_semantics(
                    rule.anchor,
                    events_by_id,
                    symbols,
                ),
                target_timestamp_semantics=_reference_timestamp_semantics(
                    rule.target,
                    events_by_id,
                    symbols,
                ),
            )
        )
    for (anchor, target), (lower, upper) in sorted(temporal_bounds.items()):
        if lower > upper:
            diagnostics.append(
                _error(
                    "TEMPORAL_CONSTRAINT_CONTRADICTION",
                    "Temporal constraints produce an empty delay interval.",
                    "temporal_constraints",
                    anchor=anchor,
                    target=target,
                    minimum=lower,
                    maximum=upper,
                )
            )

    temporal_order = _stable_topological_order(temporal_node_ids, temporal_edges)
    if temporal_order is None:
        diagnostics.append(
            _error(
                "TEMPORAL_CYCLE_UNSUPPORTED",
                "Temporal dependency graph must be acyclic.",
                "temporal_constraints",
            )
        )
        temporal_order = ()
    else:
        diagnostics.extend(
            _propagated_interval_diagnostics(
                node_ids=temporal_node_ids,
                edges=temporal_weighted_edges,
                topological_order=temporal_order,
                maximum_horizon_ms=active_limits.max_duration_ms,
            )
        )

    journey_edges: list[tuple[str, str]] = []
    exclusive_sums: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    self_transition_counts: dict[str, int] = defaultdict(int)
    compiled_transitions: list[CompiledTransition] = []
    for index, transition in enumerate(specification.transitions):
        path = f"transitions[{index}]"
        if transition.from_event_id not in events_by_id:
            diagnostics.append(
                _error("EVENT_NOT_FOUND", "Transition source event is unavailable.", path)
            )
        if transition.to_event_id not in events_by_id:
            diagnostics.append(
                _error("EVENT_NOT_FOUND", "Transition target event is unavailable.", path)
            )
        if transition.from_event_id == transition.to_event_id:
            self_transition_counts[transition.from_event_id] += 1
            if transition.occurrence is None:
                diagnostics.append(
                    _error(
                        "UNBOUNDED_SELF_TRANSITION",
                        "Self-transition requires explicit occurrence bounds.",
                        f"{path}.occurrence",
                    )
                )
        else:
            journey_edges.append((transition.from_event_id, transition.to_event_id))
        if transition.selection is TransitionSelection.EXCLUSIVE and transition.group_id:
            exclusive_sums[(transition.from_event_id, transition.group_id)] += (
                transition.probability
            )

        source_event = events_by_id.get(transition.from_event_id)
        target_event = events_by_id.get(transition.to_event_id)
        if source_event is not None and target_event is not None:
            target_columns = set(target_event.correlation_columns)
            source_columns = set(source_event.correlation_columns)
            for rule_index, correlation_rule in enumerate(transition.correlation_policy.columns):
                rule_path = f"{path}.correlation_policy.columns[{rule_index}]"
                if correlation_rule.column not in target_columns:
                    diagnostics.append(
                        _error(
                            "CORRELATION_TARGET_MISMATCH",
                            "Correlation policy column is not declared by the target event.",
                            rule_path,
                            column=correlation_rule.column,
                        )
                    )
                if (
                    correlation_rule.action is CorrelationAction.INHERIT
                    and correlation_rule.column not in source_columns
                ):
                    diagnostics.append(
                        _error(
                            "CORRELATION_SOURCE_MISMATCH",
                            "Inherited correlation column is not declared by the source event.",
                            rule_path,
                            column=correlation_rule.column,
                        )
                    )

        delay = transition.delay_distribution
        if isinstance(delay, ConstantDelay):
            delay_minimum = delay.value_ms
            delay_maximum = delay.value_ms
        else:
            delay_minimum = delay.min_ms
            delay_maximum = delay.max_ms
        explicit_minimum, explicit_maximum = temporal_bounds.get(
            (f"event:{transition.from_event_id}", f"event:{transition.to_event_id}"),
            (0, active_limits.max_duration_ms),
        )
        feasible_minimum = max(delay_minimum, explicit_minimum)
        feasible_maximum = min(delay_maximum, explicit_maximum)
        if feasible_minimum > feasible_maximum:
            diagnostics.append(
                _error(
                    "TRANSITION_TEMPORAL_CONFLICT",
                    "Transition delay distribution conflicts with explicit temporal constraints.",
                    f"{path}.delay_distribution",
                    transition_id=transition.id,
                )
            )
        else:
            occurrence = transition.occurrence
            compiled_transitions.append(
                CompiledTransition(
                    transition_id=transition.id,
                    from_event_id=transition.from_event_id,
                    to_event_id=transition.to_event_id,
                    probability=float(transition.probability),
                    selection=transition.selection,
                    group_id=transition.group_id,
                    delay=_compiled_delay(
                        transition,
                        feasible_minimum_ms=feasible_minimum,
                        feasible_maximum_ms=feasible_maximum,
                    ),
                    minimum_occurrences=(occurrence.min_occurrences if occurrence else 1),
                    maximum_occurrences=(occurrence.max_occurrences if occurrence else 1),
                    actor_action=transition.correlation_policy.actor,
                    correlation_rules=tuple(
                        CompiledCorrelationRule(column=rule.column, action=rule.action)
                        for rule in sorted(
                            transition.correlation_policy.columns,
                            key=lambda item: item.column,
                        )
                    ),
                    is_self_transition=(transition.from_event_id == transition.to_event_id),
                )
            )
    for event_id, count in sorted(self_transition_counts.items()):
        if count > 1:
            diagnostics.append(
                _error(
                    "MULTIPLE_SELF_TRANSITIONS_UNSUPPORTED",
                    "An event can declare at most one bounded self-transition.",
                    "transitions",
                    event_id=event_id,
                    count=count,
                )
            )
    for (source_event_id, group_id), probability in sorted(exclusive_sums.items()):
        if probability > Decimal(1):
            diagnostics.append(
                _error(
                    "EXCLUSIVE_PROBABILITY_OVERFLOW",
                    "Exclusive transition probabilities cannot exceed 1.",
                    "transitions",
                    source_event_id=source_event_id,
                    group_id=group_id,
                    probability=float(probability),
                )
            )
    journey_order = _stable_topological_order(set(events_by_id), journey_edges)
    if journey_order is None:
        diagnostics.append(
            _error(
                "JOURNEY_CYCLE_UNSUPPORTED",
                "Journey transitions must be acyclic except for explicitly "
                "bounded self-repetition.",
                "transitions",
            )
        )
        journey_order = ()

    estimated_journey_rows = _journey_row_estimate(specification, journey_order)
    if (
        estimated_journey_rows is not None
        and estimated_journey_rows > active_limits.max_journey_expansion_rows
    ):
        diagnostics.append(
            _error(
                "JOURNEY_EXPANSION_LIMIT_EXCEEDED",
                "Worst-case journey occurrence expansion exceeds the admission limit.",
                "transitions",
                actual=estimated_journey_rows,
                maximum=active_limits.max_journey_expansion_rows,
            )
        )

    ordered_diagnostics = sort_diagnostics(diagnostics)
    if any(item.severity is DiagnosticSeverity.ERROR for item in ordered_diagnostics):
        return CompilationResult(plan=None, diagnostics=ordered_diagnostics, valid=False)

    known_rows = [item.output_rows for item in specification.datasets]
    estimated_rows: int | None = sum(value for value in known_rows if value is not None)
    if any(value is None for value in known_rows):
        estimated_rows = None
    temporal_state = _temporal_state_plan(
        specification,
        compiled_events,
        active_limits.temporal_anchor_memory_limit_bytes,
    )
    plan = GenerationPlan(
        spec_hash=content_hash(specification),
        mode=specification.mode,
        profile_id=specification.profile_ref.id,
        profile_version=specification.profile_ref.version,
        privacy_policy_ref=specification.privacy_policy_ref,
        datasets=tuple(sorted(compiled_datasets, key=lambda item: item.dataset_id)),
        relationships=tuple(sorted(compiled_relationships, key=lambda item: item.relationship_id)),
        relational_order=relational_order or (),
        events=tuple(sorted(compiled_events, key=lambda item: item.event_id)),
        temporal_constraints=tuple(
            sorted(compiled_temporal_constraints, key=lambda item: item.constraint_id)
        ),
        dependency_view=DependencyView(
            relational_nodes=tuple(sorted(selected_ids)),
            relational_edges=tuple(
                RelationalDependencyEdge(
                    edge_id=item.id,
                    source_node_id=item.source_dataset_id,
                    target_node_id=item.target_dataset_id,
                )
                for item in sorted(resolved_relationships, key=lambda value: value.id)
            ),
            temporal_nodes=tuple(sorted(temporal_node_ids)),
            temporal_edges=tuple(
                TemporalDependencyEdge(
                    edge_id=rule.id,
                    source_node_id=_reference_key(rule.anchor),
                    target_node_id=_reference_key(rule.target),
                    rule_type=rule.rule_type,
                )
                for rule in sorted(specification.temporal_constraints, key=lambda value: value.id)
            ),
            temporal_order=temporal_order,
        ),
        temporal_state=temporal_state,
        transitions=tuple(sorted(compiled_transitions, key=lambda item: item.transition_id)),
        journey_state=JourneyStatePlan(
            event_order=journey_order,
            estimated_maximum_rows=estimated_journey_rows,
            maximum_expansion_rows=active_limits.max_journey_expansion_rows,
            collision_dataset_ids=tuple(
                sorted(
                    dataset_id
                    for dataset_id, count in Counter(
                        event.dataset_id for event in specification.event_definitions
                    ).items()
                    if count > 1
                )
            ),
        ),
        outputs=tuple(sorted(compiled_outputs, key=lambda item: item.output_id)),
        event_ids=tuple(sorted(events_by_id)),
        temporal_rule_ids=tuple(sorted(rule.id for rule in specification.temporal_constraints)),
        transition_ids=tuple(sorted(item.id for item in specification.transitions)),
        output_ids=tuple(sorted(item.id for item in specification.outputs)),
        estimated_rows=estimated_rows,
        graph_nodes=len(specification.datasets) + len(specification.event_definitions),
        graph_edges=(
            len(specification.relationships)
            + len(specification.temporal_constraints)
            + len(specification.transitions)
        ),
        cycle_strategy=specification.relationship_policy.cycle_strategy,
    )
    return CompilationResult(plan=plan, diagnostics=ordered_diagnostics, valid=True)
