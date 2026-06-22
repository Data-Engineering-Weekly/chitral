"""Relationship-graph utilities shared by all synthesizers.

Owned by the profile-driven engine; kept separate so any future
BaseSynthesizer implementation orders tables and resolves join columns
identically.
"""
from __future__ import annotations

import logging
import re
from collections import deque
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.models import Dataset, Relationship

logger = logging.getLogger(__name__)


def topological_sort(
    datasets: "list[Dataset]",
    relationships: "list[Relationship]",
) -> "list[Dataset]":
    """Return datasets in topological order (parents before children).

    Kahn's algorithm; falls back to the original order if a cycle is
    detected.
    """
    id_to_ds = {ds.id: ds for ds in datasets}
    children: dict[str, list[str]] = {ds.id: [] for ds in datasets}
    in_degree: dict[str, int] = {ds.id: 0 for ds in datasets}

    for rel in relationships:
        if rel.source_id in children and rel.target_id in in_degree:
            children[rel.source_id].append(rel.target_id)
            in_degree[rel.target_id] += 1

    queue: deque[str] = deque(ds_id for ds_id, deg in in_degree.items() if deg == 0)
    sorted_ids: list[str] = []
    while queue:
        node = queue.popleft()
        sorted_ids.append(node)
        for child in children.get(node, []):
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)

    if len(sorted_ids) != len(datasets):
        logger.warning(
            "Cycle detected in relationship graph; falling back to original dataset order."
        )
        return list(datasets)

    return [id_to_ds[ds_id] for ds_id in sorted_ids if ds_id in id_to_ds]


def resolve_join_columns(rel: Any) -> tuple[str, str]:
    """Extract (parent_column, child_column) for the primary join key.

    Handles both the structured ``column_pairs`` model (uses the first
    join_key pair) and legacy ``source_handle`` / ``target_handle`` fields.
    Returns ``("", "")`` when no join columns can be determined.
    """
    column_pairs = getattr(rel, "column_pairs", None) or []
    if column_pairs:
        join_keys = [cp for cp in column_pairs if cp.get("role") == "join_key"]
        if join_keys:
            return join_keys[0]["source_column"], join_keys[0]["target_column"]
        return "", ""

    parent_col = (
        parse_handle_column(rel.source_handle or "")
        or getattr(rel, "source_column", None)
        or ""
    )
    child_col = (
        parse_handle_column(rel.target_handle or "")
        or getattr(rel, "target_column", None)
        or ""
    )
    return parent_col, child_col


def parse_handle_column(handle: str) -> str:
    """Extract column name from a SynthLayer handle string.

    e.g. "col-user_id-source" -> "user_id"
    """
    match = re.match(r"^col-(.+)-(source|target)$", handle)
    if match:
        return match.group(1)
    return handle  # fallback: return as-is
