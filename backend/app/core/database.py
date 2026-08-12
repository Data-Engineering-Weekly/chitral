from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models import Base

# Database configuration
DATABASE_URL = settings.database_url

# Create engine
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {},
    echo=False,  # Set to True for SQL query logging
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Columns added before Alembic was introduced. This helper is used only while
# adopting a legacy SQLite database at the baseline revision.
_ADDITIVE_COLUMNS = [
    ("datasets", "synthesis_config", "JSON"),
    ("datasets", "datasource_id", "VARCHAR"),
    ("relationships", "correlated_fanout", "BOOLEAN DEFAULT 0"),
    ("relationships", "conditioning_column", "VARCHAR"),
    ("data_sources", "role", "TEXT DEFAULT 'source'"),
]


BASELINE_REVISION = "0001_current_schema"
_MANAGED_TABLES = {
    "audit_log",
    "data_sources",
    "datasets",
    "fields",
    "metrics",
    "relationships",
}


def _ensure_additive_columns(db_engine: Engine) -> None:
    """Add pre-Alembic columns while adopting a legacy SQLite database."""
    if not db_engine.url.drivername.startswith("sqlite"):
        return
    with db_engine.begin() as conn:
        for table, col, ddl in _ADDITIVE_COLUMNS:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if existing and col not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def _alembic_config() -> Config:
    backend_dir = Path(__file__).resolve().parents[2]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "migrations"))
    return config


def _run_alembic(db_engine: Engine, revision: str, *, downgrade: bool = False) -> None:
    config = _alembic_config()
    with db_engine.connect() as connection:
        config.attributes["connection"] = connection
        if downgrade or revision == "base":
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)


def migrate_database(db_engine: Engine) -> None:
    """Adopt a legacy database once, then upgrade it to the current head."""
    table_names = set(inspect(db_engine).get_table_names())
    has_version_table = "alembic_version" in table_names
    has_legacy_tables = bool(table_names & _MANAGED_TABLES)

    if not has_version_table and has_legacy_tables:
        # `create_all(checkfirst=True)` creates only tables/indexes absent from
        # old installations; the explicit helper adds columns shipped before
        # formal migrations. Existing rows and tables are not replaced.
        baseline_tables = [Base.metadata.tables[name] for name in sorted(_MANAGED_TABLES)]
        Base.metadata.create_all(bind=db_engine, tables=baseline_tables)
        _ensure_additive_columns(db_engine)
        config = _alembic_config()
        with db_engine.connect() as connection:
            config.attributes["connection"] = connection
            command.stamp(config, BASELINE_REVISION)

    _run_alembic(db_engine, "head")


def init_db() -> None:
    """Upgrade the application metadata database to the current revision."""
    migrate_database(engine)
    print("✅ Database initialized successfully")


def get_db() -> Session:
    """Dependency for getting database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_db() -> None:
    """Drop all tables and recreate (use with caution!)"""
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    migrate_database(engine)
    print("⚠️  Database reset completed")
