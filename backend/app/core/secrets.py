"""Fernet encryption for saved data-source credentials at rest.

Stored shape (encrypted)::

    {"_enc": "fernet-v1", "ciphertext": "<token>", "summary": "<non-secret>"}

Legacy plaintext configs (no ``_enc`` key) are still accepted and returned
unchanged by :func:`decrypt_config` so existing local DBs keep working.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

logger = logging.getLogger(__name__)

ENC_VERSION = "fernet-v1"
_DEFAULT_KEY_FILE = Path(__file__).resolve().parents[2] / ".datasource_key"


def config_summary_from_plaintext(connector_type: str, cfg: dict) -> str:
    """Build the non-secret summary string from a plaintext config dict."""
    cfg = cfg or {}
    if connector_type == "sqlite":
        return str(cfg.get("db_path", ""))
    if connector_type == "postgres":
        return " · ".join(str(cfg.get(key, "")) for key in ("host", "user", "database"))
    if connector_type == "mysql":
        return " · ".join(str(cfg.get(key, "")) for key in ("host", "user", "database"))
    if connector_type == "mongodb":
        return _mongodb_uri_summary(str(cfg.get("uri", "")))
    return " · ".join(str(cfg.get(key, "")) for key in ("account", "user", "warehouse"))


def _mongodb_uri_summary(uri: str) -> str:
    try:
        parsed = urlparse(uri)
        host = parsed.hostname or ""
        if parsed.scheme and host:
            return f"{parsed.scheme}://{host}"
    except Exception as exc:
        logger.debug("Could not parse MongoDB URI for summary: %s", exc)
    return "mongodb"


def is_encrypted_config(cfg: object) -> bool:
    """Handle is encrypted config.

    Args:
        cfg: object.

    Returns:
        bool.
    """
    return isinstance(cfg, dict) and cfg.get("_enc") == ENC_VERSION


def _resolve_key_material() -> bytes:
    """Return a Fernet key (url-safe base64 bytes).

    Order: ``DATASOURCE_ENCRYPTION_KEY`` env/settings → ``backend/.datasource_key``
    → generate and persist a new key file (local-dev convenience).
    """
    configured = (settings.datasource_encryption_key or "").strip()
    if configured:
        return configured.encode("utf-8")

    key_path = Path(settings.datasource_key_file or _DEFAULT_KEY_FILE)
    if key_path.is_file():
        raw = key_path.read_text(encoding="utf-8").strip()
        if raw:
            return raw.encode("utf-8")

    key = Fernet.generate_key()
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text(key.decode("utf-8") + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            key_path.chmod(0o600)
        logger.warning(
            "Generated data-source encryption key at %s — set "
            "DATASOURCE_ENCRYPTION_KEY to pin the key across machines.",
            key_path,
        )
    except OSError as exc:
        logger.warning(
            "Could not persist encryption key to %s (%s); using in-memory key "
            "for this process only.",
            key_path,
            exc,
        )
    return key


def _fernet() -> Fernet:
    try:
        return Fernet(_resolve_key_material())
    except Exception as exc:
        raise RuntimeError(
            "Invalid DATASOURCE_ENCRYPTION_KEY / .datasource_key. "
            "Generate one with: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"',
        ) from exc


def encrypt_config(plaintext: dict, *, connector_type: str) -> dict:
    """Encrypt a validated credentials dict for persistence."""
    if not isinstance(plaintext, dict):
        raise TypeError("config must be a dict")
    if is_encrypted_config(plaintext):
        return plaintext
    token = _fernet().encrypt(json.dumps(plaintext, separators=(",", ":")).encode("utf-8"))
    return {
        "_enc": ENC_VERSION,
        "ciphertext": token.decode("utf-8"),
        "summary": config_summary_from_plaintext(connector_type, plaintext),
    }


def decrypt_config(stored: dict) -> dict:
    """Decrypt a stored config, or return legacy plaintext unchanged."""
    if not isinstance(stored, dict):
        raise TypeError("config must be a dict")
    if not is_encrypted_config(stored):
        return stored
    ciphertext = stored.get("ciphertext")
    if not isinstance(ciphertext, str) or not ciphertext:
        raise ValueError("Encrypted config is missing ciphertext.")
    try:
        raw = _fernet().decrypt(ciphertext.encode("utf-8"))
    except InvalidToken as exc:
        raise ValueError(
            "Could not decrypt data-source credentials. Check "
            "DATASOURCE_ENCRYPTION_KEY / backend/.datasource_key matches "
            "the key used when the source was saved.",
        ) from exc
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Decrypted config is not an object.")
    return data
