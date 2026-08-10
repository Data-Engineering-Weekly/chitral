"""Fernet encryption at rest for saved data-source credentials."""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.core.secrets import (
    ENC_VERSION,
    decrypt_config,
    encrypt_config,
    is_encrypted_config,
)
from app.models import DataSource


@pytest.fixture()
def fernet_key(monkeypatch):
    key = Fernet.generate_key().decode()
    from app.core.config import settings

    monkeypatch.setattr(settings, "datasource_encryption_key", key)
    return key


class TestSecretsHelpers:
    def test_encrypt_round_trip(self, fernet_key):
        plain = {
            "connector_type": "postgres",
            "host": "db.local",
            "user": "u",
            "password": "s3cret",
            "database": "app",
        }
        envelope = encrypt_config(plain, connector_type="postgres")
        assert is_encrypted_config(envelope)
        assert envelope["_enc"] == ENC_VERSION
        assert "password" not in envelope
        assert "s3cret" not in json.dumps(envelope)
        assert envelope["summary"] == "db.local · u · app"
        assert decrypt_config(envelope) == plain

    def test_legacy_plaintext_passthrough(self, fernet_key):
        legacy = {"connector_type": "sqlite", "db_path": "/tmp/x.db"}
        assert decrypt_config(legacy) is legacy
        assert not is_encrypted_config(legacy)

    def test_wrong_key_raises(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(
            settings,
            "datasource_encryption_key",
            Fernet.generate_key().decode(),
        )
        envelope = encrypt_config(
            {"connector_type": "sqlite", "db_path": "/a.db"},
            connector_type="sqlite",
        )
        monkeypatch.setattr(
            settings,
            "datasource_encryption_key",
            Fernet.generate_key().decode(),
        )
        with pytest.raises(ValueError, match="decrypt"):
            decrypt_config(envelope)

    def test_idempotent_reencrypt(self, fernet_key):
        plain = {"connector_type": "sqlite", "db_path": "/a.db"}
        once = encrypt_config(plain, connector_type="sqlite")
        twice = encrypt_config(once, connector_type="sqlite")
        assert twice == once


@pytest.fixture()
def client(isolated_client):
    return isolated_client


class TestPersistedCiphertext:
    def test_config_column_is_encrypted_envelope(self, client):
        secret = "hunter2-db-secret"
        resp = client.post(
            "/api/datasources",
            json={
                "name": "enc-sf",
                "connector_type": "snowflake",
                "config": {
                    "connector_type": "snowflake",
                    "account": "acct",
                    "user": "svc",
                    "password": secret,
                    "warehouse": "WH",
                },
                "database": "ANALYTICS",
                "schema_name": "PUBLIC",
            },
        )
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        from app.core import database

        db: Session = database.SessionLocal()
        try:
            row = db.query(DataSource).filter(DataSource.id == source_id).one()
            stored = row.config
            assert is_encrypted_config(stored)
            assert secret not in json.dumps(stored)
            assert "password" not in stored
            assert decrypt_config(stored)["password"] == secret
        finally:
            db.close()

        # API still never leaks the secret or raw config
        listing = client.get("/api/datasources").json()
        match = next(s for s in listing if s["id"] == source_id)
        assert "config" not in match
        assert match["config_summary"] == "acct · svc · WH"
        assert secret not in json.dumps(listing)

    def test_legacy_row_still_connects(self, client, tmp_path):
        """Rows written before encryption remain usable via decrypt passthrough."""
        import sqlite3

        path = str(tmp_path / "legacy.db")
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()

        from app.core import database
        from app.models import DataSource as DS

        db: Session = database.SessionLocal()
        try:
            row = DS(
                name="legacy-sqlite",
                connector_type="sqlite",
                config={"connector_type": "sqlite", "db_path": path},
                database="main",
                schema_name="main",
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            source_id = row.id
            assert not is_encrypted_config(row.config)
        finally:
            db.close()

        result = client.post(f"/api/datasources/{source_id}/test").json()
        assert result["success"] is True
        assert "t" in result["tables"]
