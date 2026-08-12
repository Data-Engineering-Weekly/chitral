"""Short HTTP handlers for the generation specification lifecycle."""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.generation.preview import GenerationPreviewService, PreviewError
from app.generation.specs.compiler import GenerationPlan
from app.schemas.generation_spec import (
    GenerationExecutionRequest,
    GenerationPreviewRequest,
    GenerationPreviewResponse,
    GenerationSpecCloneRequest,
    GenerationSpecCreateRequest,
    GenerationSpecDraftResponse,
    GenerationSpecPublishRequest,
    GenerationSpecSummaryResponse,
    GenerationSpecUpdateRequest,
    GenerationSpecValidationResponse,
    GenerationSpecVersionResponse,
    PaginatedGenerationSpecsResponse,
)
from app.schemas.synthetic import SynthesisJobResponse, SynthesisRequest, TableSynthesisConfig
from app.services.generation_specs import (
    DraftAlreadyPublished,
    DraftRevisionConflict,
    DraftView,
    DuplicatePublishedContent,
    GenerationSpecNotFound,
    GenerationSpecService,
    IdempotencyConflict,
    PublishedView,
    SpecificationPayloadTooLarge,
    SpecificationValidationFailed,
)

router = APIRouter(prefix="/generation-specs", tags=["generation-specs"])


class GenerationSpecAPIError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        path: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.path = path
        self.details = details or {}
        super().__init__(message)


def require_generation_specs_enabled() -> None:
    if not settings.generation_specs_enabled:
        raise GenerationSpecAPIError(404, "NOT_FOUND", "Resource not found.")


def require_generation_preview_enabled() -> None:
    require_generation_specs_enabled()
    if not settings.generation_preview_enabled:
        raise GenerationSpecAPIError(404, "NOT_FOUND", "Resource not found.")


def _raise_service_error(exc: Exception) -> NoReturn:
    if isinstance(exc, GenerationSpecNotFound):
        raise GenerationSpecAPIError(404, "GENERATION_SPEC_NOT_FOUND", "Specification not found.")
    if isinstance(exc, DraftRevisionConflict):
        raise GenerationSpecAPIError(
            409,
            "DRAFT_REVISION_CONFLICT",
            "The draft changed; reload it before retrying.",
            details={"current_revision": exc.current_revision},
        )
    if isinstance(exc, (DraftAlreadyPublished, DuplicatePublishedContent)):
        raise GenerationSpecAPIError(
            409,
            "PUBLISHED_VERSION_CONFLICT",
            "This draft content has already been published.",
        )
    if isinstance(exc, IdempotencyConflict):
        raise GenerationSpecAPIError(
            409,
            "IDEMPOTENCY_KEY_CONFLICT",
            "The idempotency key was already used with different content.",
        )
    if isinstance(exc, SpecificationPayloadTooLarge):
        raise GenerationSpecAPIError(
            413,
            "SPEC_PAYLOAD_TOO_LARGE",
            "Canonical specification payload exceeds the configured limit.",
            details={"actual": exc.actual, "maximum": exc.maximum},
        )
    if isinstance(exc, SpecificationValidationFailed):
        raise GenerationSpecAPIError(
            422,
            "SPEC_VALIDATION_FAILED",
            "Specification contains blocking validation errors.",
            details={
                "diagnostics": [item.model_dump(mode="json") for item in exc.result.diagnostics]
            },
        )
    raise exc


def _draft_response(view: DraftView) -> GenerationSpecDraftResponse:
    record = view.record
    return GenerationSpecDraftResponse(
        spec_id=record.id,
        name=record.name,
        state=record.state,
        draft_revision=record.draft_revision,
        etag=view.etag,
        schema_version=record.schema_version,
        specification=view.specification,
        content_hash=record.content_hash,
        engine_version=record.engine_version,
        last_published_version=record.last_published_version,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _version_response(view: PublishedView) -> GenerationSpecVersionResponse:
    record = view.record
    plan = _published_plan(record.compiled_plan)
    return GenerationSpecVersionResponse(
        spec_id=record.spec_id,
        version=record.version,
        state=record.state,
        name=record.name,
        schema_version=record.schema_version,
        specification=view.specification,
        compilation=plan,
        content_hash=record.content_hash,
        engine_version=record.engine_version,
        audit_event_id=record.audit_event_id,
        created_at=record.created_at,
        published_at=record.published_at,
    )


def _published_plan(payload: dict[str, object] | None) -> GenerationPlan:
    if payload is None:
        raise GenerationSpecAPIError(
            409,
            "PUBLISHED_PLAN_UNAVAILABLE",
            "This historical version predates immutable plan persistence; clone and republish it.",
        )
    return GenerationPlan.model_validate(payload)


def _check_if_match(if_match: str | None, view: DraftView) -> None:
    if if_match is not None and if_match != view.etag:
        raise GenerationSpecAPIError(
            409,
            "DRAFT_ETAG_CONFLICT",
            "The draft ETag does not match the current revision.",
            details={"current_etag": view.etag},
        )


@router.post(
    "",
    response_model=GenerationSpecDraftResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def create_generation_spec(
    body: GenerationSpecCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
    ),
    db: Session = Depends(get_db),
) -> GenerationSpecDraftResponse:
    try:
        view = GenerationSpecService(db).create_draft(
            body.specification,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        _raise_service_error(exc)
    response.headers["ETag"] = view.etag
    return _draft_response(view)


@router.get(
    "",
    response_model=PaginatedGenerationSpecsResponse,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def list_generation_specs(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedGenerationSpecsResponse:
    views, total = GenerationSpecService(db).list_drafts(offset=offset, limit=limit)
    return PaginatedGenerationSpecsResponse(
        items=[
            GenerationSpecSummaryResponse(
                spec_id=view.record.id,
                name=view.record.name,
                state=view.record.state,
                draft_revision=view.record.draft_revision,
                content_hash=view.record.content_hash,
                last_published_version=view.record.last_published_version,
                updated_at=view.record.updated_at,
            )
            for view in views
        ],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.get(
    "/{spec_id}/draft",
    response_model=GenerationSpecDraftResponse,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def get_generation_spec_draft(
    spec_id: str,
    response: Response,
    db: Session = Depends(get_db),
) -> GenerationSpecDraftResponse:
    try:
        view = GenerationSpecService(db).get_draft(spec_id)
    except Exception as exc:
        _raise_service_error(exc)
    response.headers["ETag"] = view.etag
    return _draft_response(view)


@router.put(
    "/{spec_id}/draft",
    response_model=GenerationSpecDraftResponse,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def replace_generation_spec_draft(
    spec_id: str,
    body: GenerationSpecUpdateRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    db: Session = Depends(get_db),
) -> GenerationSpecDraftResponse:
    service = GenerationSpecService(db)
    try:
        current = service.get_draft(spec_id)
        _check_if_match(if_match, current)
        view = service.replace_draft(
            spec_id,
            expected_revision=body.expected_revision,
            specification=body.specification,
        )
    except Exception as exc:
        _raise_service_error(exc)
    response.headers["ETag"] = view.etag
    return _draft_response(view)


@router.post(
    "/{spec_id}/validate",
    response_model=GenerationSpecValidationResponse,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def validate_generation_spec(
    spec_id: str,
    db: Session = Depends(get_db),
) -> GenerationSpecValidationResponse:
    service = GenerationSpecService(db)
    try:
        draft = service.get_draft(spec_id)
        result = service.validate(spec_id)
    except Exception as exc:
        _raise_service_error(exc)
    return GenerationSpecValidationResponse(
        spec_id=spec_id,
        draft_revision=draft.record.draft_revision,
        content_hash=draft.record.content_hash,
        compilation=result,
    )


@router.post(
    "/{spec_id}/publish",
    response_model=GenerationSpecVersionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def publish_generation_spec(
    spec_id: str,
    body: GenerationSpecPublishRequest,
    db: Session = Depends(get_db),
) -> GenerationSpecVersionResponse:
    try:
        view = GenerationSpecService(db).publish(
            spec_id,
            expected_revision=body.expected_revision,
        )
    except Exception as exc:
        _raise_service_error(exc)
    return _version_response(view)


@router.get(
    "/{spec_id}/versions/{version}",
    response_model=GenerationSpecVersionResponse,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def get_generation_spec_version(
    spec_id: str,
    version: int,
    db: Session = Depends(get_db),
) -> GenerationSpecVersionResponse:
    try:
        view = GenerationSpecService(db).get_version(spec_id, version)
    except Exception as exc:
        _raise_service_error(exc)
    return _version_response(view)


@router.post(
    "/{spec_id}/versions/{version}/preview",
    response_model=GenerationPreviewResponse,
    dependencies=[Depends(require_generation_preview_enabled)],
)
def preview_generation_spec_version(
    spec_id: str,
    version: int,
    body: GenerationPreviewRequest,
    db: Session = Depends(get_db),
) -> GenerationPreviewResponse:
    try:
        view = GenerationSpecService(db).get_version(spec_id, version)
        plan = _published_plan(view.record.compiled_plan)
        return GenerationPreviewService().preview(
            spec_id=spec_id,
            version=version,
            specification=view.specification,
            plan=plan,
            rows_per_table=body.rows_per_table,
        )
    except PreviewError as exc:
        raise GenerationSpecAPIError(exc.status_code, exc.code, str(exc)) from exc
    except Exception as exc:
        _raise_service_error(exc)


@router.post(
    "/{spec_id}/versions/{version}/execute",
    response_model=SynthesisJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_generation_specs_enabled)],
)
async def execute_generation_spec_version(
    spec_id: str,
    version: int,
    body: GenerationExecutionRequest,
    db: Session = Depends(get_db),
) -> SynthesisJobResponse:
    """Execute the exact compiled plan belonging to an immutable version."""

    try:
        view = GenerationSpecService(db).get_version(spec_id, version)
    except Exception as exc:
        _raise_service_error(exc)
    plan = _published_plan(view.record.compiled_plan)
    if plan.mode.value == "temporal_dataset" and not settings.temporal_generation_enabled:
        raise GenerationSpecAPIError(404, "NOT_FOUND", "Resource not found.")
    if plan.mode.value == "journey_scenario" and not settings.journey_generation_enabled:
        raise GenerationSpecAPIError(404, "NOT_FOUND", "Resource not found.")
    output = next((item for item in plan.outputs if item.output_id == body.output_id), None)
    if output is None:
        raise GenerationSpecAPIError(
            422,
            "OUTPUT_DEFINITION_UNAVAILABLE",
            "The requested immutable output definition is unavailable.",
        )
    if output.output_type != "parquet":
        raise GenerationSpecAPIError(
            422,
            "OUTPUT_EXECUTION_UNAVAILABLE",
            "This server has no registered execution destination for the requested output.",
        )
    from app.api.synthetic import submit_synthetic_data

    request = SynthesisRequest(
        datasource_id=body.datasource_id,
        tables=[
            TableSynthesisConfig(
                dataset_id=item.dataset_id,
                table_name=item.source_name,
                output_rows=item.output_rows,
            )
            for item in plan.datasets
        ],
        preserve_relationships=bool(plan.relationships),
        scale=body.scale,
        seed=body.seed if body.seed is not None else view.specification.seed_policy.explicit_seed,
    )
    try:
        return await submit_synthetic_data(
            request,
            db,
            generation_plan=plan,
            spec_id=spec_id,
            spec_version=version,
        )
    except HTTPException as exc:
        raise GenerationSpecAPIError(
            exc.status_code,
            "GENERATION_EXECUTION_REJECTED",
            str(exc.detail),
        ) from exc


@router.post(
    "/{spec_id}/versions/{version}/clone",
    response_model=GenerationSpecDraftResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_generation_specs_enabled)],
)
def clone_generation_spec_version(
    spec_id: str,
    version: int,
    body: GenerationSpecCloneRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
    ),
    db: Session = Depends(get_db),
) -> GenerationSpecDraftResponse:
    try:
        view = GenerationSpecService(db).clone_version(
            spec_id,
            version,
            name=body.name,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        _raise_service_error(exc)
    response.headers["ETag"] = view.etag
    return _draft_response(view)
