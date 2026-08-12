"""Read-only capability discovery; contains no deployment identifiers or secrets."""

from fastapi import APIRouter

from app.core.config import settings
from app.schemas.capabilities import CapabilitiesResponse, GenerationCapabilities

router = APIRouter(prefix="/capabilities", tags=["capabilities"])


@router.get("", response_model=CapabilitiesResponse)
def get_capabilities() -> CapabilitiesResponse:
    return CapabilitiesResponse(
        generation=GenerationCapabilities(
            generation_specs=settings.generation_specs_enabled,
            temporal_generation=settings.temporal_generation_enabled,
            journey_generation=settings.journey_generation_enabled,
            generation_preview=settings.generation_preview_enabled,
            lakehouse_publication=settings.lakehouse_publication_enabled,
            execution_max_tables=settings.generation_execution_max_tables,
            execution_max_rows=settings.generation_execution_max_rows,
            execution_max_active_jobs=settings.generation_execution_max_active_jobs,
        )
    )
