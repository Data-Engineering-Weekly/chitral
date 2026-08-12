"""Public, non-secret server capability contract for progressive UI disclosure."""

from pydantic import BaseModel, ConfigDict


class GenerationCapabilities(BaseModel):
    generation_specs: bool
    temporal_generation: bool
    journey_generation: bool
    generation_preview: bool
    lakehouse_publication: bool
    execution_max_tables: int
    execution_max_rows: int
    execution_max_active_jobs: int

    model_config = ConfigDict(extra="forbid", frozen=True)


class CapabilitiesResponse(BaseModel):
    schema_version: int = 1
    generation: GenerationCapabilities

    model_config = ConfigDict(extra="forbid", frozen=True)
