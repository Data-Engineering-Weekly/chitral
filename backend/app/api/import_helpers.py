"""Shared helpers for connector table import (datasets + relationships)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from app.crud import crud
from app.models.relationship import Relationship
from app.schemas import RelationshipCreate


def relationship_edge_id(source_id: str, target_id: str) -> str:
    """Deterministic React Flow edge id used by create_relationship."""
    return f"edge-{source_id}-{target_id}"


@dataclass(frozen=True)
class ImportNameDecision:
    """Result of resolving a dataset name for import."""

    action: Literal["create", "skip"]
    name: str
    warning: str | None = None


def resolve_import_dataset_name(
    proposed_name: str,
    incoming_datasource_id: str | None,
    *,
    existing_datasource_by_name: Mapping[str, str | None],
    occupied_names: set[str],
    disambiguator: str,
) -> ImportNameDecision:
    """Decide create / skip / rename for an imported table name.

    Same ``datasource_id`` (including both ``None`` for ad-hoc) → skip
    (re-import idempotency). Different provenance → rename with
    ``{name} ({disambiguator})``, then `` (2)``, `` (3)``, …
    """
    if proposed_name not in occupied_names:
        return ImportNameDecision(action="create", name=proposed_name)

    existing_ds_id = existing_datasource_by_name.get(proposed_name)
    if existing_ds_id == incoming_datasource_id:
        return ImportNameDecision(
            action="skip",
            name=proposed_name,
            warning=f"Dataset '{proposed_name}' already exists — skipped.",
        )

    label = (disambiguator or "imported").strip() or "imported"
    candidate = f"{proposed_name} ({label})"
    n = 2
    while candidate in occupied_names:
        candidate = f"{proposed_name} ({label}) ({n})"
        n += 1

    return ImportNameDecision(
        action="create",
        name=candidate,
        warning=(
            f"Imported as '{candidate}' because '{proposed_name}' already "
            "exists from another source."
        ),
    )


def import_batch_position_offset(existing_datasets) -> tuple[float, float]:
    """Shift a new import batch so it doesn't stack on the (0,0) grid.

    Places the batch to the right of the current bounding box (plus a gap).
    """
    if not existing_datasets:
        return 0.0, 0.0
    max_x = max((getattr(ds, "position_x", None) or 0.0) for ds in existing_datasets)
    return max_x + 400.0, 0.0


def create_datasets_for_import(
    db: Session,
    dataset_creates,
    *,
    datasource_id: str | None,
    disambiguator: str,
    warnings: list[str],
) -> tuple[list[str], dict[str, str]]:
    """Create imported datasets with cross-source name disambiguation.

    Returns ``(created_ids, original_name_upper → dataset_id)`` for the
    rows created in this call. The original-name map lets relationship
    inference resolve renamed tables (e.g. ``users`` → ``users (postgres)``).
    """
    all_ds = crud.get_datasets(db, skip=0, limit=10_000)[0]
    existing_datasource_by_name: dict[str, str | None] = {
        ds.name: ds.datasource_id for ds in all_ds
    }
    occupied_names = set(existing_datasource_by_name)
    offset_x, offset_y = import_batch_position_offset(all_ds)
    dataset_ids: list[str] = []
    original_name_to_id: dict[str, str] = {}

    for ds_create in dataset_creates:
        original = ds_create.name
        decision = resolve_import_dataset_name(
            original,
            datasource_id,
            existing_datasource_by_name=existing_datasource_by_name,
            occupied_names=occupied_names,
            disambiguator=disambiguator,
        )
        if decision.warning:
            warnings.append(decision.warning)
        if decision.action == "skip":
            continue

        updates: dict = {
            "position_x": (ds_create.position_x or 0.0) + offset_x,
            "position_y": (ds_create.position_y or 0.0) + offset_y,
        }
        if decision.name != original:
            updates["name"] = decision.name
        if datasource_id is not None:
            updates["datasource_id"] = datasource_id
        ds_create = ds_create.model_copy(update=updates)

        created = crud.create_dataset(db, ds_create, autocommit=False)
        dataset_ids.append(created.id)
        original_name_to_id[original.upper()] = created.id
        occupied_names.add(decision.name)
        existing_datasource_by_name[decision.name] = datasource_id

    return dataset_ids, original_name_to_id


def create_import_relationship_if_new(
    db: Session,
    *,
    source_id: str,
    target_id: str,
    source_label: str,
    target_label: str,
    resolved: RelationshipCreate,
    warnings: list[str],
) -> bool:
    """Insert an inferred import edge unless one already links the same pair.

    Returns True when a new relationship was created, False when skipped.
    """
    rel_id = relationship_edge_id(source_id, target_id)
    existing = (
        db.query(Relationship)
        .filter(
            (Relationship.id == rel_id)
            | ((Relationship.source_id == source_id) & (Relationship.target_id == target_id))
        )
        .first()
    )
    if existing is not None:
        warnings.append(
            f"Relationship {source_label} → {target_label} already exists — skipped.",
        )
        return False

    crud.create_relationship(db, resolved, autocommit=False)
    return True
