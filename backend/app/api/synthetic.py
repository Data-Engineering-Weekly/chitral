"""
Synthetic data generation API routes — /api/synthetic/*

Endpoints:
  POST /api/synthetic/generate                    — kick off async synthesis job
  GET  /api/synthetic/jobs/{job_id}               — poll status + quality score
  GET  /api/synthetic/jobs/{job_id}/download      — stream ZIP of synthetic CSVs

Security:
  - SnowflakeCredentials exist only in request body and in-memory during the job.
    They are never logged or persisted.
  - Profiling is aggregate-only; the few-shot sampler (opt-in LLM JSON tier)
    holds a small number of real rows in memory only for prompt assembly.
  - The download response contains only synthetic data.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, make_transient

from app.connectors.base import ConnectorError, ConnectorProfileProvider
from app.connectors.mongodb.client import MongoDBConfig
from app.connectors.mongodb.profiler import MongoDBProfiler
from app.connectors.mongodb.sampler import MongoDBSampler
from app.connectors.mysql.client import MySQLConfig
from app.connectors.mysql.profiler import MySQLProfiler
from app.connectors.mysql.sampler import MySQLSampler
from app.connectors.postgres.client import PostgresConfig
from app.connectors.postgres.profiler import PostgresProfiler
from app.connectors.postgres.sampler import PostgresSampler
from app.connectors.snowflake.client import SnowflakeConfig
from app.connectors.snowflake.profiler import SnowflakeProfiler
from app.connectors.snowflake.sampler import SnowflakeSampler
from app.connectors.sqlite.client import SQLiteConfig
from app.connectors.sqlite.profiler import SQLiteProfiler
from app.connectors.sqlite.sampler import SQLiteSampler
from app.core.config import settings
from app.core.database import get_db
from app.core.jobs import JobStatus, job_store
from app.crud import crud
from app.schemas.connector import (
    MongoDBCredentials,
    MySQLCredentials,
    PostgresCredentials,
    SnowflakeCredentials,
    SQLiteCredentials,
)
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


def _make_postgres_config(creds: PostgresCredentials) -> PostgresConfig:
    return PostgresConfig(
        host=creds.host,
        port=creds.port,
        user=creds.user,
        password=creds.password,
        database=creds.database,
        sslmode=creds.sslmode,
    )


def _make_mysql_config(creds: MySQLCredentials) -> MySQLConfig:
    return MySQLConfig(
        host=creds.host,
        port=creds.port,
        user=creds.user,
        password=creds.password,
        database=creds.database,
        ssl=creds.ssl,
    )


def _make_mongodb_config(creds: MongoDBCredentials) -> MongoDBConfig:
    return MongoDBConfig(uri=creds.uri)


_ConnectorConfig = SnowflakeConfig | SQLiteConfig | PostgresConfig | MySQLConfig | MongoDBConfig


def _connector_label(config: _ConnectorConfig) -> str:
    if isinstance(config, SQLiteConfig):
        return "SQLite"
    if isinstance(config, PostgresConfig):
        return "PostgreSQL"
    if isinstance(config, MySQLConfig):
        return "MySQL"
    if isinstance(config, MongoDBConfig):
        return "MongoDB"
    return "Snowflake"


def _profiler_for_config(config: _ConnectorConfig):
    if isinstance(config, SQLiteConfig):
        return SQLiteProfiler(config)
    if isinstance(config, PostgresConfig):
        return PostgresProfiler(config)
    if isinstance(config, MySQLConfig):
        return MySQLProfiler(config)
    if isinstance(config, MongoDBConfig):
        return MongoDBProfiler(config)
    return SnowflakeProfiler(config)


def _sampler_for_config(config: _ConnectorConfig):
    if isinstance(config, SQLiteConfig):
        return SQLiteSampler(config)
    if isinstance(config, PostgresConfig):
        return PostgresSampler(config)
    if isinstance(config, MySQLConfig):
        return MySQLSampler(config)
    if isinstance(config, MongoDBConfig):
        return MongoDBSampler(config)
    return SnowflakeSampler(config)


def _run_synthesis_pipeline(
    job_id: str,
    config: _ConnectorConfig,
    body: SynthesisRequest,
    datasets: list,
    relationships: list,
    sink_spec: dict | None = None,
) -> None:
    """
    Full synthesis pipeline executed in a background thread.
    Updates job progress at each stage. Never raises — all exceptions
    are caught and stored in job.error with status = FAILED.
    """

    def update(
        msg: str,
        status: JobStatus = JobStatus.RUNNING,
        step: str | None = None,
    ) -> None:
        fields: dict = {"status": status, "progress_message": msg}
        if step is not None:
            fields["progress_step"] = step
        job_store.update(job_id, **fields)

    try:
        # ----------------------------------------------------------------
        # Build dataset/relationship metadata helpers
        # ----------------------------------------------------------------
        table_names = [t.table_name for t in body.tables]

        # column_types_map: table_name -> {col_name -> lb_type}
        column_types_map: dict[str, dict[str, str]] = {}
        for ds in datasets:
            column_types_map[ds.name] = {f.name: f.data_type for f in ds.fields}

        # ----------------------------------------------------------------
        # Step 1: Profile full tables (via the pluggable ProfileProvider —
        # the default provider runs SynthLayer's aggregate SQL profilers;
        # an external profiling system can be swapped in here)
        # ----------------------------------------------------------------
        is_sqlite = isinstance(config, SQLiteConfig)
        connector_label = _connector_label(config)

        update(
            f"Profiling {len(table_names)} table(s) from {connector_label}…",
            step="profiling",
        )
        profiler = _profiler_for_config(config)
        provider = ConnectorProfileProvider(profiler)

        # Discriminator columns from each dataset's persisted synthesis_config
        discriminator_map: dict[str, str] = {}
        for ds in datasets:
            cfg = getattr(ds, "synthesis_config", None) or {}
            if cfg.get("discriminator_column"):
                discriminator_map[ds.name] = cfg["discriminator_column"]

        profiles = provider.get_table_profiles(
            database=body.database,
            schema=body.schema_name,
            table_names=table_names,
            column_types_map=column_types_map,
            discriminator_map=discriminator_map or None,
        )

        # Row counts from profiler for TABLESAMPLE estimation (few-shot sampling)
        row_counts = {p.table_name: p.total_rows for p in profiles}

        # JSON schemas (drives raw json_samples extraction during few-shot)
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
        # Step 2: Filter relationships to selected tables only
        # ----------------------------------------------------------------
        selected_ds_ids = {ds.id for ds in datasets}
        active_rels = (
            [
                r
                for r in relationships
                if r.source_id in selected_ds_ids and r.target_id in selected_ds_ids
            ]
            if body.preserve_relationships
            else []
        )

        if body.preserve_relationships and not active_rels:
            update(
                "No relationships found between selected tables — "
                "falling back to per-table synthesis.",
                JobStatus.RUNNING,
            )
            job_store.update(
                job_id,
                diagnostic_warnings=[
                    "No relationships between selected tables; per-table synthesis used."
                ],
            )

        # ----------------------------------------------------------------
        # Step 3: Generate (profile engine streams Parquet artifacts to
        # disk and completes the job itself)
        # ----------------------------------------------------------------
        _run_profile_engine(
            job_id,
            body,
            datasets,
            active_rels,
            profiles,
            provider,
            update,
            config=config,
            is_sqlite=is_sqlite,
            row_counts=row_counts,
            json_schemas_map=json_schemas_map,
            sink_spec=sink_spec,
        )

    except ConnectorError as exc:
        job_store.update(
            job_id,
            status=JobStatus.FAILED,
            error=exc.user_message,
            progress_message="Failed",
        )
    except Exception as exc:
        logger.exception("Synthesis pipeline failed for job %s", job_id)
        # Sanitize message — never include raw data in error
        job_store.update(
            job_id,
            status=JobStatus.FAILED,
            error=f"Synthesis failed: {type(exc).__name__}. Check server logs for details.",
            progress_message="Failed",
        )


def _run_profile_engine(
    job_id: str,
    body: SynthesisRequest,
    datasets: list,
    active_rels: list,
    profiles: list,
    provider: ConnectorProfileProvider,
    update,
    config=None,
    is_sqlite: bool = False,
    row_counts: dict | None = None,
    json_schemas_map: dict | None = None,
    sink_spec: dict | None = None,
) -> None:
    """Profile-driven engine: no sampling, no model training — generate
    directly from the enriched profiles + relationship fan-out stats,
    streaming Parquet record batches to disk-backed job artifacts. Memory
    stays bounded at one batch regardless of total row count."""
    from app.core.artifacts import (
        ParquetArtifactWriter,
        create_job_dir,
        delete_job_dir,
    )
    from app.generation.engine import ProfileSynthesizer
    from app.generation.graph import resolve_join_columns

    seed = body.seed if body.seed is not None else secrets.randbelow(2**31)
    job_store.update(job_id, engine="profile", seed=seed)

    # Fan-out profiling for active relationships
    id_to_name = {ds.id: ds.name for ds in datasets}
    rel_specs = []
    for rel in active_rels:
        parent = id_to_name.get(rel.source_id)
        child = id_to_name.get(rel.target_id)
        if not parent or not child:
            continue
        parent_col, child_col = resolve_join_columns(rel)
        if parent_col and child_col:
            rel_specs.append((parent, parent_col, child, child_col))

    rel_profiles = []
    if rel_specs:
        update(
            f"Profiling fan-out for {len(rel_specs)} relationship(s)…",
            step="fanout",
        )
        rel_profiles = provider.get_relationship_profiles(
            body.database,
            body.schema_name,
            rel_specs,
        )

    # Cross-table conditioning: child columns profiled per parent-attribute
    # group over the join. A child's own discriminator takes precedence.
    cond_specs = []
    for rel in active_rels:
        cond_col = getattr(rel, "conditioning_column", None)
        if not cond_col:
            continue
        parent = id_to_name.get(rel.source_id)
        child = id_to_name.get(rel.target_id)
        if not parent or not child:
            continue
        parent_col, child_col = resolve_join_columns(rel)
        if not parent_col or not child_col:
            continue
        child_ds = next((d for d in datasets if d.name == child), None)
        child_cfg = (getattr(child_ds, "synthesis_config", None) or {}) if child_ds else {}
        if child_cfg.get("discriminator_column"):
            existing = job_store.get(job_id)
            prior = (existing.diagnostic_warnings or []) if existing else []
            job_store.update(
                job_id,
                diagnostic_warnings=[
                    *prior,
                    f"{child}: has its own discriminator column; cross-table "
                    f"conditioning on {parent}.{cond_col} skipped.",
                ],
            )
            continue
        cond_specs.append((parent, parent_col, cond_col, child, child_col))

    conditioned = []
    if cond_specs:
        update(
            f"Profiling cross-table conditioning for {len(cond_specs)} relationship(s)…",
            step="fanout",
        )
        conditioned = provider.get_conditioned_child_profiles(
            body.database,
            body.schema_name,
            cond_specs,
            table_profiles={p.table_name: p for p in profiles},
        )

    row_targets = {t.table_name: t.output_rows for t in body.tables if t.output_rows}

    # Opt-in LLM template tier: one upfront LLM call per configured JSON
    # column (template pool), then sample+mutate at scale — cost is O(1)
    # per column. Unconfigured JSON columns use the structural generator.
    llm_json_columns = {
        (t.table_name, col) for t in body.tables for col in (t.llm_json_columns or [])
    }
    llm_generator = None
    if llm_json_columns:
        if settings.openai_api_key:
            from app.connectors.snowflake.llm_json import LLMJsonGenerator

            llm_generator = LLMJsonGenerator(
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                max_concurrent=settings.openai_max_concurrent,
                batch_size=settings.llm_batch_size,
            )
        else:
            existing = job_store.get(job_id)
            prior = (existing.diagnostic_warnings or []) if existing else []
            job_store.update(
                job_id,
                diagnostic_warnings=[
                    *prior,
                    "llm_json_columns configured but no OpenAI API key set; "
                    "using structural JSON generation.",
                ],
            )

    synthesizer = ProfileSynthesizer(
        datasets=datasets,
        relationships=active_rels,
        profiles=profiles,
        rel_profiles=rel_profiles,
        llm_generator=llm_generator,
        llm_json_columns=llm_json_columns,
        seed=seed,
        row_targets=row_targets,
        conditioned_profiles=conditioned,
    )

    # Few-shot examples for LLM template prompts: small sample of ONLY the
    # configured tables (the structural tier never samples rows).
    samples = []
    if llm_generator is not None and settings.llm_include_few_shot and config is not None:
        llm_tables = sorted({t for t, _ in llm_json_columns})
        update(
            f"Sampling few-shot JSON examples from {len(llm_tables)} table(s)…",
            step="generating",
        )
        sampler = _sampler_for_config(config)
        try:
            samples = sampler.sample_tables(
                database=body.database,
                schema=body.schema_name,
                table_names=llm_tables,
                max_rows=50,
                row_counts=row_counts or {},
                json_schemas_map=json_schemas_map or {},
            )
        except ConnectorError:
            logger.warning("Few-shot sampling failed; LLM templates proceed without examples.")

    synthesizer.train(samples)

    update("Generating synthetic data (profile engine)…", step="generating")

    def gen_progress(msg: str) -> None:
        update(msg, step="scoring" if msg.startswith("Scoring") else "generating")

    job_dir = create_job_dir(job_id, settings.artifact_dir)
    try:
        with ParquetArtifactWriter(job_dir) as writer:
            score, warnings = synthesizer.generate_to_sink(
                writer.write_batch,
                scale=body.scale,
                progress=gen_progress,
            )
    except Exception:
        delete_job_dir(str(job_dir))
        raise

    # ----------------------------------------------------------------
    # Optional sink: materialize the generated tables into the target
    # database. A sink failure never loses the run — artifacts stay
    # downloadable and the failure surfaces as a job warning.
    # ----------------------------------------------------------------
    complete_msg = "Complete"
    if sink_spec is not None:
        from app.generation.sink import (
            write_artifacts_to_snowflake,
            write_artifacts_to_sqlite,
        )

        job_store.update(job_id, sink_name=sink_spec["name"])
        table_names = [t.table_name for t in body.tables]
        update(f"Writing tables to sink '{sink_spec['name']}'…", step="writing")
        try:
            sink_config = sink_spec["config"]
            if isinstance(sink_config, SQLiteConfig):
                written = write_artifacts_to_sqlite(
                    str(job_dir),
                    sink_config.db_path,
                    table_names,
                    progress=lambda m: update(m, step="writing"),
                )
            else:
                written = write_artifacts_to_snowflake(
                    str(job_dir),
                    sink_config,
                    sink_spec["database"],
                    sink_spec["schema_name"],
                    table_names,
                    progress=lambda m: update(m, step="writing"),
                )
            complete_msg = f"Complete — wrote {written} table(s) to sink '{sink_spec['name']}'"
        except Exception:
            logger.exception("Sink write failed for job %s", job_id)
            warnings = [
                *warnings,
                "Sink write failed. Generated data is still available for download. "
                "Check server logs for details.",
            ]
            complete_msg = "Complete — sink write failed (see warnings)"

    existing = job_store.get(job_id)
    prior_warnings = (existing.diagnostic_warnings or []) if existing else []
    job_store.update(
        job_id,
        status=JobStatus.DONE,
        progress_message=complete_msg,
        artifact_dir=str(job_dir),
        quality_score=score,
        diagnostic_warnings=prior_warnings + warnings,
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
        r for r in all_rels if r.source_id in selected_ids and r.target_id in selected_ids
    ]

    # ---- Eagerly load lazy relationships and detach from session ----
    # The background thread won't have access to this request's session,
    # so we must load everything now and detach the ORM objects.
    for ds in datasets:
        _ = ds.fields
    for ds in datasets:
        with contextlib.suppress(Exception):
            make_transient(ds)
    for r in relationships:
        with contextlib.suppress(Exception):
            make_transient(r)

    # ---- Resolve authentication: saved data source or inline credentials ----
    if body.datasource_id is not None:
        from app.api.datasources import build_credentials

        source = crud.get_datasource(db, body.datasource_id)
        if source is None:
            raise HTTPException(
                status_code=422,
                detail=f"Data source '{body.datasource_id}' not found.",
            )
        if (source.role or "source") != "source":
            raise HTTPException(
                status_code=422,
                detail=f"Data source '{source.name}' is a sink — pick a "
                "source connection (real data) to generate from.",
            )
        creds = build_credentials(source)
        # the source's stored database/schema win — the UI sends neither
        body = body.model_copy(
            update={
                "database": source.database,
                "schema_name": source.schema_name,
            }
        )
    else:
        creds = body.credentials

    # ---- Resolve the optional sink (synthetic data destination) ----
    sink_spec: dict | None = None
    if body.sink_id is not None:
        from app.api.datasources import build_credentials as _build_creds

        sink = crud.get_datasource(db, body.sink_id)
        if sink is None:
            raise HTTPException(
                status_code=422,
                detail=f"Sink '{body.sink_id}' not found.",
            )
        if (sink.role or "source") != "sink":
            raise HTTPException(
                status_code=422,
                detail=f"Connection '{sink.name}' is a source — pick a "
                "connection saved with the sink role to write into.",
            )
        sink_creds = _build_creds(sink)
        if isinstance(sink_creds, SQLiteCredentials):
            sink_config: _ConnectorConfig = SQLiteConfig(
                db_path=sink_creds.db_path,
                database=sink_creds.database,
                schema=sink_creds.schema_name,
            )
        elif isinstance(
            sink_creds,
            (PostgresCredentials, MySQLCredentials, MongoDBCredentials),
        ):
            # Same limitation for all three: generation/sink.py only has
            # writers for SQLite and Snowflake — no Postgres/MySQL/MongoDB
            # materialization path yet.
            _sink_labels = {
                "postgres": "PostgreSQL",
                "mysql": "MySQL",
                "mongodb": "MongoDB",
            }
            label = _sink_labels.get(
                sink_creds.connector_type,
                sink_creds.connector_type,
            )
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{label} sink writes are not implemented yet — "
                    "synthetic data can only be materialized into SQLite "
                    "or Snowflake sinks."
                ),
            )
        else:
            sink_config = _make_snowflake_config(sink_creds)
        sink_spec = {
            "name": sink.name,
            "config": sink_config,
            "database": sink.database,
            "schema_name": sink.schema_name,
        }

    # ---- Create job and submit to background thread ----
    job = job_store.create()
    if isinstance(creds, SQLiteCredentials):
        config: _ConnectorConfig = SQLiteConfig(
            db_path=creds.db_path,
            database=creds.database,
            schema=creds.schema_name,
        )
    elif isinstance(creds, PostgresCredentials):
        config = _make_postgres_config(creds)
    elif isinstance(creds, MySQLCredentials):
        config = _make_mysql_config(creds)
    elif isinstance(creds, MongoDBCredentials):
        config = _make_mongodb_config(creds)
    else:
        config = _make_snowflake_config(creds)

    _executor.submit(
        _run_synthesis_pipeline,
        job.id,
        config,
        body,
        datasets,
        relationships,
        sink_spec,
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
        f"/api/synthetic/jobs/{job_id}/download" if job.status == JobStatus.DONE else None
    )

    return SynthesisStatusResponse(
        job_id=job.id,
        status=job.status,
        progress_message=job.progress_message,
        progress_step=job.progress_step,
        quality_score=job.quality_score,
        sink_name=job.sink_name,
        diagnostic_warnings=job.diagnostic_warnings,
        download_url=download_url,
        error=job.error,
        engine=job.engine,
        seed=job.seed,
    )


# ---------------------------------------------------------------------------
# GET /api/synthetic/jobs/{job_id}/download
# ---------------------------------------------------------------------------


@router.get("/jobs/{job_id}/download")
async def download_synthetic_data(job_id: str, format: str = "csv"):
    """
    Stream the synthetic data ZIP for a completed job.

    Jobs are disk-backed: the ZIP is built batch-wise from Parquet
    artifacts (``?format=csv`` default, or ``?format=parquet`` for the raw
    columnar files) and can be downloaded repeatedly until the result TTL
    expires.
    """
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    if job.status != JobStatus.DONE:
        raise HTTPException(
            status_code=409,
            detail=f"Job is not ready for download (status: {job.status}).",
        )
    if job.artifact_dir is None:
        raise HTTPException(
            status_code=410,
            detail="Download artifacts have expired.",
        )
    if format not in ("csv", "parquet"):
        raise HTTPException(
            status_code=422,
            detail="format must be 'csv' or 'parquet'.",
        )

    from fastapi.responses import FileResponse

    from app.core.artifacts import build_download_zip

    try:
        zip_path = build_download_zip(job.artifact_dir, fmt=format)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=410,
            detail="Download artifacts have expired.",
        ) from exc
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"synthetic_data_{job_id}_{format}.zip",
    )
