from sqlalchemy import create_engine, text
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

# Columns added after the original schema shipped. create_all covers fresh
# databases; this additive, idempotent helper covers existing SQLite files
# (no alembic in this project).
_ADDITIVE_COLUMNS = [
    ("datasets", "synthesis_config", "JSON"),
    ("datasets", "datasource_id", "VARCHAR"),
    ("relationships", "correlated_fanout", "BOOLEAN DEFAULT 0"),
    ("relationships", "conditioning_column", "VARCHAR"),
    ("data_sources", "role", "TEXT DEFAULT 'source'"),
]


def _ensure_additive_columns(db_engine) -> None:
    """ALTER TABLE ... ADD COLUMN for any missing additive column (SQLite)."""
    if not db_engine.url.drivername.startswith("sqlite"):
        return
    with db_engine.begin() as conn:
        for table, col, ddl in _ADDITIVE_COLUMNS:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if existing and col not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def init_db():
    """Initialize database tables"""
    Base.metadata.create_all(bind=engine)
    _ensure_additive_columns(engine)
    print("✅ Database initialized successfully")


def get_db() -> Session:
    """Dependency for getting database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_db():
    """Drop all tables and recreate (use with caution!)"""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    print("⚠️  Database reset completed")
