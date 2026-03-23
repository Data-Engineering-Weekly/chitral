"""
Synthetic data generation API routes — /api/synthetic/*

Endpoints:
  POST /api/synthetic/generate                    — kick off async synthesis job
  GET  /api/synthetic/jobs/{job_id}               — poll status + quality score
  GET  /api/synthetic/jobs/{job_id}/download      — stream ZIP of synthetic CSVs

Security:
  - SnowflakeCredentials exist only in request body and in-memory during the job.
    They are never logged or persisted.
  - Real sample DataFrames are discarded after HMASynthesizer.fit() completes.
  - The download response contains only synthetic data.
"""
from __future__ import annotations

import io
import logging
import zipfile
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, make_transient

from app.connectors.base import ConnectorError
from app.connectors.snowflake.client import SnowflakeConfig
from app.connectors.snowflake.profiler import SnowflakeProfiler
from app.connectors.snowflake.sampler import SnowflakeSampler
from app.connectors.snowflake.synthesizer import SDVSynthesizer
from app.connectors.sqlite.client import SQLiteConfig
from app.connectors.sqlite.profiler import SQLiteProfiler
from app.connectors.sqlite.sampler import SQLiteSampler
from app.core.config import settings
from app.core.database import get_db
from app.core.jobs import JobStatus, job_store
from app.crud import crud
from app.schemas.connector import SnowflakeCredentials, SQLiteCredentials
from app.schemas.synthetic import (
    SynthesisJobResponse,
    SynthesisRequest,
    SynthesisStatusResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/synthetic", tags=["synthetic"])

# Shared executor — limited to 4 workers so multiple synthesis jobs don't
# starve the event loop or exhaust Snowflake warehouse compute.
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="synthetic-")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_snowflake_config(creds: SnowflakeCredentials) -> SnowflakeConfig:
    return SnowflakeConfig(
        account=creds.account,
        user=creds.user,
        password=creds.password,
        warehouse=creds.warehouse,
        role=creds.role,
        database=creds.database,
    )


def _build_zip(tables: dict) -> bytes:
    """Serialize a dict of {table_name: DataFrame} into an in-memory ZIP of CSVs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for table_name, df in tables.items():
            csv_bytes = df.to_csv(index=False).encode("utf-8")
            zf.writestr(f"{table_name}.csv", csv_bytes)
    buf.seek(0)
    return buf.read()


def _run_synthesis_pipeline(
    job_id: str,
    config: SnowflakeConfig | SQLiteConfig,
    body: SynthesisRequest,
    datasets: list,
    relationships: list,
) -> None:
    """
    Full synthesis pipeline executed in a background thread.
    Updates job progress at each stage. Never raises — all exceptions
    are caught and stored in job.error with status = FAILED.
    """
    def update(msg: str, status: JobStatus = JobStatus.RUNNING) -> None:
        job_store.update(job_id, status=status, progress_message=msg)

    try:
        # ----------------------------------------------------------------
        # Build dataset/relationship metadata helpers
        # ----------------------------------------------------------------
        table_names = [t.table_name for t in body.tables]
        sample_rows_map = {t.table_name: t.sample_rows for t in body.tables}

        # column_types_map: table_name -> {col_name -> lb_type}
        column_types_map: dict[str, dict[str, str]] = {}
        for ds in datasets:
            column_types_map[ds.name] = {f.name: f.data_type for f in ds.fields}

        # ----------------------------------------------------------------
        # Step 1: Profile full tables
        # ----------------------------------------------------------------
        is_sqlite = isinstance(config, SQLiteConfig)
        connector_label = "SQLite" if is_sqlite else "Snowflake"

        update(f"Profiling {len(table_names)} table(s) from {connector_label}…")
        if is_sqlite:
            profiler = SQLiteProfiler(config)
        else:
            profiler = SnowflakeProfiler(config)

        profiles = profiler.profile_tables(
            database=body.database,
            schema=body.schema_name,
            table_names=table_names,
            column_types_map=column_types_map,
        )

        # Row counts from profiler for TABLESAMPLE estimation
        row_counts = {p.table_name: p.total_rows for p in profiles}

        # Collect JSON schemas for semi-structured column flattening
        json_schemas_map: dict[str, dict] = {}
        for p in profiles:
            if p.json_schemas:
                json_schemas_map[p.table_name] = p.json_schemas

        # Check for empty tables
        empty_tables = [p.table_name for p in profiles if p.total_rows == 0]
        if empty_tables:
            raise ConnectorError(
                f"Table(s) {', '.join(empty_tables)} have no rows to sample. "
                "Synthetic data generation requires at least 1 row per table.",
            )

        # ----------------------------------------------------------------
        # Step 2: Sample rows
        # ----------------------------------------------------------------
        update(f"Sampling up to {max(sample_rows_map.values())} rows per table…")
        if is_sqlite:
            sampler = SQLiteSampler(config)
        else:
            sampler = SnowflakeSampler(config)

        samples = sampler.sample_tables(
            database=body.database,
            schema=body.schema_name,
            table_names=table_names,
            max_rows=max(sample_rows_map.values()),
            row_counts=row_counts,
            json_schemas_map=json_schemas_map,
        )

        # ----------------------------------------------------------------
        # Step 3: Filter relationships to selected tables only
        # ----------------------------------------------------------------
        selected_ds_ids = {ds.id for ds in datasets}
        active_rels = [
            r for r in relationships
            if r.source_id in selected_ds_ids and r.target_id in selected_ds_ids
        ] if body.preserve_relationships else []

        if body.preserve_relationships and not active_rels:
            update(
                "No relationships found between selected tables — "
                "falling back to per-table synthesis.",
                JobStatus.RUNNING,
            )
            job_store.update(
                job_id,
                diagnostic_warnings=["No relationships between selected tables; "
                                     "per-table synthesis used."],
            )

        # ----------------------------------------------------------------
        # Step 4: Train HMASynthesizer
        # ----------------------------------------------------------------
        llm_generator = None
        if settings.openai_api_key:
            from app.connectors.snowflake.llm_json import LLMJsonGenerator
            llm_generator = LLMJsonGenerator(
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                max_concurrent=settings.openai_max_concurrent,
                batch_size=settings.llm_batch_size,
            )

        update("Training SDV synthesizer on sampled data…")
        synthesizer = SDVSynthesizer(
            datasets=datasets,
            relationships=active_rels,
            profiles=profiles,
            llm_generator=llm_generator,
        )
        synthesizer.train(samples)  # samples are del'd inside train()

        # ----------------------------------------------------------------
        # Step 5: Generate synthetic data
        # ----------------------------------------------------------------
        has_json = any(p.json_schemas for p in profiles)
        if llm_generator and has_json:
            update("Generating synthetic data (JSON columns via LLM)…")
        else:
            update("Generating synthetic data…")
        result = synthesizer.generate(scale=body.scale)

        # ----------------------------------------------------------------
        # Step 6: Serialize to ZIP
        # ----------------------------------------------------------------
        update("Serializing to ZIP…")
        zip_bytes = _build_zip(result.tables)

        # ----------------------------------------------------------------
        # Done
        # ----------------------------------------------------------------
        existing_warnings = job_store.get(job_id)
        prior_warnings: list[str] = []
        if existing_warnings:
            prior_warnings = existing_warnings.diagnostic_warnings or []

        job_store.update(
            job_id,
            status=JobStatus.DONE,
            progress_message="Complete",
            result=zip_bytes,
            quality_score=result.quality_score,
            diagnostic_warnings=prior_warnings + result.diagnostic_warnings,
        )

    except ConnectorError as exc:
        job_store.update(
            job_id,
            status=JobStatus.FAILED,
            error=exc.user_message,
            progress_message="Failed",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Synthesis pipeline failed for job %s", job_id)
        # Sanitize message — never include raw data in error
        job_store.update(
            job_id,
            status=JobStatus.FAILED,
            error=f"Synthesis failed: {type(exc).__name__}. Check server logs for details.",
            progress_message="Failed",
        )


# ---------------------------------------------------------------------------
# POST /api/synthetic/generate
# ---------------------------------------------------------------------------

@router.post("/generate", response_model=SynthesisJobResponse, status_code=202)
async def generate_synthetic_data(
    body: SynthesisRequest,
    db: Session = Depends(get_db),
) -> SynthesisJobResponse:
    """
    Start an asynchronous synthetic data generation job.
    Returns a job_id immediately (HTTP 202); poll /jobs/{job_id} for status.
    """
    # ---- Validate all dataset_ids exist ----
    table_names_set = {t.table_name for t in body.tables}
    datasets = []
    for t in body.tables:
        ds = crud.get_dataset(db, t.dataset_id)
        if ds is None:
            raise HTTPException(
                status_code=422,
                detail=f"Dataset '{t.dataset_id}' not found.",
            )
        datasets.append(ds)

    # Validate table_names match dataset names (best-effort)
    ds_names = {ds.name for ds in datasets}
    mismatched = table_names_set - ds_names
    if mismatched:
        raise HTTPException(
            status_code=422,
            detail=f"Table name(s) {mismatched} do not match any imported dataset name.",
        )

    # ---- Fetch relationships between selected datasets ----
    all_rels = crud.get_relationships(db)
    selected_ids = {ds.id for ds in datasets}
    relationships = [
        r for r in all_rels
        if r.source_id in selected_ids and r.target_id in selected_ids
    ]

    # ---- Eagerly load lazy relationships and detach from session ----
    # The background thread won't have access to this request's session,
    # so we must load everything now and detach the ORM objects.
    for ds in datasets:
        _ = ds.fields
    for ds in datasets:
        try:
            make_transient(ds)
        except Exception:  # noqa: BLE001
            pass
    for r in relationships:
        try:
            make_transient(r)
        except Exception:  # noqa: BLE001
            pass

    # ---- Create job and submit to background thread ----
    job = job_store.create()
    if isinstance(body.credentials, SQLiteCredentials):
        config: SnowflakeConfig | SQLiteConfig = SQLiteConfig(
            db_path=body.credentials.db_path,
            database=body.credentials.database,
            schema=body.credentials.schema_name,
        )
    else:
        config = _make_snowflake_config(body.credentials)

    _executor.submit(
        _run_synthesis_pipeline,
        job.id,
        config,
        body,
        datasets,
        relationships,
    )

    return SynthesisJobResponse(
        job_id=job.id,
        status=JobStatus.PENDING,
        message=f"Synthesis job queued for {len(datasets)} table(s).",
    )


# ---------------------------------------------------------------------------
# GET /api/synthetic/jobs/{job_id}
# ---------------------------------------------------------------------------

@router.get("/jobs/{job_id}", response_model=SynthesisStatusResponse)
async def get_synthesis_job_status(job_id: str) -> SynthesisStatusResponse:
    """Poll the status of a synthesis job."""
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

    download_url = (
        f"/api/synthetic/jobs/{job_id}/download"
        if job.status == JobStatus.DONE
        else None
    )

    return SynthesisStatusResponse(
        job_id=job.id,
        status=job.status,
        progress_message=job.progress_message,
        quality_score=job.quality_score,
        diagnostic_warnings=job.diagnostic_warnings,
        download_url=download_url,
        error=job.error,
    )


# ---------------------------------------------------------------------------
# GET /api/synthetic/jobs/{job_id}/download
# ---------------------------------------------------------------------------

@router.get("/jobs/{job_id}/download")
async def download_synthetic_data(job_id: str) -> StreamingResponse:
    """
    Stream the synthetic data ZIP for a completed job.
    Returns HTTP 409 if the job is not yet done.
    The ZIP bytes are released from memory after this call.
    """
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    if job.status != JobStatus.DONE:
        raise HTTPException(
            status_code=409,
            detail=f"Job is not ready for download (status: {job.status}).",
        )
    if job.result is None:
        raise HTTPException(
            status_code=410,
            detail="Download has already been claimed or expired.",
        )

    zip_bytes: bytes = job.result
    # Free memory — caller has the bytes, job no longer needs them
    job_store.discard_result(job_id)

    return StreamingResponse(
        io.BytesIO(zip_bytes),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="synthetic_data_{job_id}.zip"',
            "Content-Length": str(len(zip_bytes)),
        },
    )
