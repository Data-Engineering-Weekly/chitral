"""Models package — Option B: domain-named modules re-exported from __init__.py"""

from app.models.base import Base
from app.models.dataset import Dataset, Field
from app.models.datasource import DataSource
from app.models.generation_execution import GenerationExecutionEvent, GenerationExecutionRecord
from app.models.generation_spec import GenerationSpecRecord, GenerationSpecVersion
from app.models.metric import Metric
from app.models.relationship import AuditLog, Relationship

__all__ = [
    "AuditLog",
    "Base",
    "DataSource",
    "Dataset",
    "Field",
    "GenerationExecutionEvent",
    "GenerationExecutionRecord",
    "GenerationSpecRecord",
    "GenerationSpecVersion",
    "Metric",
    "Relationship",
]
