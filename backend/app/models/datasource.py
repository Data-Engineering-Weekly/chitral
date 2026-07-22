from sqlalchemy import Column, String, DateTime, JSON
from datetime import datetime
from urllib.parse import urlparse
import uuid

from app.models.base import Base


def _mongodb_uri_summary(uri: str) -> str:
    """Return scheme://host with credentials stripped."""
    try:
        parsed = urlparse(uri)
        host = parsed.hostname or ""
        if parsed.scheme and host:
            return f"{parsed.scheme}://{host}"
    except Exception:
        pass
    return "mongodb"


class DataSource(Base):
    """A saved, named connection (predefined data source).

    Stores the full connector credentials as JSON so synthesis jobs and
    schema imports can run with zero credential input from the UI.

    Security (intentional local/single-user posture):
    - Credentials including passwords are persisted **in plaintext** in this
      table's ``config`` JSON column. Protect ``synthlayer.db`` like a secrets
      file; do not expose the API without your own auth layer.
    - List/read APIs never return ``config`` — only ``config_summary`` (no
      passwords / stripped Mongo URI host).
    """
    __tablename__ = 'data_sources'

    id = Column(String, primary_key=True, default=lambda: f"datasource-{uuid.uuid4()}")
    name = Column(String, nullable=False, unique=True, index=True)
    connector_type = Column(String, nullable=False)   # snowflake | sqlite | postgres | mysql | mongodb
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
        if self.connector_type == "mongodb":
            return _mongodb_uri_summary(str(cfg.get("uri", "")))
        return " · ".join(
            str(cfg.get(key, "")) for key in ("account", "user", "warehouse")
        )
