"""Formal migration and pre-Alembic adoption tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from shutil import copy2

from sqlalchemy import create_engine, inspect, text

from app.core.database import BASELINE_REVISION, _run_alembic, migrate_database

HEAD_REVISION = "0004_generation_execution_state"


def _old_schema_db(path: Path) -> None:
    """Populated DDL from before synthesis_config / correlated_fanout."""
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE data_sources (
            id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
            connector_type TEXT NOT NULL, config JSON NOT NULL,
            database TEXT NOT NULL, schema_name TEXT NOT NULL,
            created_at DATETIME
        );
        CREATE TABLE datasets (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
            description TEXT, owner TEXT, ai_instructions TEXT,
            ai_synonyms JSON, position_x FLOAT, position_y FLOAT,
            created_at DATETIME, updated_at DATETIME
        );
        CREATE TABLE relationships (
            id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
            target_id TEXT NOT NULL, source_handle TEXT, target_handle TEXT,
            relationship_type TEXT, confidence FLOAT, is_inferred BOOLEAN,
            connector_source TEXT, source_column TEXT, target_column TEXT,
            column_pairs JSON, created_at DATETIME
        );
        CREATE TABLE fields (
            id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, name TEXT NOT NULL,
            data_type TEXT NOT NULL, is_primary_key BOOLEAN, ai_synonyms JSON,
            position INTEGER,
            FOREIGN KEY(dataset_id) REFERENCES datasets(id) ON DELETE CASCADE
        );
        CREATE TABLE metrics (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT,
            formula TEXT NOT NULL, position_x FLOAT, position_y FLOAT,
            created_at DATETIME, updated_at DATETIME
        );
        CREATE TABLE audit_log (
            id TEXT PRIMARY KEY, entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL, action TEXT NOT NULL, changes JSON,
            timestamp DATETIME
        );
        CREATE INDEX ix_datasets_name ON datasets (name);
        CREATE INDEX ix_metrics_name ON metrics (name);
        CREATE INDEX ix_audit_log_timestamp ON audit_log (timestamp);

        INSERT INTO data_sources (
            id, name, connector_type, config, database, schema_name
        ) VALUES ('s1', 'warehouse', 'sqlite', '{"db_path":"safe.db"}', 'main', 'main');
        INSERT INTO datasets (
            id, name, type, description
        ) VALUES ('d1', 'users', 'dimension', 'preserve me');
        INSERT INTO fields (
            id, dataset_id, name, data_type, is_primary_key, position
        ) VALUES ('f1', 'd1', 'user_id', 'INTEGER', 1, 0);
        INSERT INTO relationships (
            id, source_id, target_id, relationship_type, column_pairs
        ) VALUES (
            'r1', 'd1', 'd1', 'one-to-many',
            '[{"source_column":"user_id","target_column":"user_id","role":"join_key"}]'
        );
        INSERT INTO metrics (
            id, name, formula
        ) VALUES ('m1', 'user_count', 'COUNT(user_id)');
        INSERT INTO audit_log (
            id, entity_type, entity_id, action, changes
        ) VALUES ('a1', 'dataset', 'd1', 'create', '{"name":"users"}');
    """)
    conn.commit()
    conn.close()


def _columns(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}


def _revision(engine) -> str | None:
    with engine.connect() as conn:
        row = conn.execute(text("SELECT version_num FROM alembic_version")).fetchone()
    return row[0] if row else None


def _semantic_rows(engine) -> dict[str, list[tuple]]:
    projections = {
        "data_sources": "id, name, connector_type, config, database, schema_name",
        "datasets": "id, name, type, description",
        "fields": "id, dataset_id, name, data_type, is_primary_key, position",
        "relationships": "id, source_id, target_id, relationship_type, column_pairs",
        "metrics": "id, name, formula",
        "audit_log": "id, entity_type, entity_id, action, changes",
    }
    with engine.connect() as conn:
        return {
            table: [tuple(row) for row in conn.execute(text(f"SELECT {columns} FROM {table}"))]
            for table, columns in projections.items()
        }


class TestMetadataMigrations:
    def test_fresh_database_upgrades_to_baseline(self, tmp_path):
        engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")

        migrate_database(engine)

        tables = set(inspect(engine).get_table_names())
        assert {
            "alembic_version",
            "audit_log",
            "data_sources",
            "datasets",
            "fields",
            "metrics",
            "relationships",
        } <= tables
        assert _revision(engine) == HEAD_REVISION
        assert {"generation_specs", "generation_spec_versions"} <= tables
        assert "compiled_plan" in _columns(engine, "generation_spec_versions")
        unique_constraints = {
            item["name"]
            for item in inspect(engine).get_unique_constraints("generation_spec_versions")
        }
        assert {
            "uq_generation_spec_content_hash",
            "uq_generation_spec_version",
        } <= unique_constraints

    def test_adds_missing_columns_and_preserves_data(self, tmp_path):
        original = tmp_path / "old.db"
        backup = tmp_path / "old-backup.db"
        _old_schema_db(original)
        original_engine = create_engine(f"sqlite:///{original}")
        expected_rows = _semantic_rows(original_engine)
        original_engine.dispose()
        copy2(original, backup)
        engine = create_engine(f"sqlite:///{backup}")

        migrate_database(engine)

        assert "synthesis_config" in _columns(engine, "datasets")
        assert "datasource_id" in _columns(engine, "datasets")
        assert "correlated_fanout" in _columns(engine, "relationships")
        assert _semantic_rows(engine) == expected_rows
        with engine.connect() as conn:
            dataset = conn.execute(
                text("SELECT synthesis_config, datasource_id FROM datasets WHERE id='d1'"),
            ).one()
            source = conn.execute(
                text("SELECT role FROM data_sources WHERE id='s1'"),
            ).one()
        assert tuple(dataset) == (None, None)
        assert source[0] == "source"
        assert _revision(engine) == HEAD_REVISION
        assert "data_sources" in inspect(engine).get_table_names()

    def test_idempotent(self, tmp_path):
        db = tmp_path / "old.db"
        _old_schema_db(db)
        engine = create_engine(f"sqlite:///{db}")
        migrate_database(engine)
        migrate_database(engine)  # second run is a no-op, no error
        assert "synthesis_config" in _columns(engine, "datasets")
        assert _revision(engine) == HEAD_REVISION

    def test_repairs_early_generation_version_table(self, tmp_path):
        db = tmp_path / "early-generation.db"
        conn = sqlite3.connect(db)
        conn.executescript("""
            CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL PRIMARY KEY);
            INSERT INTO alembic_version VALUES ('0002_generation_specs');
            CREATE TABLE generation_spec_versions (
                id VARCHAR PRIMARY KEY, spec_id VARCHAR NOT NULL,
                version INTEGER NOT NULL, state VARCHAR NOT NULL,
                name VARCHAR NOT NULL, schema_version INTEGER NOT NULL,
                normalized_payload JSON NOT NULL, content_hash VARCHAR NOT NULL,
                engine_version VARCHAR NOT NULL, audit_event_id VARCHAR NOT NULL,
                created_at DATETIME NOT NULL, published_at DATETIME NOT NULL
            );
        """)
        conn.close()
        engine = create_engine(f"sqlite:///{db}")

        migrate_database(engine)
        migrate_database(engine)

        assert "compiled_plan" in _columns(engine, "generation_spec_versions")
        assert _revision(engine) == HEAD_REVISION

    def test_disposable_database_downgrade_and_reupgrade(self, tmp_path):
        engine = create_engine(f"sqlite:///{tmp_path / 'roundtrip.db'}")
        migrate_database(engine)

        _run_alembic(engine, "base")
        assert not ({"datasets", "relationships"} & set(inspect(engine).get_table_names()))

        migrate_database(engine)
        assert _revision(engine) == HEAD_REVISION
        assert {"datasets", "relationships"} <= set(inspect(engine).get_table_names())

    def test_phase_one_downgrade_preserves_phase_zero_semantic_data(self, tmp_path):
        db = tmp_path / "phase-one-roundtrip.db"
        _old_schema_db(db)
        engine = create_engine(f"sqlite:///{db}")
        migrate_database(engine)
        expected_rows = _semantic_rows(engine)

        _run_alembic(engine, BASELINE_REVISION, downgrade=True)

        tables = set(inspect(engine).get_table_names())
        assert "generation_specs" not in tables
        assert "generation_spec_versions" not in tables
        assert _semantic_rows(engine) == expected_rows
        assert _revision(engine) == BASELINE_REVISION

        migrate_database(engine)
        assert _revision(engine) == HEAD_REVISION
        assert _semantic_rows(engine) == expected_rows
