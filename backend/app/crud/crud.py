from sqlalchemy.orm import Session
from app.models import Dataset, Field, Metric, Relationship, AuditLog
from app.schemas import DatasetCreate, DatasetUpdate, MetricCreate, MetricUpdate, RelationshipCreate
from typing import List, Optional
import json

# ==================== Dataset CRUD ====================

def create_dataset(db: Session, dataset: DatasetCreate, autocommit: bool = True) -> Dataset:
    """Create a new dataset with fields.

    autocommit=True  (default): commits immediately — for standalone API calls.
    autocommit=False           : flush only — for batch import callers that commit once at the end.
    """
    db_dataset = Dataset(
        name=dataset.name,
        type=dataset.type,
        description=dataset.description,
        owner=dataset.owner,
        ai_instructions=dataset.ai_instructions,
        ai_synonyms=dataset.ai_synonyms,
        position_x=dataset.position_x,
        position_y=dataset.position_y
    )
    db.add(db_dataset)
    db.flush()  # Get the ID without committing

    # Create fields
    for idx, field in enumerate(dataset.fields):
        db_field = Field(
            dataset_id=db_dataset.id,
            name=field.name,
            data_type=field.data_type,
            is_primary_key=field.is_primary_key,
            ai_synonyms=field.ai_synonyms,
            position=idx
        )
        db.add(db_field)

    # Audit log
    audit = AuditLog(
        entity_type="dataset",
        entity_id=db_dataset.id,
        action="create",
        changes=dataset.model_dump()
    )
    db.add(audit)

    if autocommit:
        db.commit()
    else:
        db.flush()
    db.refresh(db_dataset)
    return db_dataset


def get_dataset(db: Session, dataset_id: str) -> Optional[Dataset]:
    """Get a dataset by ID"""
    return db.query(Dataset).filter(Dataset.id == dataset_id).first()

def get_datasets(db: Session, skip: int = 0, limit: int = 100) -> tuple[List[Dataset], int]:
    """Get all datasets with pagination - returns (datasets, total_count)"""
    total = db.query(Dataset).count()
    datasets = db.query(Dataset).offset(skip).limit(limit).all()
    return datasets, total

def update_dataset(db: Session, dataset_id: str, updates: DatasetUpdate) -> Optional[Dataset]:
    """Update a dataset including fields"""
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        return None
    
    # Track changes for audit log
    changes = {}
    update_data = updates.model_dump(exclude_unset=True)
    
    # Handle fields separately
    fields_data = update_data.pop('fields', None)
    
    # Update dataset-level attributes
    for key, value in update_data.items():
        if value is not None:
            old_value = getattr(dataset, key, None)
            if old_value != value:
                changes[key] = {"old": old_value, "new": value}
                setattr(dataset, key, value)
    
    # Handle fields updates if provided
    if fields_data is not None:
        # Delete all existing fields
        db.query(Field).filter(Field.dataset_id == dataset_id).delete()
        
        # Create new fields from the update
        for idx, field_data in enumerate(fields_data):
            db_field = Field(
                dataset_id=dataset_id,
                name=field_data['name'],
                data_type=field_data['data_type'],
                is_primary_key=field_data.get('is_primary_key', False),
                ai_synonyms=field_data.get('ai_synonyms', []),
                position=idx
            )
            db.add(db_field)
        
        changes['fields'] = {"action": "replaced", "count": len(fields_data)}
    
    # Audit log
    if changes:
        audit = AuditLog(
            entity_type="dataset",
            entity_id=dataset_id,
            action="update",
            changes=changes
        )
        db.add(audit)
    
    db.commit()
    db.refresh(dataset)
    return dataset

def delete_dataset(db: Session, dataset_id: str) -> bool:
    """Delete a dataset"""
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        return False
    
    # Audit log
    audit = AuditLog(
        entity_type="dataset",
        entity_id=dataset_id,
        action="delete",
        changes={"name": dataset.name}
    )
    db.add(audit)
    
    db.delete(dataset)
    db.commit()
    return True

# ==================== Metric CRUD ====================

def create_metric(db: Session, metric: MetricCreate) -> Metric:
    """Create a new metric"""
    db_metric = Metric(
        name=metric.name,
        description=metric.description,
        formula=metric.formula,
        position_x=metric.position_x,
        position_y=metric.position_y
    )
    db.add(db_metric)
    
    # Audit log
    audit = AuditLog(
        entity_type="metric",
        entity_id=db_metric.id,
        action="create",
        changes=metric.model_dump()
    )
    db.add(audit)
    
    db.commit()
    db.refresh(db_metric)
    return db_metric

def get_metric(db: Session, metric_id: str) -> Optional[Metric]:
    """Get a metric by ID"""
    return db.query(Metric).filter(Metric.id == metric_id).first()

def get_metrics(db: Session, skip: int = 0, limit: int = 100) -> List[Metric]:
    """Get all metrics with pagination"""
    return db.query(Metric).offset(skip).limit(limit).all()

def update_metric(db: Session, metric_id: str, updates: MetricUpdate) -> Optional[Metric]:
    """Update a metric"""
    metric = db.query(Metric).filter(Metric.id == metric_id).first()
    if not metric:
        return None
    
    changes = {}
    update_data = updates.model_dump(exclude_unset=True)
    
    for key, value in update_data.items():
        if value is not None:
            old_value = getattr(metric, key)
            if old_value != value:
                changes[key] = {"old": old_value, "new": value}
                setattr(metric, key, value)
    
    if changes:
        audit = AuditLog(
            entity_type="metric",
            entity_id=metric_id,
            action="update",
            changes=changes
        )
        db.add(audit)
    
    db.commit()
    db.refresh(metric)
    return metric

def delete_metric(db: Session, metric_id: str) -> bool:
    """Delete a metric"""
    metric = db.query(Metric).filter(Metric.id == metric_id).first()
    if not metric:
        return False
    
    audit = AuditLog(
        entity_type="metric",
        entity_id=metric_id,
        action="delete",
        changes={"name": metric.name}
    )
    db.add(audit)
    
    db.delete(metric)
    db.commit()
    return True

# ==================== Relationship CRUD ====================

def create_relationship(db: Session, relationship: RelationshipCreate, autocommit: bool = True) -> Relationship:
    """Create a new relationship (manual or connector-inferred).

    autocommit=True  (default): commits immediately — for standalone API calls.
    autocommit=False           : flush only — for batch import callers that commit once at the end.
    """
    rel_id = relationship.id or f"edge-{relationship.source_id}-{relationship.target_id}"

    db_relationship = Relationship(
        id=rel_id,
        source_id=relationship.source_id,
        target_id=relationship.target_id,
        source_handle=relationship.source_handle,
        target_handle=relationship.target_handle,
        relationship_type=relationship.relationship_type,
        column_pairs=[cp.model_dump() for cp in relationship.column_pairs],
        # Connector-inferred metadata
        confidence=relationship.confidence,
        is_inferred=relationship.is_inferred,
        connector_source=relationship.connector_source,
        source_column=relationship.source_column,
        target_column=relationship.target_column,
    )
    db.add(db_relationship)

    audit = AuditLog(
        entity_type="relationship",
        entity_id=db_relationship.id,
        action="create",
        changes=relationship.model_dump(),
    )
    db.add(audit)

    if autocommit:
        db.commit()
        db.refresh(db_relationship)
    else:
        db.flush()
    return db_relationship

def get_relationships(db: Session) -> List[Relationship]:
    """Get all relationships"""
    return db.query(Relationship).all()

def delete_relationship(db: Session, relationship_id: str) -> bool:
    """Delete a relationship"""
    relationship = db.query(Relationship).filter(Relationship.id == relationship_id).first()
    if not relationship:
        return False
    
    audit = AuditLog(
        entity_type="relationship",
        entity_id=relationship_id,
        action="delete",
        changes={"source": relationship.source_id, "target": relationship.target_id}
    )
    db.add(audit)
    
    db.delete(relationship)
    db.commit()
    return True

# ==================== Search & Query ====================

def search_datasets(db: Session, query: str) -> List[Dataset]:
    """Search datasets by name, description, or AI context"""
    search_term = f"%{query}%"
    return db.query(Dataset).filter(
        (Dataset.name.ilike(search_term)) |
        (Dataset.description.ilike(search_term)) |
        (Dataset.ai_instructions.ilike(search_term))
    ).all()

# ==================== Lineage Traversal ====================

def _traverse_upstream(db: Session, node_id: str, depth: int, visited_nodes: set, visited_edges: set):
    """Recursively traverse upstream dependencies"""
    if depth <= 0:
        return
    
    # Find edges where this node is the target
    edges = db.query(Relationship).filter(Relationship.target_id == node_id).all()
    
    for edge in edges:
        visited_edges.add(edge.id)
        if edge.source_id not in visited_nodes:
            visited_nodes.add(edge.source_id)
            _traverse_upstream(db, edge.source_id, depth - 1, visited_nodes, visited_edges)

def _traverse_downstream(db: Session, node_id: str, depth: int, visited_nodes: set, visited_edges: set, include_metrics: bool):
    """Recursively traverse downstream dependencies"""
    if depth <= 0:
        return
    
    # Find edges where this node is the source
    edges = db.query(Relationship).filter(Relationship.source_id == node_id).all()
    
    for edge in edges:
        visited_edges.add(edge.id)
        # Skip metrics if not included
        if not include_metrics and edge.target_id.startswith('metric-'):
            continue
        
        if edge.target_id not in visited_nodes:
            visited_nodes.add(edge.target_id)
            _traverse_downstream(db, edge.target_id, depth - 1, visited_nodes, visited_edges, include_metrics)

def get_dataset_lineage(
    db: Session,
    dataset_id: str,
    upstream_depth: int = 2,
    downstream_depth: int = 2,
    include_metrics: bool = True
) -> dict:
    """Get lineage graph for a dataset"""
    
    visited_nodes = set()
    visited_edges = set()
    
    # Get focus dataset
    focus = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not focus:
        raise ValueError(f"Dataset {dataset_id} not found")
    
    visited_nodes.add(dataset_id)
    
    # Traverse upstream
    _traverse_upstream(db, dataset_id, upstream_depth, visited_nodes, visited_edges)
    
    # Traverse downstream
    _traverse_downstream(db, dataset_id, downstream_depth, visited_nodes, visited_edges, include_metrics)
    
    # Fetch all nodes (datasets)
    dataset_nodes = db.query(Dataset).filter(Dataset.id.in_(visited_nodes)).all()
    
    # Fetch metrics if included
    if include_metrics:
        # Find metric IDs from edges
        metric_ids = set()
        for edge_id in visited_edges:
            edge = db.query(Relationship).filter(Relationship.id == edge_id).first()
            if edge and edge.target_id.startswith('metric-'):
                metric_ids.add(edge.target_id)
        
        metrics = db.query(Metric).filter(Metric.id.in_(metric_ids)).all() if metric_ids else []
    else:
        metrics = []
    
    # Fetch edges
    edges = db.query(Relationship).filter(Relationship.id.in_(visited_edges)).all()
    
    # Convert to dict format
    all_nodes = [d.to_dict() for d in dataset_nodes] + [m.to_dict() for m in metrics]
    
    # Add type field for frontend
    for node in all_nodes:
        if 'formula' in node:  # It's a metric
            node['type'] = 'metric'
        else:  # It's a dataset
            node['type'] = 'dataset'
    
    return {
        "focus_node": focus.to_dict(),
        "nodes": all_nodes,
        "edges": [e.to_dict() for e in edges],
        "stats": {
            "upstream_count": len([n for n in dataset_nodes if n.id != dataset_id]),
            "downstream_count": len(metrics),
            "total_nodes": len(all_nodes)
        }
    }
