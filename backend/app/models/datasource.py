from sqlalchemy import Column, String, DateTime, JSON
from datetime import datetime
import uuid

from app.models.base import Base


class DataSource(Base):
    """A saved, named connection (predefined data source).

    Stores the full connector credentials as JSON so synthesis jobs and
    schema imports can run with zero credential input from the UI.
    Internal-tool posture: the config (including any password) is used
    server-side only and is NEVER returned by list/read APIs.
    """
    __tablename__ = 'data_sources'

    id = Column(String, primary_key=True, default=lambda: f"datasource-{uuid.uuid4()}")
    name = Column(String, nullable=False, unique=True, index=True)
    connector_type = Column(String, nullable=False)   # snowflake | sqlite | postgres
    # 'source' = real data, profiled as generation input
    # 'sink'   = destination; synthetic tables are materialized into it
    role = Column(String, nullable=False, default="source")
    config = Column(JSON, nullable=False)             # full credentials dict
    database = Column(String, nullable=False, default="main")
    schema_name = Column(String, nullable=False, default="main")
    created_at = Column(DateTime, default=datetime.utcnow)

    def summary(self) -> str:
        """Human-readable identifier with NO secrets."""
        cfg = self.config or {}
        if self.connector_type == "sqlite":
            return str(cfg.get("db_path", ""))
        if self.connector_type == "postgres":
            return " · ".join(
                str(cfg.get(key, "")) for key in ("host", "user", "database")
            )
        if self.connector_type == "mysql":
            return " · ".join(
                str(cfg.get(key, "")) for key in ("host", "user", "database")
            )
        return " · ".join(
            str(cfg.get(key, "")) for key in ("account", "user", "warehouse")
        )
