"""
Connector API routes — /api/connectors/snowflake/*

Endpoints (all POST):
  /test              — verify credentials, return accessible databases
  /introspect        — list tables in a database.schema
  /infer-relationships — preview JOIN-inferred relationships
  /import            — import selected tables + edges into SynthLayer

Security: credentials exist only in request body and in-memory during handler.
They are never logged or persisted.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.import_helpers import (
    create_datasets_for_import,
    create_import_relationship_if_new,
)
from app.connectors.base import ConnectorError, TableInfo
from app.connectors.mongodb.client import (
    DEFAULT_SCHEMA,
    MongoDBConfig,
    MongoDBConnector,
    resolve_mongodb_schema,
)
from app.connectors.mongodb.inferrer import MongoDBRelationshipInferrer
from app.connectors.mysql.client import MySQLConfig, MySQLConnector
from app.connectors.mysql.inferrer import MySQLRelationshipInferrer
from app.connectors.postgres.client import PostgresConfig, PostgresConnector
from app.connectors.postgres.inferrer import PostgresRelationshipInferrer
from app.connectors.snowflake.client import SnowflakeConfig, SnowflakeConnector
from app.connectors.snowflake.inferrer import SnowflakeRelationshipInferrer
from app.connectors.snowflake.transformer import SnowflakeTransformer
from app.connectors.sqlite.client import SQLiteConfig, SQLiteConnector
from app.core.database import get_db
from app.crud import crud
from app.schemas import RelationshipCreate
from app.schemas.connector import (
    ImportRequest,
    ImportResponse,
    InferredRelationshipSchema,
    InferRelationshipsRequest,
    InferRelationshipsResponse,
    IntrospectRequest,
    MongoDBCredentials,
    MongoDBImportRequest,
    MongoDBInferRelationshipsRequest,
    MongoDBIntrospectRequest,
    MongoDBTestResponse,
    MySQLCredentials,
    MySQLImportRequest,
    MySQLInferRelationshipsRequest,
    MySQLIntrospectRequest,
    MySQLTestResponse,
    PostgresCredentials,
    PostgresImportRequest,
    PostgresInferRelationshipsRequest,
    PostgresIntrospectRequest,
    PostgresTestResponse,
    SnowflakeCredentials,
    SnowflakeTestResponse,
    SQLiteCredentials,
    SQLiteImportRequest,
    SQLiteIntrospectRequest,
    SQLiteTestResponse,
    TableInfoSchema,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/connectors", tags=["connectors"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config(creds: SnowflakeCredentials) -> SnowflakeConfig:
    return SnowflakeConfig(
        account=creds.account,
        user=creds.user,
        password=creds.password,
        warehouse=creds.warehouse,
        role=creds.role,
        database=creds.database,
    )


# ---------------------------------------------------------------------------
# POST /api/connectors/snowflake/test
# ---------------------------------------------------------------------------


@router.post("/snowflake/test", response_model=SnowflakeTestResponse)
async def test_snowflake_connection(credentials: SnowflakeCredentials) -> SnowflakeTestResponse:
    """
    Verify Snowflake credentials and return accessible databases.
    Returns 200 with success=false on credential failure (so the UI
    can show the error inline rather than catching an HTTP 500).
    """
    config = _make_config(credentials)
    connector = SnowflakeConnector(config)
    try:
        connector.test_connection()
        databases = connector.list_databases()
        return SnowflakeTestResponse(
            success=True,
            message="Connected successfully",
            databases=databases,
        )
    except ConnectorError as exc:
        return SnowflakeTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error during Snowflake test: %s", exc, exc_info=True)
        return SnowflakeTestResponse(success=False, message="An unexpected error occurred.")


# ---------------------------------------------------------------------------
# POST /api/connectors/snowflake/introspect
# ---------------------------------------------------------------------------


@router.post("/snowflake/introspect", response_model=list[TableInfoSchema])
async def introspect_snowflake(body: IntrospectRequest) -> list[TableInfoSchema]:
    """List all base tables in the given database.schema."""
    config = _make_config(body.credentials)
    connector = SnowflakeConnector(config)
    try:
        tables = connector.list_tables(body.database, body.schema_name)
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
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during Snowflake introspection: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Schema introspection failed.") from exc


# ---------------------------------------------------------------------------
# POST /api/connectors/snowflake/infer-relationships
# ---------------------------------------------------------------------------


@router.post("/snowflake/infer-relationships", response_model=InferRelationshipsResponse)
async def infer_snowflake_relationships(
    body: InferRelationshipsRequest,
) -> InferRelationshipsResponse:
    """
    Preview JOIN-inferred relationships before committing an import.
    Can also be called standalone from the UI before the user confirms.
    """
    config = _make_config(body.credentials)
    inferrer = SnowflakeRelationshipInferrer(config)
    try:
        query_logs = inferrer.fetch_query_logs(body.database, body.schema_name, body.lookback_days)
        relationships = inferrer.infer_relationships(
            body.database,
            body.schema_name,
            body.table_names,
            body.lookback_days,
            body.min_confidence,
        )
        return InferRelationshipsResponse(
            relationships=[
                InferredRelationshipSchema(
                    source_table=r.source_table,
                    source_column=r.source_column,
                    target_table=r.target_table,
                    target_column=r.target_column,
                    confidence=r.confidence,
                    sample_query_count=r.sample_query_count,
                )
                for r in relationships
            ],
            queries_analysed=len(query_logs),
            lookback_days=body.lookback_days,
        )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during relationship inference: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Relationship inference failed.") from exc


# ---------------------------------------------------------------------------
# POST /api/connectors/snowflake/import
# ---------------------------------------------------------------------------


def run_snowflake_import(
    db: Session,
    config: SnowflakeConfig,
    selections,
    infer_relationships: bool,
    min_confidence: float,
    lookback_days: int,
    datasource_id: str | None = None,
) -> ImportResponse:
    """
    Import selected Snowflake tables as SynthLayer Dataset nodes.
    Atomically creates all datasets and inferred relationship edges in a
    single SQLAlchemy transaction. Rolls back everything on any failure.

    Idempotency: re-importing the same table from the **same** saved source
    (or two ad-hoc imports with no datasource_id) skips the dataset. A name
    collision across **different** sources auto-renames
    (e.g. ``users (snowflake)``) and adds a warning.

    Shared by the credentials-based route and the saved-data-source route.
    """
    connector = SnowflakeConnector(config)
    inferrer = SnowflakeRelationshipInferrer(config) if infer_relationships else None
    transformer = SnowflakeTransformer()

    warnings: list[str] = []
    tables_with_fields = []
    all_table_names: list[str] = []

    # 1. Fetch schema for all selected tables
    try:
        for selector in selections:
            for table_name in selector.tables:
                fields = connector.describe_table(
                    selector.database, selector.schema_name, table_name
                )
                # We need a basic TableInfo — list_tables gives richer info but
                # we only have names here from the selector; construct minimal TableInfo
                from app.connectors.base import TableInfo

                table_info = TableInfo(
                    name=table_name,
                    schema=selector.schema_name,
                    database=selector.database,
                )
                tables_with_fields.append((table_info, fields))
                all_table_names.append(table_name)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc

    # 2. Infer relationships across all selected tables
    inferred_rels = []
    if inferrer and all_table_names:
        # Use the first selector's database/schema (all tables share the same for now)
        first = selections[0]
        try:
            inferred_rels = inferrer.infer_relationships(
                first.database,
                first.schema_name,
                all_table_names,
                lookback_days,
                min_confidence,
            )
        except ConnectorError as exc:
            warnings.append(f"Relationship inference skipped: {exc.user_message}")
        except Exception as exc:
            warnings.append(f"Relationship inference skipped: {exc}")

    # 3. Transform to SynthLayer schemas
    dataset_creates, rel_creates = transformer.transform_import(tables_with_fields, inferred_rels)

    # 4. Atomic DB write
    dataset_ids: list[str] = []
    relationships_created = 0

    try:
        dataset_ids, original_name_to_id = create_datasets_for_import(
            db,
            dataset_creates,
            datasource_id=datasource_id,
            disambiguator="snowflake",
            warnings=warnings,
        )

        # Build a case-insensitive name→id map (Phase F).
        # Prefer this-import originals so renamed tables still link.
        all_datasets = crud.get_datasets(db, skip=0, limit=10_000)[0]
        name_to_id = {ds.name.upper(): ds.id for ds in all_datasets}
        name_to_id = {**name_to_id, **original_name_to_id}

        for rel_create in rel_creates:
            src_id = original_name_to_id.get(rel_create.source_id.upper()) or name_to_id.get(
                rel_create.source_id.upper()
            )
            tgt_id = original_name_to_id.get(rel_create.target_id.upper()) or name_to_id.get(
                rel_create.target_id.upper()
            )
            if not src_id or not tgt_id:
                warnings.append(
                    f"Relationship {rel_create.source_id} → {rel_create.target_id} "
                    "skipped: one or both datasets not found after import."
                )
                continue
            # Rebuild RelationshipCreate with resolved Dataset UUIDs
            resolved = RelationshipCreate(
                sourceId=src_id,
                targetId=tgt_id,
                sourceHandle=rel_create.source_handle,
                targetHandle=rel_create.target_handle,
                relationshipType=rel_create.relationship_type,
                confidence=rel_create.confidence,
                is_inferred=rel_create.is_inferred,
                connector_source=rel_create.connector_source,
                source_column=rel_create.source_column,
                target_column=rel_create.target_column,
            )
            if create_import_relationship_if_new(
                db,
                source_id=src_id,
                target_id=tgt_id,
                source_label=rel_create.source_id,
                target_label=rel_create.target_id,
                resolved=resolved,
                warnings=warnings,
            ):
                relationships_created += 1

        # Single commit for the entire import — truly atomic (Phase E)
        db.commit()

    except Exception as exc:
        db.rollback()
        logger.error("Import transaction failed, rolled back: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500, detail="Import failed. All changes have been rolled back."
        ) from exc

    return ImportResponse(
        datasets_created=len(dataset_ids),
        relationships_created=relationships_created,
        dataset_ids=dataset_ids,
        warnings=warnings,
    )


@router.post("/snowflake/import", response_model=ImportResponse)
async def import_from_snowflake(
    body: ImportRequest,
    db: Session = Depends(get_db),
) -> ImportResponse:
    """Import selected Snowflake tables (credentials in request body)."""
    return run_snowflake_import(
        db,
        _make_config(body.credentials),
        body.selections,
        body.infer_relationships,
        body.min_confidence,
        body.lookback_days,
    )


# ===========================================================================
# SQLite connector routes
# ===========================================================================


def _make_sqlite_config(creds: SQLiteCredentials) -> SQLiteConfig:
    return SQLiteConfig(
        db_path=creds.db_path,
        database=creds.database,
        schema=creds.schema_name,
    )


# ---------------------------------------------------------------------------
# POST /api/connectors/sqlite/test
# ---------------------------------------------------------------------------


@router.post("/sqlite/test", response_model=SQLiteTestResponse)
async def test_sqlite_connection(credentials: SQLiteCredentials) -> SQLiteTestResponse:
    """Verify a SQLite database file exists and is readable."""
    config = _make_sqlite_config(credentials)
    connector = SQLiteConnector(config)
    try:
        connector.test_connection()
        tables = connector.list_tables(config.database, config.schema)
        return SQLiteTestResponse(
            success=True,
            message="Connected successfully",
            tables=[t.name for t in tables],
        )
    except ConnectorError as exc:
        return SQLiteTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error during SQLite test: %s", exc, exc_info=True)
        return SQLiteTestResponse(success=False, message="An unexpected error occurred.")


# ---------------------------------------------------------------------------
# POST /api/connectors/sqlite/introspect
# ---------------------------------------------------------------------------


@router.post("/sqlite/introspect", response_model=list[TableInfoSchema])
async def introspect_sqlite(body: SQLiteIntrospectRequest) -> list[TableInfoSchema]:
    """List all tables in a SQLite database."""
    config = _make_sqlite_config(body.credentials)
    connector = SQLiteConnector(config)
    try:
        tables = connector.list_tables(body.database, body.schema_name)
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
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during SQLite introspection: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Schema introspection failed.") from exc


# ---------------------------------------------------------------------------
# POST /api/connectors/sqlite/import
# ---------------------------------------------------------------------------


def run_sqlite_import(
    db: Session,
    config: SQLiteConfig,
    tables: list[str],
    database: str,
    schema_name: str,
    datasource_id: str | None = None,
) -> ImportResponse:
    """
    Import selected SQLite tables as SynthLayer Dataset nodes.
    Reuses SnowflakeTransformer since it only needs TableInfo + FieldInfo.

    Shared by the credentials-based route and the saved-data-source route.
    """
    connector = SQLiteConnector(config)
    transformer = SnowflakeTransformer()

    warnings: list[str] = []
    tables_with_fields = []

    try:
        for table_name in tables:
            fields = connector.describe_table(database, schema_name, table_name)
            table_info = TableInfo(
                name=table_name,
                schema=schema_name,
                database=database,
            )
            tables_with_fields.append((table_info, fields))
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc

    dataset_creates, _ = transformer.transform_import(tables_with_fields, [])

    dataset_ids: list[str] = []
    try:
        dataset_ids, _ = create_datasets_for_import(
            db,
            dataset_creates,
            datasource_id=datasource_id,
            disambiguator="sqlite",
            warnings=warnings,
        )

        db.commit()

    except Exception as exc:
        db.rollback()
        logger.error("SQLite import failed, rolled back: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Import failed. All changes have been rolled back.",
        ) from exc

    return ImportResponse(
        datasets_created=len(dataset_ids),
        relationships_created=0,
        dataset_ids=dataset_ids,
        warnings=warnings,
    )


@router.post("/sqlite/import", response_model=ImportResponse)
async def import_from_sqlite(
    body: SQLiteImportRequest,
    db: Session = Depends(get_db),
) -> ImportResponse:
    """Import selected SQLite tables (credentials in request body)."""
    return run_sqlite_import(
        db,
        _make_sqlite_config(body.credentials),
        body.tables,
        body.database,
        body.schema_name,
    )


# ===========================================================================
# PostgreSQL connector routes
# ===========================================================================


def _make_postgres_config(creds: PostgresCredentials) -> PostgresConfig:
    return PostgresConfig(
        host=creds.host,
        port=creds.port,
        user=creds.user,
        password=creds.password,
        database=creds.database,
        sslmode=creds.sslmode,
    )


@router.post("/postgres/test", response_model=PostgresTestResponse)
async def test_postgres_connection(
    credentials: PostgresCredentials,
) -> PostgresTestResponse:
    """Verify PostgreSQL credentials and return accessible databases."""
    config = _make_postgres_config(credentials)
    connector = PostgresConnector(config)
    try:
        connector.test_connection()
        databases = connector.list_databases()
        return PostgresTestResponse(
            success=True,
            message="Connected successfully",
            databases=databases,
        )
    except ConnectorError as exc:
        return PostgresTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error during Postgres test: %s", exc, exc_info=True)
        return PostgresTestResponse(success=False, message="An unexpected error occurred.")


@router.post("/postgres/introspect", response_model=list[TableInfoSchema])
async def introspect_postgres(body: PostgresIntrospectRequest) -> list[TableInfoSchema]:
    """List all base tables in the given database.schema."""
    config = _make_postgres_config(body.credentials)
    connector = PostgresConnector(config)
    try:
        tables = connector.list_tables(body.database, body.schema_name)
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
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during Postgres introspection: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Schema introspection failed.") from exc


@router.post("/postgres/infer-relationships", response_model=InferRelationshipsResponse)
async def infer_postgres_relationships(
    body: PostgresInferRelationshipsRequest,
) -> InferRelationshipsResponse:
    """Preview FK-inferred relationships from information_schema."""
    config = _make_postgres_config(body.credentials)
    inferrer = PostgresRelationshipInferrer(config)
    try:
        relationships = inferrer.infer_relationships(
            body.database,
            body.schema_name,
            body.table_names,
            min_confidence=body.min_confidence,
        )
        return InferRelationshipsResponse(
            relationships=[
                InferredRelationshipSchema(
                    source_table=r.source_table,
                    source_column=r.source_column,
                    target_table=r.target_table,
                    target_column=r.target_column,
                    confidence=r.confidence,
                    sample_query_count=r.sample_query_count,
                )
                for r in relationships
            ],
            queries_analysed=0,
            lookback_days=0,
        )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during Postgres relationship inference: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Relationship inference failed.") from exc


def run_postgres_import(
    db: Session,
    config: PostgresConfig,
    tables: list[str],
    database: str,
    schema_name: str,
    infer_relationships: bool = True,
    min_confidence: float = 0.1,
    datasource_id: str | None = None,
) -> ImportResponse:
    """Import selected PostgreSQL tables as SynthLayer Dataset nodes."""
    connector = PostgresConnector(config)
    inferrer = PostgresRelationshipInferrer(config) if infer_relationships else None
    transformer = SnowflakeTransformer()

    warnings: list[str] = []
    tables_with_fields: list[tuple[TableInfo, list]] = []

    try:
        for table_name in tables:
            fields = connector.describe_table(database, schema_name, table_name)
            tables_with_fields.append(
                (
                    TableInfo(
                        name=table_name,
                        schema=schema_name,
                        database=database,
                    ),
                    fields,
                )
            )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc

    inferred_rels = []
    if inferrer and tables:
        try:
            inferred_rels = inferrer.infer_relationships(
                database,
                schema_name,
                tables,
                min_confidence=min_confidence,
            )
        except ConnectorError as exc:
            warnings.append(f"Relationship inference skipped: {exc.user_message}")
        except Exception as exc:
            warnings.append(f"Relationship inference skipped: {exc}")

    dataset_creates, rel_creates = transformer.transform_import(
        tables_with_fields,
        inferred_rels,
    )
    rel_creates = [rc.model_copy(update={"connector_source": "postgres"}) for rc in rel_creates]

    dataset_ids: list[str] = []
    relationships_created = 0

    try:
        dataset_ids, original_name_to_id = create_datasets_for_import(
            db,
            dataset_creates,
            datasource_id=datasource_id,
            disambiguator="postgres",
            warnings=warnings,
        )

        all_datasets = crud.get_datasets(db, skip=0, limit=10_000)[0]
        name_to_id = {ds.name.upper(): ds.id for ds in all_datasets}

        for rel_create in rel_creates:
            src_id = original_name_to_id.get(rel_create.source_id.upper()) or name_to_id.get(
                rel_create.source_id.upper()
            )
            tgt_id = original_name_to_id.get(rel_create.target_id.upper()) or name_to_id.get(
                rel_create.target_id.upper()
            )
            if not src_id or not tgt_id:
                warnings.append(
                    f"Relationship {rel_create.source_id} → {rel_create.target_id} "
                    "skipped: one or both datasets not found after import."
                )
                continue
            resolved = RelationshipCreate(
                sourceId=src_id,
                targetId=tgt_id,
                sourceHandle=rel_create.source_handle,
                targetHandle=rel_create.target_handle,
                relationshipType=rel_create.relationship_type,
                confidence=rel_create.confidence,
                is_inferred=rel_create.is_inferred,
                connector_source=rel_create.connector_source,
                source_column=rel_create.source_column,
                target_column=rel_create.target_column,
            )
            if create_import_relationship_if_new(
                db,
                source_id=src_id,
                target_id=tgt_id,
                source_label=rel_create.source_id,
                target_label=rel_create.target_id,
                resolved=resolved,
                warnings=warnings,
            ):
                relationships_created += 1

        db.commit()

    except Exception as exc:
        db.rollback()
        logger.error("Postgres import failed, rolled back: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Import failed. All changes have been rolled back.",
        ) from exc

    return ImportResponse(
        datasets_created=len(dataset_ids),
        relationships_created=relationships_created,
        dataset_ids=dataset_ids,
        warnings=warnings,
    )


@router.post("/postgres/import", response_model=ImportResponse)
async def import_from_postgres(
    body: PostgresImportRequest,
    db: Session = Depends(get_db),
) -> ImportResponse:
    """Import selected PostgreSQL tables (credentials in request body)."""
    return run_postgres_import(
        db,
        _make_postgres_config(body.credentials),
        body.tables,
        body.database,
        body.schema_name,
        body.infer_relationships,
        body.min_confidence,
    )


# ===========================================================================
# MySQL connector routes
# ===========================================================================


def _make_mysql_config(creds: MySQLCredentials) -> MySQLConfig:
    return MySQLConfig(
        host=creds.host,
        port=creds.port,
        user=creds.user,
        password=creds.password,
        database=creds.database,
        ssl=creds.ssl,
    )


@router.post("/mysql/test", response_model=MySQLTestResponse)
async def test_mysql_connection(
    credentials: MySQLCredentials,
) -> MySQLTestResponse:
    """Verify MySQL credentials and return accessible databases."""
    config = _make_mysql_config(credentials)
    connector = MySQLConnector(config)
    try:
        connector.test_connection()
        databases = connector.list_databases()
        return MySQLTestResponse(
            success=True,
            message="Connected successfully",
            databases=databases,
        )
    except ConnectorError as exc:
        return MySQLTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error during MySQL test: %s", exc, exc_info=True)
        return MySQLTestResponse(success=False, message="An unexpected error occurred.")


@router.post("/mysql/introspect", response_model=list[TableInfoSchema])
async def introspect_mysql(body: MySQLIntrospectRequest) -> list[TableInfoSchema]:
    """List all base tables in the given database.schema."""
    config = _make_mysql_config(body.credentials)
    connector = MySQLConnector(config)
    schema = body.schema_name or body.database
    try:
        tables = connector.list_tables(body.database, schema)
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
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during MySQL introspection: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Schema introspection failed.") from exc


@router.post("/mysql/infer-relationships", response_model=InferRelationshipsResponse)
async def infer_mysql_relationships(
    body: MySQLInferRelationshipsRequest,
) -> InferRelationshipsResponse:
    """Preview FK-inferred relationships from information_schema."""
    config = _make_mysql_config(body.credentials)
    inferrer = MySQLRelationshipInferrer(config)
    schema = body.schema_name or body.database
    try:
        relationships = inferrer.infer_relationships(
            body.database,
            schema,
            body.table_names,
            min_confidence=body.min_confidence,
        )
        return InferRelationshipsResponse(
            relationships=[
                InferredRelationshipSchema(
                    source_table=r.source_table,
                    source_column=r.source_column,
                    target_table=r.target_table,
                    target_column=r.target_column,
                    confidence=r.confidence,
                    sample_query_count=r.sample_query_count,
                )
                for r in relationships
            ],
            queries_analysed=0,
            lookback_days=0,
        )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during MySQL relationship inference: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Relationship inference failed.") from exc


def run_mysql_import(
    db: Session,
    config: MySQLConfig,
    tables: list[str],
    database: str,
    schema_name: str,
    infer_relationships: bool = True,
    min_confidence: float = 0.1,
    datasource_id: str | None = None,
) -> ImportResponse:
    """Import selected MySQL tables as SynthLayer Dataset nodes."""
    schema = schema_name or database
    connector = MySQLConnector(config)
    inferrer = MySQLRelationshipInferrer(config) if infer_relationships else None
    transformer = SnowflakeTransformer()

    warnings: list[str] = []
    tables_with_fields: list[tuple[TableInfo, list]] = []

    try:
        for table_name in tables:
            fields = connector.describe_table(database, schema, table_name)
            tables_with_fields.append(
                (
                    TableInfo(
                        name=table_name,
                        schema=schema,
                        database=database,
                    ),
                    fields,
                )
            )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc

    inferred_rels = []
    if inferrer and tables:
        try:
            inferred_rels = inferrer.infer_relationships(
                database,
                schema,
                tables,
                min_confidence=min_confidence,
            )
        except ConnectorError as exc:
            warnings.append(f"Relationship inference skipped: {exc.user_message}")
        except Exception as exc:
            warnings.append(f"Relationship inference skipped: {exc}")

    dataset_creates, rel_creates = transformer.transform_import(
        tables_with_fields,
        inferred_rels,
    )
    rel_creates = [rc.model_copy(update={"connector_source": "mysql"}) for rc in rel_creates]

    dataset_ids: list[str] = []
    relationships_created = 0

    try:
        dataset_ids, original_name_to_id = create_datasets_for_import(
            db,
            dataset_creates,
            datasource_id=datasource_id,
            disambiguator="mysql",
            warnings=warnings,
        )

        all_datasets = crud.get_datasets(db, skip=0, limit=10_000)[0]
        name_to_id = {ds.name.upper(): ds.id for ds in all_datasets}

        for rel_create in rel_creates:
            src_id = original_name_to_id.get(rel_create.source_id.upper()) or name_to_id.get(
                rel_create.source_id.upper()
            )
            tgt_id = original_name_to_id.get(rel_create.target_id.upper()) or name_to_id.get(
                rel_create.target_id.upper()
            )
            if not src_id or not tgt_id:
                warnings.append(
                    f"Relationship {rel_create.source_id} → {rel_create.target_id} "
                    "skipped: one or both datasets not found after import."
                )
                continue
            resolved = RelationshipCreate(
                sourceId=src_id,
                targetId=tgt_id,
                sourceHandle=rel_create.source_handle,
                targetHandle=rel_create.target_handle,
                relationshipType=rel_create.relationship_type,
                confidence=rel_create.confidence,
                is_inferred=rel_create.is_inferred,
                connector_source=rel_create.connector_source,
                source_column=rel_create.source_column,
                target_column=rel_create.target_column,
            )
            if create_import_relationship_if_new(
                db,
                source_id=src_id,
                target_id=tgt_id,
                source_label=rel_create.source_id,
                target_label=rel_create.target_id,
                resolved=resolved,
                warnings=warnings,
            ):
                relationships_created += 1

        db.commit()

    except Exception as exc:
        db.rollback()
        logger.error("MySQL import failed, rolled back: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Import failed. All changes have been rolled back.",
        ) from exc

    return ImportResponse(
        datasets_created=len(dataset_ids),
        relationships_created=relationships_created,
        dataset_ids=dataset_ids,
        warnings=warnings,
    )


@router.post("/mysql/import", response_model=ImportResponse)
async def import_from_mysql(
    body: MySQLImportRequest,
    db: Session = Depends(get_db),
) -> ImportResponse:
    """Import selected MySQL tables (credentials in request body)."""
    return run_mysql_import(
        db,
        _make_mysql_config(body.credentials),
        body.tables,
        body.database,
        body.schema_name,
        body.infer_relationships,
        body.min_confidence,
    )


# ===========================================================================
# MongoDB connector routes
# ===========================================================================


def _make_mongodb_config(creds: MongoDBCredentials) -> MongoDBConfig:
    return MongoDBConfig(uri=creds.uri)


@router.post("/mongodb/test", response_model=MongoDBTestResponse)
async def test_mongodb_connection(
    credentials: MongoDBCredentials,
) -> MongoDBTestResponse:
    """Verify MongoDB credentials and return accessible databases.

    System databases (admin, local, config) are omitted. An empty list after
    a successful ping usually means the cluster has no application data yet
    (common with the tmpfs Docker test container before seeding).
    """
    config = _make_mongodb_config(credentials)
    connector = MongoDBConnector(config)
    try:
        connector.test_connection()
        databases = connector.list_databases()
        if databases:
            message = "Connected successfully"
        else:
            message = (
                "Connected successfully, but no application databases were found. "
                "System databases (admin, local, config) are hidden. "
                "For local Docker test data, run: python scripts/seed_e2e_dbs.py"
            )
        return MongoDBTestResponse(
            success=True,
            message=message,
            databases=databases,
        )
    except ConnectorError as exc:
        return MongoDBTestResponse(success=False, message=exc.user_message)
    except Exception as exc:
        logger.error("Unexpected error during MongoDB test: %s", exc, exc_info=True)
        return MongoDBTestResponse(success=False, message="An unexpected error occurred.")


@router.post("/mongodb/introspect", response_model=list[TableInfoSchema])
async def introspect_mongodb(body: MongoDBIntrospectRequest) -> list[TableInfoSchema]:
    """List all collections in the given database (schema sentinel: default)."""
    config = _make_mongodb_config(body.credentials)
    connector = MongoDBConnector(config)
    schema = resolve_mongodb_schema(body.schema_name)
    try:
        tables = connector.list_tables(body.database, schema)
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
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during MongoDB introspection: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Schema introspection failed.") from exc


@router.post("/mongodb/infer-relationships", response_model=InferRelationshipsResponse)
async def infer_mongodb_relationships(
    body: MongoDBInferRelationshipsRequest,
) -> InferRelationshipsResponse:
    """MongoDB has no foreign keys — always returns an empty relationship list."""
    config = _make_mongodb_config(body.credentials)
    inferrer = MongoDBRelationshipInferrer(config)
    schema = resolve_mongodb_schema(body.schema_name)
    try:
        relationships = inferrer.infer_relationships(
            body.database,
            schema,
            body.table_names,
            min_confidence=body.min_confidence,
        )
        return InferRelationshipsResponse(
            relationships=[
                InferredRelationshipSchema(
                    source_table=r.source_table,
                    source_column=r.source_column,
                    target_table=r.target_table,
                    target_column=r.target_column,
                    confidence=r.confidence,
                    sample_query_count=r.sample_query_count,
                )
                for r in relationships
            ],
            queries_analysed=0,
            lookback_days=0,
        )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc
    except Exception as exc:
        logger.error("Error during MongoDB relationship inference: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Relationship inference failed.") from exc


def run_mongodb_import(
    db: Session,
    config: MongoDBConfig,
    tables: list[str],
    database: str,
    schema_name: str = DEFAULT_SCHEMA,
    infer_relationships: bool = True,
    min_confidence: float = 0.1,
    datasource_id: str | None = None,
) -> ImportResponse:
    """Import selected MongoDB collections as SynthLayer Dataset nodes.

    Relationships are never created — MongoDB has no foreign keys.
    ``infer_relationships`` / ``min_confidence`` are accepted for request-shape
    parity with SQL connectors and ignored.
    """
    del infer_relationships, min_confidence  # API parity only
    schema = resolve_mongodb_schema(schema_name)
    connector = MongoDBConnector(config)
    transformer = SnowflakeTransformer()

    warnings: list[str] = []
    tables_with_fields: list[tuple[TableInfo, list]] = []

    try:
        for table_name in tables:
            fields = connector.describe_table(database, schema, table_name)
            tables_with_fields.append(
                (
                    TableInfo(
                        name=table_name,
                        schema=schema,
                        database=database,
                    ),
                    fields,
                )
            )
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=exc.user_message) from exc

    dataset_creates, _ = transformer.transform_import(tables_with_fields, [])

    dataset_ids: list[str] = []
    try:
        dataset_ids, _ = create_datasets_for_import(
            db,
            dataset_creates,
            datasource_id=datasource_id,
            disambiguator="mongodb",
            warnings=warnings,
        )

        db.commit()

    except Exception as exc:
        db.rollback()
        logger.error("MongoDB import failed, rolled back: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Import failed. All changes have been rolled back.",
        ) from exc

    return ImportResponse(
        datasets_created=len(dataset_ids),
        relationships_created=0,
        dataset_ids=dataset_ids,
        warnings=warnings,
    )


@router.post("/mongodb/import", response_model=ImportResponse)
async def import_from_mongodb(
    body: MongoDBImportRequest,
    db: Session = Depends(get_db),
) -> ImportResponse:
    """Import selected MongoDB collections (credentials in request body)."""
    return run_mongodb_import(
        db,
        _make_mongodb_config(body.credentials),
        body.tables,
        body.database,
        body.schema_name,
        body.infer_relationships,
        body.min_confidence,
    )
