"""
Dataset API routes
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.crud import crud
from app.schemas import (
    DatasetCreate,
    DatasetResponse,
    DatasetUpdate,
    LineageResponse,
    PaginatedDatasetsResponse,
    SuccessResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/datasets", tags=["datasets"])


@router.post("", response_model=DatasetResponse, status_code=status.HTTP_201_CREATED)
async def create_dataset(dataset: DatasetCreate, db: Session = Depends(get_db)):
    """Create a new dataset with fields"""
    try:
        db_dataset = crud.create_dataset(db, dataset)
        return db_dataset
    except Exception as exc:
        logger.error("Failed to create dataset: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to create dataset.",
        ) from exc


@router.get("", response_model=PaginatedDatasetsResponse)
async def get_datasets(skip: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    """Get all datasets with pagination"""
    datasets, total_count = crud.get_datasets(db, skip=skip, limit=limit)
    return PaginatedDatasetsResponse(items=datasets, total=total_count, skip=skip, limit=limit)


@router.get("/{dataset_id}/lineage", response_model=LineageResponse)
async def get_dataset_lineage(
    dataset_id: str,
    upstream_depth: int = 2,
    downstream_depth: int = 2,
    include_metrics: bool = True,
    db: Session = Depends(get_db),
):
    """
    Get lineage graph for a dataset

    Parameters:
    - upstream_depth: How many levels to traverse upstream (default: 2)
    - downstream_depth: How many levels to traverse downstream (default: 2)
    - include_metrics: Include connected metrics in the lineage (default: true)

    Returns the focus node, all connected nodes, edges, and statistics
    """
    try:
        lineage = crud.get_dataset_lineage(
            db, dataset_id, upstream_depth, downstream_depth, include_metrics
        )
        return lineage
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Dataset not found") from exc
    except Exception as exc:
        logger.error("Failed to load lineage for %s: %s", dataset_id, exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to load dataset lineage.",
        ) from exc


@router.get("/{dataset_id}", response_model=DatasetResponse)
async def get_dataset(dataset_id: str, db: Session = Depends(get_db)):
    """Get a specific dataset by ID"""
    dataset = crud.get_dataset(db, dataset_id)
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


@router.patch("/{dataset_id}", response_model=DatasetResponse)
async def patch_dataset(dataset_id: str, updates: DatasetUpdate, db: Session = Depends(get_db)):
    """Partially update dataset metadata (name, description, owner, ai_instructions)"""
    dataset = crud.update_dataset(db, dataset_id, updates)
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


@router.put("/{dataset_id}", response_model=DatasetResponse)
async def update_dataset(dataset_id: str, updates: DatasetUpdate, db: Session = Depends(get_db)):
    """Update a dataset (incremental save)"""
    dataset = crud.update_dataset(db, dataset_id, updates)
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


@router.delete("/{dataset_id}", response_model=SuccessResponse)
async def delete_dataset(dataset_id: str, db: Session = Depends(get_db)):
    """Delete a dataset"""
    success = crud.delete_dataset(db, dataset_id)
    if not success:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return SuccessResponse(message="Dataset deleted successfully")


@router.get("/search/{query}", response_model=list[DatasetResponse])
async def search_datasets(query: str, db: Session = Depends(get_db)):
    """Search datasets by name, description, or AI context"""
    datasets = crud.search_datasets(db, query)
    return datasets
