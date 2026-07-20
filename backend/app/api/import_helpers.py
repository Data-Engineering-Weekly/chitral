"""Shared helpers for connector table import (datasets + relationships)."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.crud import crud
from app.models.relationship import Relationship
from app.schemas import RelationshipCreate


def relationship_edge_id(source_id: str, target_id: str) -> str:
    """Deterministic React Flow edge id used by create_relationship."""
    return f"edge-{source_id}-{target_id}"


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
    existing = db.query(Relationship).filter(
        (Relationship.id == rel_id)
        | (
            (Relationship.source_id == source_id)
            & (Relationship.target_id == target_id)
        )
    ).first()
    if existing is not None:
        warnings.append(
            f"Relationship {source_label} → {target_label} already exists — skipped.",
        )
        return False

    crud.create_relationship(db, resolved, autocommit=False)
    return True
