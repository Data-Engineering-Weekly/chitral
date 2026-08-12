"""
Chitral Semantic Layer API
Main FastAPI application with modular router architecture
"""

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api import (
    capabilities,
    connectors,
    datasets,
    datasources,
    generation_specs,
    metrics,
    relationships,
    synthetic,
)
from app.api.generation_specs import GenerationSpecAPIError
from app.core.config import settings
from app.core.database import get_db, init_db
from app.core.jobs import job_store
from app.crud import crud
from app.models import Relationship
from app.schemas import (
    DatasetCreate,
    DatasetUpdate,
    FieldSchema,
    MetricCreate,
    MetricUpdate,
    RelationshipCreate,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Handle ``lifespan``.

    Args:
        app: FastAPI.
    """
    init_db()
    reconciled = job_store.reconcile_incomplete(
        stale_before=datetime.now(UTC) - timedelta(seconds=settings.generation_worker_lease_seconds)
    )
    if reconciled:
        logger.warning("Reconciled %d stale generation execution(s).", reconciled)
    print(f"🚀 {settings.app_name} v{settings.app_version} started successfully")
    yield


# Initialize FastAPI app
app = FastAPI(
    title=settings.app_name,
    description=settings.app_description,
    version=settings.app_version,
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API routers
app.include_router(datasets.router, prefix=settings.api_prefix)
app.include_router(metrics.router, prefix=settings.api_prefix)
app.include_router(relationships.router, prefix=settings.api_prefix)
app.include_router(connectors.router, prefix=settings.api_prefix)
app.include_router(synthetic.router, prefix=settings.api_prefix)
app.include_router(datasources.router, prefix=settings.api_prefix)
app.include_router(generation_specs.router, prefix=settings.api_prefix)
app.include_router(capabilities.router, prefix=settings.api_prefix)


@app.exception_handler(GenerationSpecAPIError)
async def generation_spec_error_handler(
    _request: Request,
    exc: GenerationSpecAPIError,
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": exc.code,
            "message": exc.message,
            "path": exc.path,
            "details": jsonable_encoder(exc.details),
        },
    )


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    if request.url.path.startswith(f"{settings.api_prefix}/generation-specs"):
        errors = sorted(
            (
                {
                    "path": ".".join(str(item) for item in error["loc"]),
                    "message": error["msg"],
                    "type": error["type"],
                }
                for error in exc.errors()
            ),
            key=lambda item: (item["path"], item["type"], item["message"]),
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "REQUEST_VALIDATION_ERROR",
                "message": "Request validation failed.",
                "path": errors[0]["path"] if errors else "",
                "details": {"errors": errors},
            },
        )
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


# ==================== Health & Export Endpoints ====================


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "version": settings.app_version, "database": "connected"}


@app.get("/api/export/osi")
async def export_osi_yaml(db: Session = Depends(get_db)):
    """
    Export OSI-compliant YAML (semantic data only, no UI state)
    This can be used for GitHub snapshots
    """
    datasets_list, _ = crud.get_datasets(db)
    metrics_list = crud.get_metrics(db)

    osi_spec = {
        "version": "1.0",
        "datasets": [
            {
                "id": d.id,
                "name": d.name,
                "type": d.type,
                "description": d.description,
                "owner": d.owner,
                "ai_context": {"instructions": d.ai_instructions, "synonyms": d.ai_synonyms},
                "fields": [
                    {
                        "name": f.name,
                        "data_type": f.data_type,
                        "is_primary_key": f.is_primary_key,
                        "ai_synonyms": f.ai_synonyms,
                    }
                    for f in d.fields
                ],
            }
            for d in datasets_list
        ],
        "metrics": [
            {"id": m.id, "name": m.name, "description": m.description, "formula": m.formula}
            for m in metrics_list
        ],
    }

    return osi_spec


# ==================== Legacy Compatibility Endpoint ====================


@app.get("/spec")
async def get_spec_legacy(db: Session = Depends(get_db)):
    """
    Legacy endpoint for backward compatibility with React Flow frontend
    Transforms SQLite data into React Flow format
    """
    datasets_list, _ = crud.get_datasets(db)
    metrics_list = crud.get_metrics(db)
    relationships_list = crud.get_relationships(db)

    nodes = []

    # Convert datasets to React Flow nodes
    for dataset in datasets_list:
        nodes.append(
            {
                "id": dataset.id,
                "type": "dataset",
                "position": {"x": dataset.position_x, "y": dataset.position_y},
                "data": {
                    "label": dataset.name,
                    "type": dataset.type,  # Include type in data for POST /spec compatibility
                    "description": dataset.description,
                    "owner": dataset.owner,
                    "aiInstructions": dataset.ai_instructions,
                    "aiSynonyms": dataset.ai_synonyms,
                    "columns": [
                        {
                            "name": field.name,
                            "type": field.data_type,
                            "isKey": field.is_primary_key,
                            "aiSynonyms": field.ai_synonyms,
                        }
                        for field in dataset.fields
                    ],
                    "health": min(len(dataset.fields) * 10, 100),
                    # read-only for canvas badges; POST /spec ignores it
                    "synthesisConfig": dataset.synthesis_config,
                    # provenance for multi-source canvas filter (read-only)
                    "datasourceId": dataset.datasource_id,
                    "datasourceName": dataset.datasource_name,
                    "datasourceConnectorType": dataset.datasource_connector_type,
                },
            }
        )

    # Convert metrics to React Flow nodes
    for metric in metrics_list:
        nodes.append(
            {
                "id": metric.id,
                "type": "metric",
                "position": {"x": metric.position_x, "y": metric.position_y},
                "data": {
                    "label": metric.name,
                    "description": metric.description,
                    "logic": metric.formula,
                },
            }
        )

    def _canvas_handle(raw: str | None, *, kind: str, column: str | None) -> str | None:
        """Map connector bare column names to DatasetNode handle ids."""
        if raw and str(raw).startswith("col-"):
            return raw
        col = column or raw
        if not col:
            return raw
        return f"col-{col}-{kind}"

    # Convert relationships to React Flow edges, including metadata
    # so the frontend can display relationship type and column details.
    edges = [
        {
            "id": rel.id,
            "source": rel.source_id,
            "target": rel.target_id,
            "sourceHandle": _canvas_handle(
                rel.source_handle,
                kind="source",
                column=getattr(rel, "source_column", None),
            ),
            "targetHandle": _canvas_handle(
                rel.target_handle,
                kind="target",
                column=getattr(rel, "target_column", None),
            ),
            "data": {
                "relationshipType": rel.relationship_type,
                "columnPairs": rel.column_pairs or [],
                "correlatedFanout": bool(getattr(rel, "correlated_fanout", False)),
                "conditioningColumn": getattr(rel, "conditioning_column", None),
            },
        }
        for rel in relationships_list
    ]

    return {"nodes": nodes, "edges": edges}


_logger = logging.getLogger(__name__)


@app.post("/spec", deprecated=True)
async def save_spec_legacy(data: dict, db: Session = Depends(get_db)):
    """
    **Deprecated** — use the REST endpoints (``/api/datasets``,
    ``/api/metrics``, ``/api/relationships``) instead.

    Legacy POST endpoint for backward compatibility.
    Accepts full graph (nodes + edges) and converts to incremental saves.
    """
    _logger.warning("POST /spec is deprecated; migrate to the REST API endpoints.")
    try:
        nodes = data.get("nodes", [])
        edges = data.get("edges", [])

        # Track existing IDs
        datasets_list, _ = crud.get_datasets(db)
        existing_dataset_ids = {d.id for d in datasets_list}
        existing_metric_ids = {m.id for m in crud.get_metrics(db)}
        existing_relationship_ids = {r.id for r in crud.get_relationships(db)}

        # Process nodes
        for node in nodes:
            node_id = node.get("id")
            node_type = node.get("type")
            node_data = node.get("data", {})
            position = node.get("position", {})

            if node_type == "dataset":
                fields = [
                    FieldSchema(
                        name=col.get("name", ""),
                        data_type=col.get("type", "VARCHAR"),
                        is_primary_key=col.get("isKey", False),
                        ai_synonyms=col.get("aiSynonyms") or [],  # Handle None values
                    )
                    for col in node_data.get("columns", [])
                    if col.get("name", "").strip()  # Skip empty field names
                ]

                # Extract dataset type with fallback, normalizing legacy/unknown values
                VALID_DATASET_TYPES = {"dimension", "fact", "view"}
                dataset_type = node_data.get("type", "dimension")
                if dataset_type not in VALID_DATASET_TYPES:
                    dataset_type = "dimension"  # Normalize 'table' and other legacy values

                if node_id in existing_dataset_ids:
                    # Existing field definitions are owned by the dataset API.
                    # The debounced canvas snapshot can be stale while an edit
                    # modal PATCH is in flight, so it must never replace fields.
                    update_data = DatasetUpdate(
                        name=node_data.get("label"),
                        type=dataset_type,
                        description=node_data.get("description"),
                        owner=node_data.get("owner"),
                        ai_instructions=node_data.get("aiInstructions"),
                        ai_synonyms=node_data.get("aiSynonyms", []),
                        position_x=position.get("x", 0),
                        position_y=position.get("y", 0),
                    )
                    crud.update_dataset(db, node_id, update_data)
                else:
                    # Create new dataset - use DatasetCreate directly with required fields
                    create_data = DatasetCreate(
                        name=node_data.get("label", "Unnamed Dataset"),
                        type=dataset_type,
                        description=node_data.get("description"),
                        owner=node_data.get("owner"),
                        ai_instructions=node_data.get("aiInstructions"),
                        ai_synonyms=node_data.get("aiSynonyms", []),
                        fields=fields,
                        position_x=position.get("x", 0),
                        position_y=position.get("y", 0),
                    )
                    new_dataset = crud.create_dataset(db, create_data)
                    # Override the auto-generated ID with the one from the frontend
                    if new_dataset.id != node_id:
                        db.execute(
                            text("UPDATE datasets SET id = :new_id WHERE id = :old_id"),
                            {"new_id": node_id, "old_id": new_dataset.id},
                        )
                        db.commit()

            elif node_type == "metric":
                update_data = MetricUpdate(
                    name=node_data.get("label"),
                    description=node_data.get("description"),
                    formula=node_data.get("logic", "COUNT(*)"),
                    position_x=position.get("x", 0),
                    position_y=position.get("y", 0),
                )

                if node_id in existing_metric_ids:
                    crud.update_metric(db, node_id, update_data)
                else:
                    create_data = MetricCreate(**update_data.model_dump())
                    new_metric = crud.create_metric(db, create_data)
                    if new_metric.id != node_id:
                        db.execute(
                            text("UPDATE metrics SET id = :new_id WHERE id = :old_id"),
                            {"new_id": node_id, "old_id": new_metric.id},
                        )
                        db.commit()

        # Process edges (relationships)
        current_relationship_ids = set()
        for edge in edges:
            edge_id = edge.get("id")
            current_relationship_ids.add(edge_id)

            if edge_id not in existing_relationship_ids:
                rel_data = RelationshipCreate(
                    id=edge_id,
                    source_id=edge.get("source"),
                    target_id=edge.get("target"),
                    source_handle=edge.get("sourceHandle"),
                    target_handle=edge.get("targetHandle"),
                    relationship_type="one_to_many",
                )
                crud.create_relationship(db, rel_data)

        # Only delete relationships that were removed from the canvas AND
        # are not API/connector-created relationships that may not yet have
        # appeared as React Flow edges (debounced save race after import).
        for rel_id in existing_relationship_ids:
            if rel_id not in current_relationship_ids:
                existing_rel = db.query(Relationship).filter(Relationship.id == rel_id).first()
                if existing_rel and (
                    existing_rel.column_pairs
                    or getattr(existing_rel, "correlated_fanout", False)
                    or getattr(existing_rel, "conditioning_column", None)
                    or getattr(existing_rel, "is_inferred", False)
                    or getattr(existing_rel, "connector_source", None)
                ):
                    continue
                crud.delete_relationship(db, rel_id)

        return {
            "message": "Graph saved successfully (converted to incremental updates)",
            "status": "success",
            "nodes_processed": len(nodes),
            "edges_processed": len(edges),
        }

    except Exception as exc:
        logger.error("Failed to save graph: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Failed to save graph.",
        ) from exc
