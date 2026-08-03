"""
Data source API routes — /api/datasources/*

Saved, named connections so synthesis and imports run with zero credential
input. Credentials are stored in the app database (internal-tool posture)
and are used SERVER-SIDE ONLY — no endpoint ever returns the raw config or
any password.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.connectors import (
    _make_config,
    _make_mongodb_config,
    _make_mysql_config,
    _make_postgres_config,
    _make_sqlite_config,
    run_mongodb_import,
    run_mysql_import,
    run_postgres_import,
    run_snowflake_import,
    run_sqlite_import,
)
from app.connectors.base import ConnectorError
from app.connectors.mongodb.client import MongoDBConnector, resolve_mongodb_schema
from app.connectors.mysql.client import MySQLConnector
from app.connectors.postgres.client import PostgresConnector
from app.connectors.snowflake.client import SnowflakeConnector
from app.connectors.sqlite.client import SQLiteConnector
from app.core.database import get_db
from app.crud import crud
from app.schemas.connector import (
    MongoDBCredentials,
    MySQLCredentials,
    PostgresCredentials,
    SnowflakeCredentials,
    SQLiteCredentials,
    TableInfoSchema,
    TableSelector,
)
from app.schemas.datasource import (
    DataSourceCreate,
    DataSourceImportRequest,
    DataSourceResponse,
    DataSourceTestResponse,
)
from app.schemas.relationship import SuccessResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/datasources", tags=["datasources"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_response(source) -> DataSourceResponse:
    return DataSourceResponse(
        id=source.id,
        name=source.name,
        connector_type=source.connector_type,
        database=source.database,
        schema_name=source.schema_name,
        config_summary=source.summary(),
        role=source.role or "source",
        created_at=source.created_at,
    )


def _get_source_or_404(db: Session, datasource_id: str):
    source = crud.get_datasource(db, datasource_id)
    if source is None:
        raise HTTPException(
            status_code=404,
            detail=f"Data source '{datasource_id}' not found.",
        )
    return source


def build_credentials(
    source,
) -> (
    SnowflakeCredentials
    | SQLiteCredentials
    | PostgresCredentials
    | MySQLCredentials
    | MongoDBCredentials
):
    """Rebuild typed credentials from a stored source config (server-side).

    Decrypts Fernet-wrapped configs; legacy plaintext rows pass through.
    Never used for API list/get responses.
    """
    from app.core.secrets import decrypt_config

    try:
        cfg = decrypt_config(source.config or {})
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if source.connector_type == "sqlite":
        return SQLiteCredentials(**cfg)
    if source.connector_type == "postgres":
        return PostgresCredentials(**cfg)
    if source.connector_type == "mysql":
        return MySQLCredentials(**cfg)
    if source.connector_type == "mongodb":
        return MongoDBCredentials(**cfg)
    return SnowflakeCredentials(**cfg)


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@router.post("", response_model=DataSourceResponse, status_code=201)
async def create_datasource(
    body: DataSourceCreate,
    db: Session = Depends(get_db),
) -> DataSourceResponse:
    """Create create datasource.

    Args:
        body: DataSourceCreate.
        db: Session.

    Returns:
        DataSourceResponse.
    """
    source = crud.create_datasource(db, body)
    if source is None:
        raise HTTPException(
            status_code=409,
            detail=f"A data source named '{body.name}' already exists.",
        )
    return _to_response(source)


@router.get("", response_model=list[DataSourceResponse])
async def list_datasources(db: Session = Depends(get_db)) -> list[DataSourceResponse]:
    """List list datasources.

    Args:
        db: Session.

    Returns:
        list[DataSourceResponse].
    """
    return [_to_response(s) for s in crud.get_datasources(db)]


@router.delete("/{datasource_id}", response_model=SuccessResponse)
async def delete_datasource(
    datasource_id: str,
    db: Session = Depends(get_db),
) -> SuccessResponse:
    """Delete delete datasource.

    Args:
        datasource_id: str.
        db: Session.

    Returns:
        SuccessResponse.
    """
    if not crud.delete_datasource(db, datasource_id):
        raise HTTPException(
            status_code=404,
            detail=f"Data source '{datasource_id}' not found.",
        )
    return SuccessResponse(message="Data source deleted.")


# ---------------------------------------------------------------------------
# Connection operations (server-side credentials)
# ---------------------------------------------------------------------------


@router.post("/{datasource_id}/test", response_model=DataSourceTestResponse)
async def test_datasource(
    datasource_id: str,
    db: Session = Depends(get_db),
) -> DataSourceTestResponse:
    """Verify the stored connection. Returns 200 with success=false on
    connector failure so the UI can show the error inline."""
    source = _get_source_or_404(db, datasource_id)
    creds = build_credentials(source)
    try:
        if source.connector_type == "sqlite":
            connector = SQLiteConnector(_make_sqlite_config(creds))
            connector.test_connection()
            tables = connector.list_tables(source.database, source.schema_name)
            return DataSourceTestResponse(
                success=True,
                message="Connected successfully",
                tables=[t.name for t in tables],
            )
        if source.connector_type == "postgres":
            connector = PostgresConnector(_make_postgres_config(creds))
            connector.test_connection()
            return DataSourceTestResponse(
                success=True,
                message="Connected successfully",
                databases=connector.list_databases(),
            )
        if source.connector_type == "mysql":
            connector = MySQLConnector(_make_mysql_config(creds))
            connector.test_connection()
            return DataSourceTestResponse(
                success=True,
                message="Connected successfully",
                databases=connector.list_databases(),
            )
        if source.connector_type == "mongodb":
            connector = MongoDBConnector(_make_mongodb_config(creds))
            connector.test_connection()
            return DataSourceTestResponse(
                success=True,
                message="Connected successfully",
                databases=connector.list_databases(),
            )
        connector = SnowflakeConnector(_make_config(creds))
        connector.test_connection()
        return DataSourceTestResponse(
            success=True,
            message="Connected successfully",
            databases=connector.list_databases(),
        )
    except ConnectorError as exc:
        return DataSourceTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error testing data source: %s", exc, exc_info=True)
        return DataSourceTestResponse(
            success=False,
            message="An unexpected error occurred.",
        )


@router.post("/{datasource_id}/introspect", response_model=list[TableInfoSchema])
async def introspect_datasource(
    datasource_id: str,
    db: Session = Depends(get_db),
) -> list[TableInfoSchema]:
    """List tables using the source's stored database/schema."""
    source = _get_source_or_404(db, datasource_id)
    creds = build_credentials(source)
    if source.connector_type == "sqlite":
        connector = SQLiteConnector(_make_sqlite_config(creds))
    elif source.connector_type == "postgres":
        connector = PostgresConnector(_make_postgres_config(creds))
    elif source.connector_type == "mysql":
        connector = MySQLConnector(_make_mysql_config(creds))
    elif source.connector_type == "mongodb":
        connector = MongoDBConnector(_make_mongodb_config(creds))
    else:
        connector = SnowflakeConnector(_make_config(creds))
    try:
        schema = (
            resolve_mongodb_schema(source.schema_name)
            if source.connector_type == "mongodb"
            else source.schema_name
        )
        tables = connector.list_tables(source.database, schema)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    return [
        TableInfoSchema(
            name=t.name,
            schema_name=t.schema,
            database=t.database,
            row_count=t.row_count,
            comment=t.comment,
        )
        for t in tables
    ]


@router.post("/{datasource_id}/import", response_model=None)
async def import_from_datasource(
    datasource_id: str,
    body: DataSourceImportRequest,
    db: Session = Depends(get_db),
):
    """Import tables onto the canvas using the stored connection."""
    source = _get_source_or_404(db, datasource_id)
    creds = build_credentials(source)
    if source.connector_type == "sqlite":
        return run_sqlite_import(
            db,
            _make_sqlite_config(creds),
            body.tables,
            source.database,
            source.schema_name,
            datasource_id=source.id,
        )
    if source.connector_type == "postgres":
        return run_postgres_import(
            db,
            _make_postgres_config(creds),
            body.tables,
            source.database,
            source.schema_name,
            body.infer_relationships,
            datasource_id=source.id,
        )
    if source.connector_type == "mysql":
        return run_mysql_import(
            db,
            _make_mysql_config(creds),
            body.tables,
            source.database,
            source.schema_name or source.database,
            body.infer_relationships,
            datasource_id=source.id,
        )
    if source.connector_type == "mongodb":
        return run_mongodb_import(
            db,
            _make_mongodb_config(creds),
            body.tables,
            source.database,
            resolve_mongodb_schema(source.schema_name),
            body.infer_relationships,
            datasource_id=source.id,
        )
    return run_snowflake_import(
        db,
        _make_config(creds),
        [
            TableSelector(
                database=source.database,
                schema_name=source.schema_name,
                tables=body.tables,
            )
        ],
        body.infer_relationships,
        min_confidence=0.1,
        lookback_days=30,
        datasource_id=source.id,
    )
