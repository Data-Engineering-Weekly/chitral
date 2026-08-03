import uuid
from datetime import datetime

from sqlalchemy import JSON, Column, DateTime, String

from app.models.base import Base


class DataSource(Base):
    """A saved, named connection (predefined data source).

    Stores connector credentials as JSON. New rows encrypt the credential
    blob with Fernet (see ``app.core.secrets``); legacy plaintext rows are
    still readable. List/read APIs never return ``config`` — only
    ``config_summary`` (non-secret).
    """

    __tablename__ = "data_sources"

    id = Column(String, primary_key=True, default=lambda: f"datasource-{uuid.uuid4()}")
    name = Column(String, nullable=False, unique=True, index=True)
    connector_type = Column(
        String, nullable=False
    )  # snowflake | sqlite | postgres | mysql | mongodb
    # 'source' = real data, profiled as generation input
    # 'sink'   = destination; synthetic tables are materialized into it
    role = Column(String, nullable=False, default="source")
    config = Column(JSON, nullable=False)  # encrypted envelope or legacy plaintext
    database = Column(String, nullable=False, default="main")
    schema_name = Column(String, nullable=False, default="main")
    created_at = Column(DateTime, default=datetime.utcnow)

    def summary(self) -> str:
        """Human-readable identifier with NO secrets."""
        from app.core.secrets import (
            config_summary_from_plaintext,
            decrypt_config,
            is_encrypted_config,
        )

        cfg = self.config or {}
        if is_encrypted_config(cfg):
            stored = cfg.get("summary")
            if isinstance(stored, str) and stored:
                return stored
            try:
                return config_summary_from_plaintext(
                    self.connector_type,
                    decrypt_config(cfg),
                )
            except Exception:
                return ""
        return config_summary_from_plaintext(self.connector_type, cfg)
