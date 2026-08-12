"""Immutable semantic symbol table and relational-path resolution."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol


class FieldSymbol(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def data_type(self) -> str: ...

    @property
    def is_primary_key(self) -> bool: ...

    @property
    def temporal_profile_available(self) -> bool: ...


class DatasetSymbol(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def fields(self) -> Sequence[FieldSymbol]: ...


class ColumnPairSymbol(Protocol):
    @property
    def source_column(self) -> str: ...

    @property
    def target_column(self) -> str: ...

    @property
    def role(self) -> str: ...


class RelationshipSymbol(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def source_dataset_id(self) -> str: ...

    @property
    def target_dataset_id(self) -> str: ...

    @property
    def column_pairs(self) -> Sequence[ColumnPairSymbol]: ...


class PathStatus(StrEnum):
    SAME_DATASET = "same_dataset"
    UNIQUE = "unique"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    CYCLIC = "cyclic"


@dataclass(frozen=True, slots=True)
class RelationalPathResolution:
    status: PathStatus
    relationships: tuple[RelationshipSymbol, ...] = ()


@dataclass(frozen=True, slots=True)
class SemanticSymbolTable:
    """Read-only, O(1)-lookup view over a compiler metadata snapshot."""

    datasets: Mapping[str, DatasetSymbol]
    fields: Mapping[str, Mapping[str, FieldSymbol]]
    relationships: Mapping[str, RelationshipSymbol]

    @classmethod
    def build(
        cls,
        datasets: Sequence[DatasetSymbol],
        relationships: Sequence[RelationshipSymbol],
    ) -> SemanticSymbolTable:
        dataset_map = {item.id: item for item in datasets}
        field_map = {
            item.id: MappingProxyType({field.name: field for field in item.fields})
            for item in datasets
        }
        relationship_map = {item.id: item for item in relationships}
        return cls(
            datasets=MappingProxyType(dataset_map),
            fields=MappingProxyType(field_map),
            relationships=MappingProxyType(relationship_map),
        )

    def field(self, dataset_id: str, field_name: str) -> FieldSymbol | None:
        return self.fields.get(dataset_id, {}).get(field_name)

    def unique_relational_path(
        self,
        source_dataset_id: str,
        target_dataset_id: str,
        *,
        selected_dataset_ids: set[str],
        topological_order: tuple[str, ...] | None,
    ) -> RelationalPathResolution:
        """Resolve zero, one, or multiple directed paths without recursion.

        Counts saturate at two, so ambiguity detection stays bounded. The
        algorithm is O(V + E) once the stable topological order is available.
        """
        if source_dataset_id == target_dataset_id:
            return RelationalPathResolution(PathStatus.SAME_DATASET)
        if topological_order is None:
            return RelationalPathResolution(PathStatus.CYCLIC)

        outgoing: dict[str, list[RelationshipSymbol]] = defaultdict(list)
        for relationship in self.relationships.values():
            if {
                relationship.source_dataset_id,
                relationship.target_dataset_id,
            } <= selected_dataset_ids:
                outgoing[relationship.source_dataset_id].append(relationship)
        for values in outgoing.values():
            values.sort(key=lambda item: item.id)

        path_counts = {node_id: 0 for node_id in selected_dataset_ids}
        path_counts[source_dataset_id] = 1
        predecessor: dict[str, tuple[str, RelationshipSymbol]] = {}
        for node_id in topological_order:
            count = path_counts.get(node_id, 0)
            if count == 0:
                continue
            for relationship in outgoing[node_id]:
                target = relationship.target_dataset_id
                previous = path_counts[target]
                path_counts[target] = min(2, previous + count)
                if previous == 0 and count == 1:
                    predecessor[target] = (node_id, relationship)
                else:
                    predecessor.pop(target, None)

        target_count = path_counts.get(target_dataset_id, 0)
        if target_count == 0:
            return RelationalPathResolution(PathStatus.MISSING)
        if target_count > 1:
            return RelationalPathResolution(PathStatus.AMBIGUOUS)

        reversed_path: list[RelationshipSymbol] = []
        current = target_dataset_id
        while current != source_dataset_id:
            predecessor_node, relationship = predecessor[current]
            reversed_path.append(relationship)
            current = predecessor_node
        return RelationalPathResolution(
            PathStatus.UNIQUE,
            relationships=tuple(reversed(reversed_path)),
        )
