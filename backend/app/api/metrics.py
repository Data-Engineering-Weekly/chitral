"""
Metric API routes
"""
import logging

from fastapi import APIRouter, HTTPException, Depends, status
from sqlalchemy.orm import Session
from typing import List

from app.core.database import get_db
from app.schemas import MetricCreate, MetricUpdate, MetricResponse, SuccessResponse
from app.crud import crud

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/metrics", tags=["metrics"])

@router.post("", response_model=MetricResponse, status_code=status.HTTP_201_CREATED)
async def create_metric(metric: MetricCreate, db: Session = Depends(get_db)):
    """Create a new metric"""
    try:
        db_metric = crud.create_metric(db, metric)
        return db_metric
    except Exception as exc:
        logger.error("Failed to create metric: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500, detail="Failed to create metric.",
        ) from exc

@router.get("", response_model=List[MetricResponse])
async def get_metrics(skip: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    """Get all metrics"""
    metrics = crud.get_metrics(db, skip=skip, limit=limit)
    return metrics

@router.get("/{metric_id}", response_model=MetricResponse)
async def get_metric(metric_id: str, db: Session = Depends(get_db)):
    """Get a specific metric by ID"""
    metric = crud.get_metric(db, metric_id)
    if not metric:
        raise HTTPException(status_code=404, detail="Metric not found")
    return metric

@router.put("/{metric_id}", response_model=MetricResponse)
async def update_metric(metric_id: str, updates: MetricUpdate, db: Session = Depends(get_db)):
    """Update a metric (incremental save)"""
    metric = crud.update_metric(db, metric_id, updates)
    if not metric:
        raise HTTPException(status_code=404, detail="Metric not found")
    return metric

@router.delete("/{metric_id}", response_model=SuccessResponse)
async def delete_metric(metric_id: str, db: Session = Depends(get_db)):
    """Delete a metric"""
    success = crud.delete_metric(db, metric_id)
    if not success:
        raise HTTPException(status_code=404, detail="Metric not found")
    return SuccessResponse(message="Metric deleted successfully")
