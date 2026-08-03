from sqlalchemy.orm import Session

from app.models import AuditLog, Dataset, DataSource, Field, Metric, Relationship
from app.schemas import DatasetCreate, DatasetUpdate, MetricCreate, MetricUpdate, RelationshipCreate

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
        position_y=dataset.position_y,
        synthesis_config=(
            dataset.synthesis_config.model_dump() if dataset.synthesis_config is not None else None
        ),
        datasource_id=getattr(dataset, "datasource_id", None),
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
            position=idx,
        )
        db.add(db_field)

    # Audit log
    audit = AuditLog(
        entity_type="dataset",
        entity_id=db_dataset.id,
        action="create",
        changes=dataset.model_dump(),
    )
    db.add(audit)

    if autocommit:
        db.commit()
    else:
        db.flush()
    db.refresh(db_dataset)
    return db_dataset


def get_dataset(db: Session, dataset_id: str) -> Dataset | None:
    """Get a dataset by ID"""
    return db.query(Dataset).filter(Dataset.id == dataset_id).first()


def get_datasets(db: Session, skip: int = 0, limit: int = 100) -> tuple[list[Dataset], int]:
    """Get all datasets with pagination - returns (datasets, total_count)"""
    total = db.query(Dataset).count()
    datasets = db.query(Dataset).offset(skip).limit(limit).all()
    return datasets, total


def update_dataset(db: Session, dataset_id: str, updates: DatasetUpdate) -> Dataset | None:
    """Update a dataset including fields"""
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        return None

    # Track changes for audit log
    changes = {}
    update_data = updates.model_dump(exclude_unset=True)

    # Handle fields separately
    fields_data = update_data.pop("fields", None)

    # synthesis_config: explicitly provided None/{} must CLEAR the config,
    # so handle it before the generic skip-None loop below.
    if "synthesis_config" in update_data:
        new_config = update_data.pop("synthesis_config")
        if dataset.synthesis_config != new_config:
            changes["synthesis_config"] = {
                "old": dataset.synthesis_config,
                "new": new_config,
            }
            dataset.synthesis_config = new_config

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
                name=field_data["name"],
                data_type=field_data["data_type"],
                is_primary_key=field_data.get("is_primary_key", False),
                ai_synonyms=field_data.get("ai_synonyms", []),
                position=idx,
            )
            db.add(db_field)

        changes["fields"] = {"action": "replaced", "count": len(fields_data)}

    # Audit log
    if changes:
        audit = AuditLog(
            entity_type="dataset", entity_id=dataset_id, action="update", changes=changes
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
        entity_type="dataset", entity_id=dataset_id, action="delete", changes={"name": dataset.name}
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
        position_y=metric.position_y,
    )
    db.add(db_metric)

    # Audit log
    audit = AuditLog(
        entity_type="metric", entity_id=db_metric.id, action="create", changes=metric.model_dump()
    )
    db.add(audit)

    db.commit()
    db.refresh(db_metric)
    return db_metric


def get_metric(db: Session, metric_id: str) -> Metric | None:
    """Get a metric by ID"""
    return db.query(Metric).filter(Metric.id == metric_id).first()


def get_metrics(db: Session, skip: int = 0, limit: int = 100) -> list[Metric]:
    """Get all metrics with pagination"""
    return db.query(Metric).offset(skip).limit(limit).all()


def update_metric(db: Session, metric_id: str, updates: MetricUpdate) -> Metric | None:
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
            entity_type="metric", entity_id=metric_id, action="update", changes=changes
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
        entity_type="metric", entity_id=metric_id, action="delete", changes={"name": metric.name}
    )
    db.add(audit)

    db.delete(metric)
    db.commit()
    return True


# ==================== Relationship CRUD ====================


def create_relationship(
    db: Session, relationship: RelationshipCreate, autocommit: bool = True
) -> Relationship:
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
        correlated_fanout=relationship.correlated_fanout,
        conditioning_column=relationship.conditioning_column,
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


def get_relationships(db: Session) -> list[Relationship]:
    """Get all relationships"""
    return db.query(Relationship).all()


def update_relationship(db: Session, relationship_id: str, updates) -> Relationship | None:
    """Partially update a relationship (exclude_unset semantics + audit)."""
    relationship = db.query(Relationship).filter(Relationship.id == relationship_id).first()
    if not relationship:
        return None

    changes = {}
    update_data = updates.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        old_value = getattr(relationship, key, None)
        if old_value != value:
            changes[key] = {"old": old_value, "new": value}
            setattr(relationship, key, value)

    if changes:
        db.add(
            AuditLog(
                entity_type="relationship",
                entity_id=relationship_id,
                action="update",
                changes=changes,
            )
        )

    db.commit()
    db.refresh(relationship)
    return relationship


def delete_relationship(db: Session, relationship_id: str) -> bool:
    """Delete a relationship"""
    relationship = db.query(Relationship).filter(Relationship.id == relationship_id).first()
    if not relationship:
        return False

    audit = AuditLog(
        entity_type="relationship",
        entity_id=relationship_id,
        action="delete",
        changes={"source": relationship.source_id, "target": relationship.target_id},
    )
    db.add(audit)

    db.delete(relationship)
    db.commit()
    return True


# ==================== Search & Query ====================


def search_datasets(db: Session, query: str) -> list[Dataset]:
    """Search datasets by name, description, or AI context"""
    search_term = f"%{query}%"
    return (
        db.query(Dataset)
        .filter(
            (Dataset.name.ilike(search_term))
            | (Dataset.description.ilike(search_term))
            | (Dataset.ai_instructions.ilike(search_term))
        )
        .all()
    )


# ==================== Lineage Traversal ====================


def get_dataset_lineage(
    db: Session,
    dataset_id: str,
    upstream_depth: int = 2,
    downstream_depth: int = 2,
    include_metrics: bool = True,
) -> dict:
    """Get lineage graph for a dataset.

    Loads all relationships once and builds in-memory adjacency lists
    so the traversal requires no additional DB round-trips.
    """
    from collections import defaultdict, deque

    focus = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not focus:
        raise ValueError(f"Dataset {dataset_id} not found")

    all_rels = db.query(Relationship).all()

    children_of: dict[str, list] = defaultdict(list)
    parents_of: dict[str, list] = defaultdict(list)
    for rel in all_rels:
        children_of[rel.source_id].append(rel)
        parents_of[rel.target_id].append(rel)

    visited_nodes: set[str] = {dataset_id}
    visited_edges: set[str] = set()

    # BFS upstream
    queue: deque[tuple[str, int]] = deque([(dataset_id, upstream_depth)])
    while queue:
        node_id, depth = queue.popleft()
        if depth <= 0:
            continue
        for rel in parents_of[node_id]:
            visited_edges.add(rel.id)
            if rel.source_id not in visited_nodes:
                visited_nodes.add(rel.source_id)
                queue.append((rel.source_id, depth - 1))

    # BFS downstream
    queue = deque([(dataset_id, downstream_depth)])
    while queue:
        node_id, depth = queue.popleft()
        if depth <= 0:
            continue
        for rel in children_of[node_id]:
            visited_edges.add(rel.id)
            if not include_metrics and rel.target_id.startswith("metric-"):
                continue
            if rel.target_id not in visited_nodes:
                visited_nodes.add(rel.target_id)
                queue.append((rel.target_id, depth - 1))

    dataset_nodes = db.query(Dataset).filter(Dataset.id.in_(visited_nodes)).all()

    if include_metrics:
        metric_ids = {
            rel.target_id
            for rel in all_rels
            if rel.id in visited_edges and rel.target_id.startswith("metric-")
        }
        metrics = db.query(Metric).filter(Metric.id.in_(metric_ids)).all() if metric_ids else []
    else:
        metrics = []

    edges = (
        db.query(Relationship).filter(Relationship.id.in_(visited_edges)).all()
        if visited_edges
        else []
    )

    all_nodes = [d.to_dict() for d in dataset_nodes] + [m.to_dict() for m in metrics]
    for node in all_nodes:
        if "formula" in node:
            node["type"] = "metric"
        else:
            node["type"] = "dataset"

    return {
        "focus_node": focus.to_dict(),
        "nodes": all_nodes,
        "edges": [e.to_dict() for e in edges],
        "stats": {
            "upstream_count": len([n for n in dataset_nodes if n.id != dataset_id]),
            "downstream_count": len(metrics),
            "total_nodes": len(all_nodes),
        },
    }


# ---------------------------------------------------------------------------
# DataSource CRUD (saved connections)
# ---------------------------------------------------------------------------


def create_datasource(db: Session, data) -> "DataSource | None":
    """Create a saved data source. Returns None on duplicate name."""
    from app.core.secrets import encrypt_config

    existing = db.query(DataSource).filter(DataSource.name == data.name).first()
    if existing is not None:
        return None
    source = DataSource(
        name=data.name,
        connector_type=data.connector_type,
        config=encrypt_config(data.config, connector_type=data.connector_type),
        database=data.database,
        schema_name=data.schema_name,
        role=getattr(data, "role", "source"),
    )
    db.add(source)
    db.flush()  # assign the id before the audit row references it
    db.add(
        AuditLog(
            entity_type="datasource",
            entity_id=source.id,
            action="create",
            # never audit-log credentials
            changes={"name": data.name, "connector_type": data.connector_type},
        )
    )
    db.commit()
    db.refresh(source)
    return source


def get_datasources(db: Session) -> list:
    """Return get datasources.

    Args:
        db: Session.

    Returns:
        list.
    """
    from app.models import DataSource

    return db.query(DataSource).order_by(DataSource.created_at).all()


def get_datasource(db: Session, datasource_id: str):
    """Return get datasource.

    Args:
        db: Session.
        datasource_id: str.
    """
    from app.models import DataSource

    return db.query(DataSource).filter(DataSource.id == datasource_id).first()


def delete_datasource(db: Session, datasource_id: str) -> bool:
    """Delete delete datasource.

    Args:
        db: Session.
        datasource_id: str.

    Returns:
        bool.
    """
    from app.models import DataSource

    source = db.query(DataSource).filter(DataSource.id == datasource_id).first()
    if source is None:
        return False
    db.delete(source)
    db.add(
        AuditLog(
            entity_type="datasource",
            entity_id=datasource_id,
            action="delete",
            changes={"name": source.name},
        )
    )
    db.commit()
    return True
