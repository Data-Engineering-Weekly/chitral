"""
Relationship API routes
"""
import logging

from fastapi import APIRouter, HTTPException, Depends, status
from sqlalchemy.orm import Session
from typing import List

from app.core.database import get_db
from app.schemas import RelationshipCreate, RelationshipResponse, SuccessResponse
from app.schemas.relationship import RelationshipUpdate
from app.crud import crud

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/relationships", tags=["relationships"])

@router.post("", response_model=RelationshipResponse, status_code=status.HTTP_201_CREATED)
async def create_relationship(relationship: RelationshipCreate, db: Session = Depends(get_db)):
    """Create a new relationship (edge)"""
    try:
        db_relationship = crud.create_relationship(db, relationship)
        return db_relationship
    except Exception as exc:
        logger.error("Failed to create relationship: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500, detail="Failed to create relationship.",
        ) from exc

@router.get("", response_model=List[RelationshipResponse])
async def get_relationships(db: Session = Depends(get_db)):
    """Get all relationships"""
    relationships = crud.get_relationships(db)
    return relationships

@router.patch("/{relationship_id}", response_model=RelationshipResponse)
async def update_relationship(
    relationship_id: str,
    updates: RelationshipUpdate,
    db: Session = Depends(get_db),
):
    """Partially update a relationship (e.g. toggle correlated fan-out)."""
    relationship = crud.update_relationship(db, relationship_id, updates)
    if relationship is None:
        raise HTTPException(status_code=404, detail="Relationship not found")
    return relationship

@router.delete("/{relationship_id}", response_model=SuccessResponse)
async def delete_relationship(relationship_id: str, db: Session = Depends(get_db)):
    """Delete a relationship"""
    success = crud.delete_relationship(db, relationship_id)
    if not success:
        raise HTTPException(status_code=404, detail="Relationship not found")
    return SuccessResponse(message="Relationship deleted successfully")
