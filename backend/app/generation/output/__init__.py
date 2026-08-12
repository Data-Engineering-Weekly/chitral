"""Transactional output contracts and the downloadable Parquet reference adapter."""

from app.generation.output.iceberg import IcebergOutputAdapter
from app.generation.output.iceberg_rest import (
    IcebergRestDestination,
    PyIcebergRestCatalogClient,
)
from app.generation.output.parquet import ParquetOutputAdapter
from app.generation.output.publisher import OutputBatch, OutputPublisher
from app.generation.output.registry import OutputAdapterRegistry
from app.generation.output.types import (
    OutputAdapterError,
    OutputManifest,
    OutputPlan,
    OutputStageSummary,
    OutputValidation,
)

__all__ = [
    "IcebergOutputAdapter",
    "IcebergRestDestination",
    "OutputAdapterError",
    "OutputAdapterRegistry",
    "OutputBatch",
    "OutputManifest",
    "OutputPlan",
    "OutputPublisher",
    "OutputStageSummary",
    "OutputValidation",
    "ParquetOutputAdapter",
    "PyIcebergRestCatalogClient",
]
