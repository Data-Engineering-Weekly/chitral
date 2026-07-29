"""Shared test fixtures.

isolated_client: FastAPI TestClient bound to a THROWAWAY SQLite database.

The app creates its engine at import time from settings.database_url, so
env-var tricks (DATABASE_URL=... inside a fixture) silently fail whenever
app.core.database was imported earlier in the pytest process — API tests
then write into the developer's real synthlayer.db, polluting the canvas
with duplicate test datasets. This fixture rebinds the module engine and
SessionLocal explicitly, and restores them afterwards.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine


@pytest.fixture()
def isolated_client(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    from app.core import database
    from app.core.config import settings

    # Stable per-test Fernet key so encrypted datasources round-trip without
    # writing backend/.datasource_key during the suite.
    monkeypatch.setattr(
        settings,
        "datasource_encryption_key",
        Fernet.generate_key().decode(),
    )
    monkeypatch.setattr(settings, "datasource_key_file", str(tmp_path / "test.key"))

    test_engine = create_engine(
        f"sqlite:///{tmp_path}/test.db",
        connect_args={"check_same_thread": False},
    )
    original_engine = database.engine
    monkeypatch.setattr(database, "engine", test_engine)
    database.SessionLocal.configure(bind=test_engine)

    try:
        from app.main import app

        database.init_db()
        with TestClient(app) as client:
            yield client
    finally:
        database.SessionLocal.configure(bind=original_engine)
        test_engine.dispose()
