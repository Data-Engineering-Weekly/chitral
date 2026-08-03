"""Additive-column migration for pre-existing SQLite app databases."""

from __future__ import annotations

import sqlite3

from sqlalchemy import create_engine, text

from app.core.database import _ensure_additive_columns


def _old_schema_db(path: str) -> None:
    """DDL as it existed before synthesis_config / correlated_fanout."""
    conn = sqlite3.connect(path)
    conn.executescript("""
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
        INSERT INTO datasets (id, name, type) VALUES ('d1', 'users', 'dimension');
    """)
    conn.commit()
    conn.close()


def _columns(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}


class TestAdditiveMigration:
    def test_adds_missing_columns_and_preserves_data(self, tmp_path):
        db = str(tmp_path / "old.db")
        _old_schema_db(db)
        engine = create_engine(f"sqlite:///{db}")

        _ensure_additive_columns(engine)

        assert "synthesis_config" in _columns(engine, "datasets")
        assert "datasource_id" in _columns(engine, "datasets")
        assert "correlated_fanout" in _columns(engine, "relationships")
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT name, synthesis_config, datasource_id FROM datasets WHERE id='d1'",
                )
            ).fetchone()
        assert row[0] == "users"
        assert row[1] is None
        assert row[2] is None

    def test_idempotent(self, tmp_path):
        db = str(tmp_path / "old.db")
        _old_schema_db(db)
        engine = create_engine(f"sqlite:///{db}")
        _ensure_additive_columns(engine)
        _ensure_additive_columns(engine)  # second run is a no-op, no error
        assert "synthesis_config" in _columns(engine, "datasets")

    def test_skips_missing_tables(self, tmp_path):
        """A DB without the tables (fresh, pre-create_all) doesn't error."""
        engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
        _ensure_additive_columns(engine)
