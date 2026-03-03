"""Schemas package — Option B: domain-named modules re-exported from __init__.py"""
from app.schemas.dataset import (
    FieldSchema,
    DatasetCreate,
    DatasetUpdate,
    DatasetResponse,
    LineageStats,
    LineageResponse,
    PaginatedDatasetsResponse,
)
from app.schemas.metric import (
    MetricCreate,
    MetricUpdate,
    MetricResponse,
)
from app.schemas.relationship import (
    RelationshipCreate,
    RelationshipResponse,
    ErrorResponse,
    SuccessResponse,
)
from app.schemas.connector import (
    SnowflakeCredentials,
    TableSelector,
    SnowflakeTestResponse,
    TableInfoSchema,
    IntrospectRequest,
    InferRelationshipsRequest,
    InferRelationshipsResponse,
    InferredRelationshipSchema,
    ImportRequest,
    ImportResponse,
)
from app.schemas.synthetic import (
    TableSynthesisConfig,
    SynthesisRequest,
    SynthesisJobResponse,
    SynthesisStatusResponse,
)

__all__ = [
    # Dataset
    "FieldSchema",
    "DatasetCreate",
    "DatasetUpdate",
    "DatasetResponse",
    "LineageStats",
    "LineageResponse",
    "PaginatedDatasetsResponse",
    # Metric
    "MetricCreate",
    "MetricUpdate",
    "MetricResponse",
    # Relationship
    "RelationshipCreate",
    "RelationshipResponse",
    "ErrorResponse",
    "SuccessResponse",
    # Connector
    "SnowflakeCredentials",
    "TableSelector",
    "SnowflakeTestResponse",
    "TableInfoSchema",
    "IntrospectRequest",
    "InferRelationshipsRequest",
    "InferRelationshipsResponse",
    "InferredRelationshipSchema",
    "ImportRequest",
    "ImportResponse",
    # Synthetic
    "TableSynthesisConfig",
    "SynthesisRequest",
    "SynthesisJobResponse",
    "SynthesisStatusResponse",
]
